"""Tier 2 operational state repository (Firestore + Local JSON dev backend) and deterministic math."""

from __future__ import annotations

import json
import threading
from abc import ABC, abstractmethod
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.models import (
    DailyBudgetSummary,
    FridgeItem,
    FridgeStatus,
    MealLog,
    UserProfile,
    WeeklyInsights,
    WeeklyPlan,
    WeeklySourceStats,
)


def compute_weekly_insights_from_logs(
    logs: list[MealLog],
    profile: UserProfile,
    start_date: date,
    end_date: date,
) -> WeeklyInsights:
    """Deterministic Python math for Weekly Cooked vs. Ordered Insights (never LLM math)."""
    cooked_logs = [m for m in logs if m.source == "cooked"]
    ordered_logs = [m for m in logs if m.source == "ordered"]

    def _stats(items: list[MealLog]) -> WeeklySourceStats:
        if not items:
            return WeeklySourceStats()
        count = len(items)
        total_cost = round(sum(m.estimated_cost for m in items), 2)
        total_effort = sum(m.effort_mins for m in items)
        total_kcal = sum(m.calories for m in items)
        return WeeklySourceStats(
            meal_count=count,
            total_cost=total_cost,
            avg_cost_per_meal=round(total_cost / count, 2),
            total_effort_mins=total_effort,
            avg_effort_mins=round(total_effort / count, 1),
            avg_kcal_per_meal=round(total_kcal / count, 1),
        )

    cooked_stats = _stats(cooked_logs)
    ordered_stats = _stats(ordered_logs)
    total_spend = round(cooked_stats.total_cost + ordered_stats.total_cost, 2)

    days_with_logs = len({m.date_key for m in logs}) or 1
    avg_daily_kcal = round(sum(m.calories for m in logs) / days_with_logs, 1)

    # Compare average cost & effort per meal between ordering and cooking
    cost_delta_per_meal = (
        round(ordered_stats.avg_cost_per_meal - cooked_stats.avg_cost_per_meal, 2)
        if cooked_stats.meal_count and ordered_stats.meal_count
        else 0.0
    )
    effort_saved_per_ordered_meal = (
        max(0.0, cooked_stats.avg_effort_mins - ordered_stats.avg_effort_mins)
        if cooked_stats.meal_count and ordered_stats.meal_count
        else 0.0
    )
    total_effort_saved_mins = round(effort_saved_per_ordered_meal * ordered_stats.meal_count)

    cost_per_hour_saved: float | None = None
    if total_effort_saved_mins > 0 and cost_delta_per_meal > 0:
        extra_spend = cost_delta_per_meal * ordered_stats.meal_count
        cost_per_hour_saved = round(extra_spend / (total_effort_saved_mins / 60.0), 2)

    return WeeklyInsights(
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
        currency=profile.currency,
        total_meals=len(logs),
        cooked=cooked_stats,
        ordered=ordered_stats,
        total_spend=total_spend,
        weekly_budget=profile.weekly_food_budget,
        budget_remaining=round(profile.weekly_food_budget - total_spend, 2),
        avg_daily_kcal=avg_daily_kcal,
        target_daily_kcal=profile.daily_kcal_target,
        cost_delta_ordered_vs_cooked=cost_delta_per_meal,
        effort_saved_by_ordering_mins=total_effort_saved_mins,
        cost_per_hour_saved=cost_per_hour_saved,
    )


class MealRepository(ABC):
    """Abstract Tier 2 operational data store."""

    @abstractmethod
    def get_profile(self, user_id: str) -> UserProfile: ...

    @abstractmethod
    def save_profile(self, profile: UserProfile) -> UserProfile: ...

    @abstractmethod
    def list_fridge_items(
        self, user_id: str, include_consumed: bool = False
    ) -> list[FridgeItem]: ...

    @abstractmethod
    def upsert_fridge_items(self, user_id: str, items: list[FridgeItem]) -> list[FridgeItem]: ...

    @abstractmethod
    def update_fridge_item_status(
        self, user_id: str, item_id: str, status: FridgeStatus
    ) -> FridgeItem | None: ...

    @abstractmethod
    def delete_fridge_item(self, user_id: str, item_id: str) -> bool: ...

    @abstractmethod
    def decrement_fridge_items(self, user_id: str, names_or_ids: list[str]) -> list[str]: ...

    @abstractmethod
    def add_meal_log(self, user_id: str, meal: MealLog) -> MealLog: ...

    @abstractmethod
    def delete_meal_log(self, user_id: str, meal_id: str) -> bool: ...

    @abstractmethod
    def list_meal_logs(
        self, user_id: str, start_date: date, end_date: date
    ) -> list[MealLog]: ...

    @abstractmethod
    def get_weekly_plan(self, user_id: str, week_start: str) -> WeeklyPlan | None: ...

    @abstractmethod
    def save_weekly_plan(self, user_id: str, plan: WeeklyPlan) -> WeeklyPlan: ...

    def get_daily_summary(self, user_id: str, target_date: date) -> DailyBudgetSummary:
        profile = self.get_profile(user_id)
        meals = self.list_meal_logs(user_id, target_date, target_date)
        consumed_kcal = sum(m.calories for m in meals)
        return DailyBudgetSummary(
            date_key=target_date.isoformat(),
            target_kcal=profile.daily_kcal_target,
            consumed_kcal=consumed_kcal,
            remaining_kcal=profile.daily_kcal_target - consumed_kcal,
            protein_g=round(sum(m.protein_g for m in meals), 1),
            protein_target_g=profile.protein_target_g,
            carbs_g=round(sum(m.carbs_g for m in meals), 1),
            fat_g=round(sum(m.fat_g for m in meals), 1),
            total_cost=round(sum(m.estimated_cost for m in meals), 2),
            total_effort_mins=sum(m.effort_mins for m in meals),
            meals=meals,
        )

    def get_weekly_insights(
        self, user_id: str, start_date: date, end_date: date
    ) -> WeeklyInsights:
        profile = self.get_profile(user_id)
        logs = self.list_meal_logs(user_id, start_date, end_date)
        return compute_weekly_insights_from_logs(logs, profile, start_date, end_date)


class LocalJsonRepository(MealRepository):
    """Thread-safe local JSON repository for zero-setup local development and testing."""

    def __init__(self, path: str | Path, seed_demo: bool = False) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists():
            self._write_raw({"users": {}})
            if seed_demo:
                self._seed_demo_data(get_settings().default_user_id)

    def _read_raw(self) -> dict[str, Any]:
        with self._lock:
            if not self._path.exists():
                return {"users": {}}
            return json.loads(self._path.read_text(encoding="utf-8"))

    def _write_raw(self, data: dict[str, Any]) -> None:
        with self._lock:
            self._path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")

    def _ensure_user(self, data: dict[str, Any], user_id: str) -> dict[str, Any]:
        users = data.setdefault("users", {})
        if user_id not in users:
            users[user_id] = {
                "profile": UserProfile(user_id=user_id).model_dump(mode="json"),
                "fridge_items": {},
                "meal_logs": {},
                "weekly_plans": {},
            }
        return users[user_id]

    def _seed_demo_data(self, user_id: str) -> None:
        """Seed realistic past-week meals & fridge items so dashboards look alive on first load."""
        today = date.today()
        self.save_profile(
            UserProfile(
                user_id=user_id,
                daily_kcal_target=1900,
                protein_target_g=120,
                weekly_food_budget=140.0,
                currency="SGD",
                favorite_vendors=["Grain", "Daily Cut", "Soup Spoon", "Thai Tantric"],
                home_location="Singapore",
            )
        )
        self.upsert_fridge_items(
            user_id,
            [
                FridgeItem(
                    name="Baby Spinach",
                    quantity=1,
                    unit="pack",
                    category="produce",
                    expires_at=today + timedelta(days=1),
                ),
                FridgeItem(
                    name="Chicken Breast",
                    quantity=400,
                    unit="g",
                    category="protein",
                    expires_at=today + timedelta(days=2),
                ),
                FridgeItem(
                    name="Free-Range Eggs",
                    quantity=6,
                    unit="pcs",
                    category="dairy",
                    expires_at=today + timedelta(days=9),
                ),
                FridgeItem(
                    name="Greek Yogurt",
                    quantity=2,
                    unit="cups",
                    category="dairy",
                    expires_at=today + timedelta(days=5),
                ),
            ],
        )
        demo_meals = [
            MealLog(
                date_key=(today - timedelta(days=3)).isoformat(),
                meal_slot="lunch",
                source="ordered",
                name="Grilled Chicken Protein Bowl",
                vendor="Daily Cut",
                calories=610,
                protein_g=48,
                carbs_g=45,
                fat_g=22,
                estimated_cost=14.5,
                effort_mins=4,
            ),
            MealLog(
                date_key=(today - timedelta(days=3)).isoformat(),
                meal_slot="dinner",
                source="cooked",
                name="Garlic Salmon & Broccoli",
                calories=560,
                protein_g=44,
                carbs_g=28,
                fat_g=28,
                estimated_cost=8.0,
                effort_mins=25,
            ),
            MealLog(
                date_key=(today - timedelta(days=2)).isoformat(),
                meal_slot="lunch",
                source="ordered",
                name="Thai Basil Chicken w/ Egg",
                vendor="Thai Tantric",
                calories=680,
                protein_g=38,
                carbs_g=68,
                fat_g=26,
                estimated_cost=12.0,
                effort_mins=5,
            ),
            MealLog(
                date_key=(today - timedelta(days=2)).isoformat(),
                meal_slot="dinner",
                source="cooked",
                name="Tofu & Egg Stir-Fry",
                calories=490,
                protein_g=32,
                carbs_g=35,
                fat_g=22,
                estimated_cost=5.5,
                effort_mins=18,
            ),
            MealLog(
                date_key=(today - timedelta(days=1)).isoformat(),
                meal_slot="lunch",
                source="ordered",
                name="Teriyaki Chicken Bento",
                vendor="Grain",
                calories=640,
                protein_g=41,
                carbs_g=64,
                fat_g=21,
                estimated_cost=13.9,
                effort_mins=3,
            ),
            MealLog(
                date_key=today.isoformat(),
                meal_slot="breakfast",
                source="cooked",
                name="Greek Yogurt & Berry Bowl",
                calories=320,
                protein_g=22,
                carbs_g=36,
                fat_g=9,
                estimated_cost=3.5,
                effort_mins=5,
            ),
        ]
        for m in demo_meals:
            self.add_meal_log(user_id, m)

    def get_profile(self, user_id: str) -> UserProfile:
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            return UserProfile.model_validate(u["profile"])

    def save_profile(self, profile: UserProfile) -> UserProfile:
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, profile.user_id)
            u["profile"] = profile.model_dump(mode="json")
            self._write_raw(data)
            return profile

    def list_fridge_items(
        self, user_id: str, include_consumed: bool = False
    ) -> list[FridgeItem]:
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            items = [FridgeItem.model_validate(v) for v in u["fridge_items"].values()]
            if not include_consumed:
                items = [i for i in items if i.status in ("available", "low")]
            return sorted(items, key=lambda i: (i.expires_at or date.max, i.name))

    def upsert_fridge_items(self, user_id: str, items: list[FridgeItem]) -> list[FridgeItem]:
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            existing_by_norm = {
                v.get("normalized_name", ""): k
                for k, v in u["fridge_items"].items()
                if v.get("status") in ("available", "low")
            }
            saved: list[FridgeItem] = []
            for item in items:
                if item.normalized_name in existing_by_norm:
                    existing_id = existing_by_norm[item.normalized_name]
                    item.id = existing_id
                u["fridge_items"][item.id] = item.model_dump(mode="json")
                saved.append(item)
            self._write_raw(data)
            return saved

    def update_fridge_item_status(
        self, user_id: str, item_id: str, status: FridgeStatus
    ) -> FridgeItem | None:
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            if item_id not in u["fridge_items"]:
                return None
            u["fridge_items"][item_id]["status"] = status
            self._write_raw(data)
            return FridgeItem.model_validate(u["fridge_items"][item_id])

    def delete_fridge_item(self, user_id: str, item_id: str) -> bool:
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            if item_id in u["fridge_items"]:
                del u["fridge_items"][item_id]
                self._write_raw(data)
                return True
            return False

    def decrement_fridge_items(self, user_id: str, names_or_ids: list[str]) -> list[str]:
        if not names_or_ids:
            return []
        targets = {x.strip().lower() for x in names_or_ids}
        updated: list[str] = []
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            for item_id, raw in u["fridge_items"].items():
                if raw.get("status") not in ("available", "low"):
                    continue
                norm = raw.get("normalized_name", "").lower()
                if item_id.lower() in targets or any(t in norm or norm in t for t in targets):
                    raw["status"] = "consumed"
                    updated.append(raw["name"])
            if updated:
                self._write_raw(data)
        return updated

    def add_meal_log(self, user_id: str, meal: MealLog) -> MealLog:
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            u["meal_logs"][meal.id] = meal.model_dump(mode="json")
            self._write_raw(data)
            return meal

    def delete_meal_log(self, user_id: str, meal_id: str) -> bool:
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            if meal_id in u["meal_logs"]:
                del u["meal_logs"][meal_id]
                self._write_raw(data)
                return True
            return False

    def list_meal_logs(
        self, user_id: str, start_date: date, end_date: date
    ) -> list[MealLog]:
        start_s, end_s = start_date.isoformat(), end_date.isoformat()
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            logs = [
                MealLog.model_validate(v)
                for v in u["meal_logs"].values()
                if start_s <= v["date_key"] <= end_s
            ]
            return sorted(logs, key=lambda m: m.logged_at, reverse=True)

    def get_weekly_plan(self, user_id: str, week_start: str) -> WeeklyPlan | None:
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            raw = u["weekly_plans"].get(week_start)
            return WeeklyPlan.model_validate(raw) if raw else None

    def save_weekly_plan(self, user_id: str, plan: WeeklyPlan) -> WeeklyPlan:
        with self._lock:
            data = self._read_raw()
            u = self._ensure_user(data, user_id)
            plan.total_estimated_cost = round(sum(s.estimated_cost for s in plan.slots), 2)
            plan.total_effort_mins = sum(s.effort_mins for s in plan.slots)
            plan.cooked_count = sum(1 for s in plan.slots if s.source == "cooked")
            plan.ordered_count = sum(1 for s in plan.slots if s.source == "ordered")
            u["weekly_plans"][plan.week_start] = plan.model_dump(mode="json")
            self._write_raw(data)
            return plan


class FirestoreRepository(MealRepository):
    """Production GCP Firestore repository matching the Pillar 2 schema."""

    def __init__(self, project_id: str) -> None:
        from google.cloud import firestore  # lazy import for local-only dev

        self._db = firestore.Client(project=project_id)

    def _user_doc(self, user_id: str):
        return self._db.collection("users").document(user_id)

    def get_profile(self, user_id: str) -> UserProfile:
        snap = self._user_doc(user_id).get()
        if snap.exists and snap.to_dict():
            return UserProfile.model_validate(snap.to_dict())
        profile = UserProfile(user_id=user_id)
        self.save_profile(profile)
        return profile

    def save_profile(self, profile: UserProfile) -> UserProfile:
        self._user_doc(profile.user_id).set(profile.model_dump(mode="json"), merge=True)
        return profile

    def list_fridge_items(
        self, user_id: str, include_consumed: bool = False
    ) -> list[FridgeItem]:
        col = self._user_doc(user_id).collection("fridge_items")
        docs = col.stream()
        items = [FridgeItem.model_validate(d.to_dict()) for d in docs]
        if not include_consumed:
            items = [i for i in items if i.status in ("available", "low")]
        return sorted(items, key=lambda i: (i.expires_at or date.max, i.name))

    def upsert_fridge_items(self, user_id: str, items: list[FridgeItem]) -> list[FridgeItem]:
        col = self._user_doc(user_id).collection("fridge_items")
        batch = self._db.batch()
        for item in items:
            batch.set(col.document(item.id), item.model_dump(mode="json"), merge=True)
        batch.commit()
        return items

    def update_fridge_item_status(
        self, user_id: str, item_id: str, status: FridgeStatus
    ) -> FridgeItem | None:
        ref = self._user_doc(user_id).collection("fridge_items").document(item_id)
        snap = ref.get()
        if not snap.exists:
            return None
        ref.update({"status": status})
        data = snap.to_dict()
        data["status"] = status
        return FridgeItem.model_validate(data)

    def delete_fridge_item(self, user_id: str, item_id: str) -> bool:
        ref = self._user_doc(user_id).collection("fridge_items").document(item_id)
        if not ref.get().exists:
            return False
        ref.delete()
        return True

    def decrement_fridge_items(self, user_id: str, names_or_ids: list[str]) -> list[str]:
        if not names_or_ids:
            return []
        targets = {x.strip().lower() for x in names_or_ids}
        items = self.list_fridge_items(user_id, include_consumed=False)
        updated: list[str] = []
        col = self._user_doc(user_id).collection("fridge_items")
        batch = self._db.batch()
        for item in items:
            if item.id.lower() in targets or any(
                t in item.normalized_name or item.normalized_name in t for t in targets
            ):
                batch.update(col.document(item.id), {"status": "consumed"})
                updated.append(item.name)
        if updated:
            batch.commit()
        return updated

    def add_meal_log(self, user_id: str, meal: MealLog) -> MealLog:
        self._user_doc(user_id).collection("meal_logs").document(meal.id).set(
            meal.model_dump(mode="json")
        )
        return meal

    def delete_meal_log(self, user_id: str, meal_id: str) -> bool:
        ref = self._user_doc(user_id).collection("meal_logs").document(meal_id)
        if not ref.get().exists:
            return False
        ref.delete()
        return True

    def list_meal_logs(
        self, user_id: str, start_date: date, end_date: date
    ) -> list[MealLog]:
        col = self._user_doc(user_id).collection("meal_logs")
        query = (
            col.where("date_key", ">=", start_date.isoformat())
            .where("date_key", "<=", end_date.isoformat())
        )
        logs = [MealLog.model_validate(d.to_dict()) for d in query.stream()]
        return sorted(logs, key=lambda m: m.logged_at, reverse=True)

    def get_weekly_plan(self, user_id: str, week_start: str) -> WeeklyPlan | None:
        snap = self._user_doc(user_id).collection("weekly_plans").document(week_start).get()
        return WeeklyPlan.model_validate(snap.to_dict()) if snap.exists else None

    def save_weekly_plan(self, user_id: str, plan: WeeklyPlan) -> WeeklyPlan:
        plan.total_estimated_cost = round(sum(s.estimated_cost for s in plan.slots), 2)
        plan.total_effort_mins = sum(s.effort_mins for s in plan.slots)
        plan.cooked_count = sum(1 for s in plan.slots if s.source == "cooked")
        plan.ordered_count = sum(1 for s in plan.slots if s.source == "ordered")
        self._user_doc(user_id).collection("weekly_plans").document(plan.week_start).set(
            plan.model_dump(mode="json")
        )
        return plan


@lru_cache
def get_repository() -> MealRepository:
    settings = get_settings()
    if settings.storage_backend == "firestore":
        return FirestoreRepository(project_id=settings.google_cloud_project)
    return LocalJsonRepository(path=settings.local_data_path)
