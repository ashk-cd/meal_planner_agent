"""Pillar 1: Typed ADK Function Tools for the Meal Planner Mono-Agent.

Design rules:
- user_id is NEVER accepted from LLM arguments; it is always read from verified
  `tool_context.state["user_id"]` bound by the API auth middleware & before_tool_callback.
- All calorie, cost, and effort arithmetic is deterministic Python (never LLM math).
- Structured UI cards are appended to `tool_context.state["ui_cards"]` so the frontend
  renders native visual cards without parsing markdown.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from typing import Any, Literal

from google.adk.tools.tool_context import ToolContext

from app.config import get_settings
from app.models import (
    FridgeItem,
    FridgeStatus,
    GroceryItem,
    MealLog,
    MealSlot,
    MealSource,
    ToolResult,
    WeeklyPlan,
    WeeklyPlanSlot,
)
from app.storage import get_repository
from app.telemetry import log_audit_event


def _uid(tool_context: ToolContext) -> str:
    return str(tool_context.state.get("user_id") or get_settings().default_user_id)


def _emit_card(tool_context: ToolContext, card_type: str, payload: dict[str, Any]) -> None:
    cards = list(tool_context.state.get("ui_cards") or [])
    cards.append({"type": card_type, "data": payload})
    tool_context.state["ui_cards"] = cards


def get_daily_summary(tool_context: ToolContext, target_date: str = "") -> dict[str, Any]:
    """Return today's (or a given YYYY-MM-DD date's) deterministic calorie, macro, cost, and effort summary."""
    repo = get_repository()
    day = date.fromisoformat(target_date) if target_date else date.today()
    summary = repo.get_daily_summary(_uid(tool_context), day)
    payload = summary.model_dump(mode="json")
    _emit_card(tool_context, "DailyBudgetBar", payload)
    return ToolResult(status="ok", card_type="DailyBudgetBar", data=payload).model_dump()


def log_meal(
    tool_context: ToolContext,
    name: str,
    source: MealSource,
    calories: int,
    protein_g: float = 0.0,
    carbs_g: float = 0.0,
    fat_g: float = 0.0,
    estimated_cost: float = 0.0,
    effort_mins: int = 5,
    meal_slot: MealSlot = "lunch",
    vendor: str = "",
    fridge_items_used: list[str] | None = None,
    confidence: float = 0.9,
    confirmed: bool = False,
    date_key: str = "",
) -> dict[str, Any]:
    """Log a cooked or ordered meal, decrement matched fridge items, and return the updated daily budget.

    High-confidence text logs (confidence >= 0.8) auto-save with an Undo button.
    Low-confidence or photo logs require confirmed=True (otherwise a confirmation card is emitted).
    """
    settings = get_settings()
    user_id = _uid(tool_context)
    write_mode: Literal["auto_save", "hitl_confirm"] = (
        "hitl_confirm" if confirmed else "auto_save"
    )

    if confidence < settings.auto_save_confidence_threshold and not confirmed:
        draft = {
            "name": name,
            "source": source,
            "calories": calories,
            "protein_g": protein_g,
            "carbs_g": carbs_g,
            "fat_g": fat_g,
            "estimated_cost": estimated_cost,
            "effort_mins": effort_mins,
            "meal_slot": meal_slot,
            "vendor": vendor or None,
            "fridge_items_used": fridge_items_used or [],
            "confidence": confidence,
            "saved": False,
        }
        _emit_card(tool_context, "MealLogConfirmCard", draft)
        return ToolResult(
            status="needs_confirmation",
            card_type="MealLogConfirmCard",
            data=draft,
            error_hint="Confidence below auto-save threshold; present MealLogConfirmCard for 1-tap confirmation.",
        ).model_dump()

    repo = get_repository()
    target_date_str = date_key or date.today().isoformat()
    meal = MealLog(
        date_key=target_date_str,
        name=name,
        source=source,
        calories=calories,
        protein_g=protein_g,
        carbs_g=carbs_g,
        fat_g=fat_g,
        estimated_cost=estimated_cost,
        effort_mins=effort_mins,
        meal_slot=meal_slot,
        vendor=vendor or None,
        fridge_items_used=fridge_items_used or [],
        confidence=confidence,
        write_mode=write_mode,
    )
    saved_meal = repo.add_meal_log(user_id, meal)
    decremented = (
        repo.decrement_fridge_items(user_id, fridge_items_used or [])
        if source == "cooked" and fridge_items_used
        else []
    )
    daily = repo.get_daily_summary(user_id, date.fromisoformat(target_date_str))

    log_audit_event(
        "meal_logged",
        user_id,
        meal_id=saved_meal.id,
        source=source,
        write_mode=write_mode,
        confidence=confidence,
        calories=calories,
        estimated_cost=estimated_cost,
    )

    card_payload = {
        **saved_meal.model_dump(mode="json"),
        "saved": True,
        "decremented_fridge_items": decremented,
        "remaining_kcal": daily.remaining_kcal,
    }
    _emit_card(tool_context, "MealLogConfirmCard", card_payload)
    return ToolResult(
        status="ok",
        card_type="MealLogConfirmCard",
        data={
            "meal": saved_meal.model_dump(mode="json"),
            "decremented_fridge_items": decremented,
            "daily_summary": daily.model_dump(mode="json"),
        },
    ).model_dump()


def get_fridge_inventory(
    tool_context: ToolContext, expiring_within_days: int = 0
) -> dict[str, Any]:
    """List current available fridge & pantry items. Set expiring_within_days > 0 to filter soon-expiring items."""
    repo = get_repository()
    items = repo.list_fridge_items(_uid(tool_context), include_consumed=False)
    today = date.today()
    expiring_soon: list[dict[str, Any]] = []
    serialized: list[dict[str, Any]] = []

    for item in items:
        days_left = (item.expires_at - today).days if item.expires_at else None
        freshness = (
            "expired"
            if days_left is not None and days_left < 0
            else "expiring_soon"
            if days_left is not None and days_left <= 2
            else "fresh"
        )
        entry = {**item.model_dump(mode="json"), "days_left": days_left, "freshness": freshness}
        if expiring_within_days > 0:
            if days_left is not None and days_left <= expiring_within_days:
                serialized.append(entry)
        else:
            serialized.append(entry)
        if freshness in ("expiring_soon", "expired"):
            expiring_soon.append(entry)

    payload = {
        "items": serialized,
        "total_count": len(serialized),
        "expiring_soon_count": len(expiring_soon),
    }
    _emit_card(tool_context, "FridgeInventoryCard", payload)
    return ToolResult(status="ok", card_type="FridgeInventoryCard", data=payload).model_dump()


def upsert_fridge_items(
    tool_context: ToolContext,
    items: list[dict[str, Any]],
    confidence: float = 0.9,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Add or update fridge/pantry items. Each item dict supports: name, quantity, unit, category, shelf_life_days."""
    settings = get_settings()
    user_id = _uid(tool_context)
    today = date.today()

    parsed_items: list[FridgeItem] = []
    for raw in items:
        shelf_days = int(raw.get("shelf_life_days", 7))
        expires_at = (
            date.fromisoformat(raw["expires_at"])
            if raw.get("expires_at")
            else today + timedelta(days=shelf_days)
        )
        parsed_items.append(
            FridgeItem(
                name=str(raw["name"]).strip(),
                quantity=float(raw.get("quantity", 1.0)),
                unit=str(raw.get("unit", "pcs")),
                category=raw.get("category", "other"),
                expires_at=expires_at,
            )
        )

    if confidence < settings.auto_save_confidence_threshold and not confirmed:
        draft = {
            "items": [i.model_dump(mode="json") for i in parsed_items],
            "saved": False,
        }
        _emit_card(tool_context, "FridgeInventoryCard", draft)
        return ToolResult(
            status="needs_confirmation",
            card_type="FridgeInventoryCard",
            data=draft,
            error_hint="Photo/low-confidence fridge extraction; ask user to confirm before saving.",
        ).model_dump()

    repo = get_repository()
    saved = repo.upsert_fridge_items(user_id, parsed_items)
    log_audit_event(
        "fridge_upserted",
        user_id,
        item_count=len(saved),
        write_mode="hitl_confirm" if confirmed else "auto_save",
    )
    payload = {"items": [i.model_dump(mode="json") for i in saved], "saved": True}
    _emit_card(tool_context, "FridgeInventoryCard", payload)
    return ToolResult(status="ok", card_type="FridgeInventoryCard", data=payload).model_dump()


def mark_fridge_item_status(
    tool_context: ToolContext, item_id: str, status: FridgeStatus = "consumed"
) -> dict[str, Any]:
    """Update a fridge item's status to consumed, expired, low, or available."""
    repo = get_repository()
    updated = repo.update_fridge_item_status(_uid(tool_context), item_id, status)
    if not updated:
        return ToolResult(
            status="error", error_hint=f"Fridge item '{item_id}' not found."
        ).model_dump()
    return ToolResult(status="ok", data=updated.model_dump(mode="json")).model_dump()


def compute_weekly_insights(
    tool_context: ToolContext, days: int = 7, end_date: str = ""
) -> dict[str, Any]:
    """Deterministically compute Cooked vs. Ordered insights: spend, effort minutes, cost/hr saved, and avg calories."""
    repo = get_repository()
    end_d = date.fromisoformat(end_date) if end_date else date.today()
    start_d = end_d - timedelta(days=max(1, days) - 1)
    insights = repo.get_weekly_insights(_uid(tool_context), start_d, end_d)
    payload = insights.model_dump(mode="json")
    _emit_card(tool_context, "WeeklyInsightsCard", payload)
    return ToolResult(status="ok", card_type="WeeklyInsightsCard", data=payload).model_dump()


def get_recent_order_history(tool_context: ToolContext, days: int = 14) -> dict[str, Any]:
    """Return recently ordered dishes, vendor frequencies, and profile favorites for personalized ordering."""
    repo = get_repository()
    user_id = _uid(tool_context)
    end_d = date.today()
    start_d = end_d - timedelta(days=max(1, days) - 1)
    profile = repo.get_profile(user_id)
    logs = [m for m in repo.list_meal_logs(user_id, start_d, end_d) if m.source == "ordered"]
    vendor_counts = Counter(m.vendor for m in logs if m.vendor)
    recent_dishes = [
        {
            "date": m.date_key,
            "name": m.name,
            "vendor": m.vendor,
            "calories": m.calories,
            "protein_g": m.protein_g,
            "cost": m.estimated_cost,
        }
        for m in logs[:15]
    ]
    return ToolResult(
        status="ok",
        data={
            "home_location": profile.home_location,
            "currency": profile.currency,
            "dietary_rules": profile.dietary_rules,
            "favorite_vendors": profile.favorite_vendors,
            "top_ordered_vendors": vendor_counts.most_common(5),
            "recent_ordered_meals": recent_dishes,
        },
    ).model_dump()


def _canonical_week_start(week_start: str = "") -> str:
    """Always normalize any date string to that week's Monday (YYYY-MM-DD) so Plan tab always finds it."""
    try:
        ref = date.fromisoformat(week_start.strip()) if week_start.strip() else date.today()
    except ValueError:
        ref = date.today()
    return (ref - timedelta(days=ref.weekday())).isoformat()


def get_weekly_plan(tool_context: ToolContext, week_start: str = "") -> dict[str, Any]:
    """Fetch the saved weekly meal plan (defaults to current week's Monday)."""
    repo = get_repository()
    key = _canonical_week_start(week_start)
    plan = repo.get_weekly_plan(_uid(tool_context), key)
    if not plan:
        return ToolResult(
            status="ok", data={"week_start": key, "plan": None, "exists": False}
        ).model_dump()
    payload = plan.model_dump(mode="json")
    _emit_card(tool_context, "WeeklyPlanCard", payload)
    return ToolResult(status="ok", card_type="WeeklyPlanCard", data=payload).model_dump()


def _normalize_plan_slot(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize common LLM field aliases so save_weekly_plan never fails on key-name drift."""
    raw_slot = str(raw.get("meal_slot") or raw.get("slot") or "dinner").strip().lower()
    if raw_slot not in ("breakfast", "lunch", "dinner", "snack"):
        raw_slot = "dinner"
    raw_src = str(raw.get("source") or "cooked").strip().lower()
    source = "ordered" if "order" in raw_src or "takeout" in raw_src or "dine" in raw_src else "cooked"
    title = str(
        raw.get("title")
        or raw.get("name")
        or raw.get("meal")
        or raw.get("dish")
        or "Planned Meal"
    ).strip()
    kcal = raw.get("estimated_kcal", raw.get("calories", raw.get("kcal", 550)))
    cost = raw.get("estimated_cost", raw.get("cost", raw.get("price", 8.0)))
    effort = raw.get("effort_mins", raw.get("effort", raw.get("prep_mins", raw.get("mins", 15 if source == "cooked" else 5))))
    return {
        "day": str(raw.get("day") or "Monday").strip(),
        "meal_slot": raw_slot,
        "source": source,
        "title": title,
        "estimated_kcal": max(0, round(float(kcal))),
        "estimated_cost": max(0.0, round(float(cost), 2)),
        "effort_mins": max(0, round(float(effort))),
        "uses_fridge_items": list(raw.get("uses_fridge_items") or raw.get("fridge_items") or []),
    }


def save_weekly_plan(
    tool_context: ToolContext,
    slots: list[dict[str, Any]],
    grocery_list: list[dict[str, Any]] | None = None,
    week_start: str = "",
    confirmed: bool = False,
) -> dict[str, Any]:
    """Save a 7-day meal plan (cook vs. order slots) + deduplicated grocery list.

    Each slot dict should contain: day, meal_slot (breakfast|lunch|dinner|snack),
    source (cooked|ordered), title, estimated_kcal, estimated_cost, effort_mins.
    Requires confirmed=True before overwriting the week's plan.
    """
    key = _canonical_week_start(week_start)

    try:
        parsed_slots = [WeeklyPlanSlot.model_validate(_normalize_plan_slot(s)) for s in slots]
        parsed_groceries: list[GroceryItem] = []
        for g in grocery_list or []:
            if isinstance(g, str):
                parsed_groceries.append(GroceryItem(name=g.strip()))
            elif isinstance(g, dict):
                parsed_groceries.append(
                    GroceryItem.model_validate(
                        {
                            "name": str(g.get("name") or g.get("item") or "Grocery item").strip(),
                            "quantity": str(g.get("quantity") or g.get("qty") or "1"),
                            "checked": bool(g.get("checked", False)),
                            "already_in_fridge": bool(g.get("already_in_fridge", False)),
                        }
                    )
                )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            status="error",
            error_hint=f"Invalid meal plan slot format ({exc}). Use keys: day, meal_slot, source, title, estimated_kcal, estimated_cost, effort_mins.",
        ).model_dump()
    plan = WeeklyPlan(
        week_start=key,
        slots=parsed_slots,
        grocery_list=parsed_groceries,
        total_estimated_cost=round(sum(s.estimated_cost for s in parsed_slots), 2),
        total_effort_mins=sum(s.effort_mins for s in parsed_slots),
        cooked_count=sum(1 for s in parsed_slots if s.source == "cooked"),
        ordered_count=sum(1 for s in parsed_slots if s.source == "ordered"),
    )

    repo = get_repository()
    user_id = _uid(tool_context)
    existing_plan = repo.get_weekly_plan(user_id, key)

    if existing_plan is not None and not confirmed:
        draft = {**plan.model_dump(mode="json"), "saved": False}
        _emit_card(tool_context, "WeeklyPlanCard", draft)
        return ToolResult(
            status="needs_confirmation",
            card_type="WeeklyPlanCard",
            data=draft,
            error_hint="An existing plan exists for this week; present the draft WeeklyPlanCard with Save Plan button.",
        ).model_dump()

    saved = repo.save_weekly_plan(user_id, plan)
    log_audit_event(
        "weekly_plan_saved",
        user_id,
        week_start=key,
        cooked_count=saved.cooked_count,
        ordered_count=saved.ordered_count,
        total_estimated_cost=saved.total_estimated_cost,
    )
    payload = {**saved.model_dump(mode="json"), "saved": True}
    _emit_card(tool_context, "WeeklyPlanCard", payload)
    return ToolResult(status="ok", card_type="WeeklyPlanCard", data=payload).model_dump()


def update_user_profile(
    tool_context: ToolContext,
    weekly_food_budget: float | None = None,
    daily_kcal_target: int | None = None,
    protein_target_g: int | None = None,
    carbs_target_g: int | None = None,
    fat_target_g: int | None = None,
    currency: str | None = None,
    default_effort_budget_mins_per_day: int | None = None,
    dietary_rules: list[str] | None = None,
    home_location: str | None = None,
) -> dict[str, Any]:
    """Update the user's saved profile goals (weekly food budget, daily calories/macros, currency, dietary rules, location)."""
    repo = get_repository()
    user_id = _uid(tool_context)
    profile = repo.get_profile(user_id)

    if weekly_food_budget is not None and weekly_food_budget > 0:
        profile.weekly_food_budget = round(float(weekly_food_budget), 2)
    if daily_kcal_target is not None and daily_kcal_target > 0:
        profile.daily_kcal_target = int(daily_kcal_target)
    if protein_target_g is not None and protein_target_g > 0:
        profile.protein_target_g = int(protein_target_g)
    if carbs_target_g is not None and carbs_target_g > 0:
        profile.carbs_target_g = int(carbs_target_g)
    if fat_target_g is not None and fat_target_g > 0:
        profile.fat_target_g = int(fat_target_g)
    if currency:
        profile.currency = currency.strip().upper()
    if default_effort_budget_mins_per_day is not None and default_effort_budget_mins_per_day >= 0:
        profile.default_effort_budget_mins_per_day = int(default_effort_budget_mins_per_day)
    if dietary_rules is not None:
        profile.dietary_rules = [r.strip() for r in dietary_rules if r.strip()]
    if home_location:
        profile.home_location = home_location.strip()

    saved = repo.save_profile(profile)
    log_audit_event(
        "profile_updated",
        user_id,
        weekly_food_budget=saved.weekly_food_budget,
        daily_kcal_target=saved.daily_kcal_target,
        currency=saved.currency,
    )
    return ToolResult(status="ok", data=saved.model_dump(mode="json")).model_dump()


ALL_MEAL_TOOLS = [
    get_daily_summary,
    log_meal,
    get_fridge_inventory,
    upsert_fridge_items,
    mark_fridge_item_status,
    compute_weekly_insights,
    get_recent_order_history,
    get_weekly_plan,
    save_weekly_plan,
    update_user_profile,
]
