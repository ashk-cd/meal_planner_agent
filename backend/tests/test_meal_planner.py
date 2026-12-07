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
    assert agent.model == "gemini-4-neon"


def test_update_user_profile_weekly_budget(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from app.tools import meal_tools

    repo = LocalJsonRepository(tmp_path / "profile.json", seed_demo=False)
    monkeypatch.setattr(meal_tools, "get_repository", lambda: repo)
    ctx = SimpleNamespace(state={"user_id": "u-budget", "ui_cards": []})

    res = meal_tools.update_user_profile(ctx, weekly_food_budget=50.0, daily_kcal_target=1750)
    assert res["status"] == "ok"
    assert res["data"]["weekly_food_budget"] == 50.0
    assert res["data"]["daily_kcal_target"] == 1750

    ins = meal_tools.compute_weekly_insights(ctx, days=7)["data"]
    assert ins["weekly_budget"] == 50.0
    assert ins["target_daily_kcal"] == 1750


def test_save_weekly_plan_normalizes_llm_field_aliases(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from app.tools import meal_tools

    repo = LocalJsonRepository(tmp_path / "plan.json", seed_demo=False)
    monkeypatch.setattr(meal_tools, "get_repository", lambda: repo)
    ctx = SimpleNamespace(state={"user_id": "u-plan", "ui_cards": []})

    res = meal_tools.save_weekly_plan(
        ctx,
        slots=[
            {"day": "Mon", "meal_slot": "breakfast", "source": "cooked", "name": "Pepper Omelette", "calories": 420, "cost": 3.5, "effort": 10},
            {"day": "Tue", "meal_slot": "dinner", "source": "order", "dish": "Poke Bowl", "kcal": 610, "price": 13.0, "mins": 4},
        ],
        grocery_list=["Bread", {"item": "Spinach", "qty": "1 pack"}],
        confirmed=True,
    )
    assert res["status"] == "ok"
    assert res["data"]["cooked_count"] == 1
    assert res["data"]["ordered_count"] == 1
    assert res["data"]["total_estimated_cost"] == 16.5


def test_chat_stream_resets_per_turn_session_state(monkeypatch) -> None:
    """InMemorySessionService.get_session returns a deep copy; per-turn state must reset via state_delta."""
    import asyncio

    from app import main as main_mod
    from google.adk.events import Event, EventActions
    from google.adk.sessions import InMemorySessionService

    svc = InMemorySessionService()
    monkeypatch.setattr(main_mod, "session_service", svc)

    turn_num = 0

    async def fake_run_async(*, user_id, session_id, new_message, state_delta=None, **_kwargs):
        nonlocal turn_num
        turn_num += 1
        sess = await svc.get_session(
            app_name=main_mod.settings.app_name, user_id=user_id, session_id=session_id
        )
        assert sess is not None
        if state_delta:
            await svc.append_event(
                sess,
                Event(
                    invocation_id=f"inv_user_{turn_num}",
                    author="user",
                    actions=EventActions(state_delta=state_delta),
                ),
            )
            sess = await svc.get_session(
                app_name=main_mod.settings.app_name, user_id=user_id, session_id=session_id
            )
        cards = list(sess.state.get("ui_cards") or [])
        cards.append({"type": "MealLogConfirmCard", "data": {"name": f"Meal {turn_num}"}})
        await svc.append_event(
            sess,
            Event(
                invocation_id=f"inv_tool_{turn_num}",
                author="meal_planner_agent",
                actions=EventActions(
                    state_delta={
                        "ui_cards": cards,
                        "turn_tool_calls": int(sess.state.get("turn_tool_calls", 0)) + 1,
                    }
                ),
            ),
        )
        if False:
            yield  # pragma: no cover

    monkeypatch.setattr(main_mod.runner, "run_async", fake_run_async)

    class _DummyReq:
        def __init__(self) -> None:
            self.headers: dict[str, str] = {}

    async def _run_turn(msg: str, sid: str) -> dict:
        import json

        resp = await main_mod.chat_stream(main_mod.ChatRequest(message=msg, session_id=sid), _DummyReq())
        chunks = [chunk async for chunk in resp.body_iterator]
        raw = "".join(chunks)
        for block in raw.split("\n\n"):
            if block.startswith("event: final\n"):
                return json.loads(block.split("data: ", 1)[1])
        raise AssertionError(f"No final SSE event in {raw!r}")

    async def _exercise() -> None:
        first = await _run_turn("orange", "sess_multi")
        second = await _run_turn("chicken", "sess_multi")
        assert [c["data"]["name"] for c in first["cards"]] == ["Meal 1"]
        assert [c["data"]["name"] for c in second["cards"]] == ["Meal 2"]
        final_sess = await svc.get_session(
            app_name=main_mod.settings.app_name,
            user_id=main_mod.settings.default_user_id,
            session_id="sess_multi",
        )
        assert final_sess.state["turn_tool_calls"] == 1

    asyncio.run(_exercise())
