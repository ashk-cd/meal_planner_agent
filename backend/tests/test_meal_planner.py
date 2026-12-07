"""Unit tests for Pillar 1-4: deterministic weekly insights, fridge inventory, auto-save/undo, and ADK SkillToolset."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from app.agent import SKILLS_DIR, create_meal_planner_agent
from app.models import FridgeItem, MealLog, UserProfile, WeeklyPlan, WeeklyPlanSlot
from app.storage import LocalJsonRepository, compute_weekly_insights_from_logs


def test_deterministic_weekly_insights_math() -> None:
    profile = UserProfile(user_id="u1", daily_kcal_target=1900, weekly_food_budget=140.0, currency="SGD")
    today = date.today()
    logs = [
        MealLog(
            date_key=today.isoformat(),
            source="cooked",
            name="Salmon Bowl",
            calories=600,
            protein_g=42,
            estimated_cost=6.0,
            effort_mins=25,
        ),
        MealLog(
            date_key=today.isoformat(),
            source="ordered",
            name="Chicken Rice",
            calories=700,
            protein_g=35,
            estimated_cost=12.0,
            effort_mins=5,
        ),
    ]
    insights = compute_weekly_insights_from_logs(logs, profile, today - timedelta(days=6), today)
    assert insights.total_meals == 2
    assert insights.cooked.meal_count == 1
    assert insights.ordered.meal_count == 1
    assert insights.total_spend == 18.0
    assert insights.budget_remaining == 122.0
    assert insights.cost_delta_ordered_vs_cooked == 6.0
    assert insights.effort_saved_by_ordering_mins == 20
    # Extra $6 for 20 mins saved => $18/hr saved
    assert insights.cost_per_hour_saved == 18.0


def test_local_repository_fridge_and_meal_undo(tmp_path: Path) -> None:
    repo = LocalJsonRepository(tmp_path / "store.json", seed_demo=False)
    today = date.today()

    repo.upsert_fridge_items(
        "u1",
        [
            FridgeItem(name="Spinach", quantity=1, unit="pack", expires_at=today + timedelta(days=1)),
            FridgeItem(name="Eggs", quantity=6, unit="pcs", expires_at=today + timedelta(days=10)),
        ],
    )
    items = repo.list_fridge_items("u1")
    assert len(items) == 2
    assert items[0].name == "Spinach"  # sorted by soonest expiry

    meal = repo.add_meal_log(
        "u1",
        MealLog(
            date_key=today.isoformat(),
            source="cooked",
            name="Spinach Omelette",
            calories=420,
            protein_g=28,
            estimated_cost=4.0,
            effort_mins=12,
            fridge_items_used=["Spinach"],
        ),
    )
    decremented = repo.decrement_fridge_items("u1", ["Spinach"])
    assert decremented == ["Spinach"]
    remaining = repo.list_fridge_items("u1")
    assert len(remaining) == 1
    assert repo.delete_fridge_item("u1", remaining[0].id) is True
    assert repo.list_fridge_items("u1") == []

    summary = repo.get_daily_summary("u1", today)
    assert summary.consumed_kcal == 420
    assert summary.remaining_kcal == 1900 - 420

    assert repo.delete_meal_log("u1", meal.id) is True
    assert repo.get_daily_summary("u1", today).consumed_kcal == 0


def test_weekly_plan_totals(tmp_path: Path) -> None:
    repo = LocalJsonRepository(tmp_path / "store.json", seed_demo=False)
    plan = WeeklyPlan(
        week_start="2026-12-07",
        slots=[
            WeeklyPlanSlot(
                day="Monday",
                meal_slot="dinner",
                source="cooked",
                title="Chicken Stir Fry",
                estimated_kcal=550,
                estimated_cost=6.5,
                effort_mins=20,
            ),
            WeeklyPlanSlot(
                day="Tuesday",
                meal_slot="dinner",
                source="ordered",
                title="Thai Basil Chicken",
                estimated_kcal=680,
                estimated_cost=13.0,
                effort_mins=5,
            ),
        ],
    )
    saved = repo.save_weekly_plan("u1", plan)
    assert saved.cooked_count == 1
    assert saved.ordered_count == 1
    assert saved.total_estimated_cost == 19.5
    assert saved.total_effort_mins == 25


def test_adk_mono_agent_loads_all_five_skills() -> None:
    expected_skills = {
        "calorie-tracker",
        "fridge-manager",
        "order-recommender",
        "weekly-planner",
        "weekly-insights",
    }
    found = {p.parent.name for p in SKILLS_DIR.glob("*/SKILL.md")}
    assert found == expected_skills

    agent = create_meal_planner_agent()
    assert agent.name == "meal_planner_agent"
    assert agent.model == "gemini-2.5-flash"
