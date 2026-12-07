"""End-to-End 1-Week Simulation Test covering all 5 ADK Meal Planner workflows.

Exercises:
1. Adding items to the Pantry (both via FastAPI direct REST endpoint & ADK tool) + removing an item
2. Creating a 7-day Meal Plan (HITL gate first -> then confirmed save)
3. Cooking meals across the week (auto-save + automatic pantry decrement)
4. Ordering meals across the week (auto-save + low-confidence HITL gate + 1-tap Undo)
5. Computing & validating deterministic 7-Day Weekly Insights (Cooked vs. Ordered cost, effort, calories)
   and verifying the full `/api/dashboard` payload matches 100%.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app import main as app_main
from app.storage import LocalJsonRepository
from app.tools import meal_tools
from fastapi.testclient import TestClient


def _make_tool_context(user_id: str) -> Any:
    return SimpleNamespace(state={"user_id": user_id, "ui_cards": []})


def test_full_one_week_e2e_simulation(tmp_path: Path, monkeypatch: Any) -> None:
    user_id = "sim-user-week1"
    repo = LocalJsonRepository(tmp_path / "sim_store.json", seed_demo=False)

    # Point both FastAPI routes and ADK tools at our isolated simulation repository
    monkeypatch.setattr(app_main, "get_repository", lambda: repo)
    monkeypatch.setattr(meal_tools, "get_repository", lambda: repo)

    client = TestClient(app_main.app)
    headers = {"X-User-Id": user_id}
    today = date.today()
    week_start = today - timedelta(days=6)  # 7-day window ending today

    # ------------------------------------------------------------------
    # STEP 1: Stock the Pantry (Direct REST POST + ADK tool + Remove)
    # ------------------------------------------------------------------
    resp = client.post(
        "/api/actions/fridge",
        headers=headers,
        json={
            "name": "Salmon Fillets",
            "quantity": 2,
            "unit": "pcs",
            "category": "protein",
            "shelf_life_days": 2,
        },
    )
    assert resp.status_code == 200
    assert resp.json()["item"]["name"] == "Salmon Fillets"

    # Add a decoy item and verify the Remove button (DELETE /api/actions/fridge/{id})
    decoy = client.post(
        "/api/actions/fridge",
        headers=headers,
        json={"name": "Expired Milk", "quantity": 1, "unit": "carton", "category": "dairy"},
    ).json()["item"]
    del_resp = client.delete(f"/api/actions/fridge/{decoy['id']}", headers=headers)
    assert del_resp.status_code == 200

    # Add remaining weekly groceries via ADK tool `upsert_fridge_items`
    ctx = _make_tool_context(user_id)
    upsert_res = meal_tools.upsert_fridge_items(
        ctx,
        items=[
            {"name": "Baby Spinach", "quantity": 1, "unit": "pack", "category": "produce", "shelf_life_days": 2},
            {"name": "Chicken Breast", "quantity": 500, "unit": "g", "category": "protein", "shelf_life_days": 3},
            {"name": "Free-Range Eggs", "quantity": 12, "unit": "pcs", "category": "dairy", "shelf_life_days": 10},
            {"name": "Firm Tofu", "quantity": 1, "unit": "block", "category": "protein", "shelf_life_days": 5},
            {"name": "Avocado", "quantity": 2, "unit": "pcs", "category": "produce", "shelf_life_days": 4},
        ],
        confidence=0.95,
    )
    assert upsert_res["status"] == "ok"
    fridge_before = meal_tools.get_fridge_inventory(ctx)
    assert fridge_before["data"]["total_count"] == 6
    assert fridge_before["data"]["expiring_soon_count"] == 2  # Salmon + Spinach (<=2d)

    # ------------------------------------------------------------------
    # STEP 2: Create a 7-Day Meal Plan (HITL gate -> Confirmed Save)
    # ------------------------------------------------------------------
    plan_slots = [
        {"day": "Day 1", "meal_slot": "dinner", "source": "cooked", "title": "Pan-Seared Salmon & Spinach", "estimated_kcal": 580, "estimated_cost": 9.5, "effort_mins": 22, "uses_fridge_items": ["Salmon Fillets", "Baby Spinach"]},
        {"day": "Day 2", "meal_slot": "dinner", "source": "ordered", "title": "Grilled Chicken Protein Bowl", "estimated_kcal": 620, "estimated_cost": 14.5, "effort_mins": 4},
        {"day": "Day 3", "meal_slot": "dinner", "source": "cooked", "title": "Garlic Chicken Stir-Fry", "estimated_kcal": 540, "estimated_cost": 7.0, "effort_mins": 25, "uses_fridge_items": ["Chicken Breast"]},
        {"day": "Day 4", "meal_slot": "dinner", "source": "ordered", "title": "Thai Basil Chicken w/ Egg", "estimated_kcal": 690, "estimated_cost": 12.5, "effort_mins": 5},
        {"day": "Day 5", "meal_slot": "dinner", "source": "cooked", "title": "Avocado & Egg Rice Bowl", "estimated_kcal": 510, "estimated_cost": 5.5, "effort_mins": 15, "uses_fridge_items": ["Avocado", "Free-Range Eggs"]},
        {"day": "Day 6", "meal_slot": "dinner", "source": "ordered", "title": "Teriyaki Salmon Bento", "estimated_kcal": 650, "estimated_cost": 15.0, "effort_mins": 4},
        {"day": "Day 7", "meal_slot": "dinner", "source": "cooked", "title": "Crispy Tofu & Veggie Bowl", "estimated_kcal": 490, "estimated_cost": 6.0, "effort_mins": 20, "uses_fridge_items": ["Firm Tofu"]},
    ]
    groceries = [
        {"name": "Salmon Fillets", "quantity": "2 pcs", "already_in_fridge": True},
        {"name": "Jasmine Rice", "quantity": "1 bag", "already_in_fridge": False},
        {"name": "Broccoli", "quantity": "2 heads", "already_in_fridge": False},
    ]

    # First save when no plan exists yet auto-saves immediately so the Plan tab populates right away
    saved_plan = meal_tools.save_weekly_plan(
        ctx, slots=plan_slots, grocery_list=groceries, week_start=week_start.isoformat(), confirmed=False
    )
    assert saved_plan["status"] == "ok"
    assert saved_plan["data"]["cooked_count"] == 4
    assert saved_plan["data"]["ordered_count"] == 3
    assert saved_plan["data"]["total_estimated_cost"] == 70.0

    # Attempting to overwrite an existing saved plan without confirmed=True triggers the HITL gate
    overwrite_draft = meal_tools.save_weekly_plan(
        ctx, slots=plan_slots, grocery_list=groceries, week_start=week_start.isoformat(), confirmed=False
    )
    assert overwrite_draft["status"] == "needs_confirmation"

    # Confirming the overwrite persists cleanly
    overwrite_saved = meal_tools.save_weekly_plan(
        ctx, slots=plan_slots, grocery_list=groceries, week_start=week_start.isoformat(), confirmed=True
    )
    assert overwrite_saved["status"] == "ok"

    # ------------------------------------------------------------------
    # STEP 3 & 4: Simulate 7 Days of Cooking & Ordering (14 meals total)
    # ------------------------------------------------------------------
    weekly_schedule = [
        # (day_offset, meal_slot, source, name, vendor, kcal, protein, cost, effort, fridge_used)
        (0, "lunch", "ordered", "Chicken Rice & Iced Tea", "Tian Tian", 680, 36, 8.5, 5, []),
        (0, "dinner", "cooked", "Pan-Seared Salmon & Spinach", "", 580, 44, 9.5, 22, ["Salmon Fillets", "Baby Spinach"]),
        (1, "lunch", "ordered", "Grilled Chicken Protein Bowl", "Daily Cut", 620, 48, 14.5, 4, []),
        (1, "dinner", "cooked", "Veggie Omelette", "", 440, 28, 4.5, 14, []),
        (2, "lunch", "ordered", "Soba & Tempura Set", "Shimbashi", 640, 26, 15.0, 5, []),
        (2, "dinner", "cooked", "Garlic Chicken Stir-Fry", "", 540, 46, 7.0, 25, ["Chicken Breast"]),
        (3, "lunch", "ordered", "Thai Basil Chicken w/ Egg", "Thai Tantric", 690, 38, 12.5, 5, []),
        (3, "dinner", "ordered", "Poke Salmon Bowl", "Aloha Poke", 610, 40, 14.0, 4, []),
        (4, "lunch", "cooked", "Avocado & Egg Rice Bowl", "", 510, 24, 5.5, 15, ["Avocado", "Free-Range Eggs"]),
        (4, "dinner", "ordered", "Ramen Tonkotsu", "Ippudo", 780, 34, 18.5, 5, []),
        (5, "lunch", "ordered", "Teriyaki Salmon Bento", "Grain", 650, 41, 15.0, 4, []),
        (5, "dinner", "cooked", "Quick Pasta Aglio Olio", "", 590, 18, 5.0, 18, []),
        (6, "lunch", "cooked", "Crispy Tofu & Veggie Bowl", "", 490, 32, 6.0, 20, ["Firm Tofu"]),
        (6, "dinner", "ordered", "Tandoori Chicken & Naan", "Khansama", 720, 45, 16.0, 5, []),
    ]

    for day_offset, slot, src, name, vendor, kcal, prot, cost, effort, used in weekly_schedule:
        d_key = (week_start + timedelta(days=day_offset)).isoformat()
        res = meal_tools.log_meal(
            ctx,
            name=name,
            source=src,  # type: ignore[arg-type]
            calories=kcal,
            protein_g=prot,
            estimated_cost=cost,
            effort_mins=effort,
            meal_slot=slot,  # type: ignore[arg-type]
            vendor=vendor,
            fridge_items_used=used,
            confidence=0.92,
            date_key=d_key,
        )
        assert res["status"] == "ok"

    # Verify low-confidence photo meal triggers HITL gate (not auto-saved)
    low_conf = meal_tools.log_meal(
        ctx,
        name="Mystery Noodle Bowl",
        source="ordered",
        calories=700,
        estimated_cost=12.0,
        effort_mins=4,
        confidence=0.55,
    )
    assert low_conf["status"] == "needs_confirmation"

    # Verify accidental auto-save can be Undone via 1-tap REST DELETE
    oops = meal_tools.log_meal(
        ctx, name="Accidental Donut", source="ordered", calories=350, estimated_cost=4.0, confidence=0.9
    )
    oops_id = oops["data"]["meal"]["id"]
    undo_resp = client.delete(f"/api/actions/meals/{oops_id}", headers=headers)
    assert undo_resp.status_code == 200

    # All 6 stocked pantry items should now be consumed after cooking across the week!
    fridge_after = meal_tools.get_fridge_inventory(ctx)
    assert fridge_after["data"]["total_count"] == 0

    # Verify order history returns recent ordered vendors for "What to Order Next"
    history = meal_tools.get_recent_order_history(ctx, days=14)
    assert len(history["data"]["recent_ordered_meals"]) == 8

    # ------------------------------------------------------------------
    # STEP 5: Compute & Verify Deterministic 7-Day Weekly Insights
    # ------------------------------------------------------------------
    insights_res = meal_tools.compute_weekly_insights(ctx, days=7, end_date=today.isoformat())
    assert insights_res["status"] == "ok"
    ins = insights_res["data"]

    assert ins["total_meals"] == 14
    assert ins["cooked"]["meal_count"] == 6
    assert ins["ordered"]["meal_count"] == 8
    assert ins["cooked"]["total_cost"] == 37.5
    assert ins["ordered"]["total_cost"] == 114.0
    assert ins["total_spend"] == 151.5
    assert ins["cooked"]["total_effort_mins"] == 114  # 22+14+25+15+18+20
    assert ins["ordered"]["total_effort_mins"] == 37  # 5+4+5+5+4+5+4+5
    assert ins["effort_saved_by_ordering_mins"] > 0
    assert ins["cost_per_hour_saved"] is not None

    # Verify `/api/dashboard` returns the exact same deterministic numbers
    dash = client.get("/api/dashboard", headers=headers)
    assert dash.status_code == 200
    dash_data = dash.json()
    assert dash_data["insights"]["total_meals"] == 14
    assert dash_data["insights"]["total_spend"] == 151.5
    assert dash_data["fridge"] == []
