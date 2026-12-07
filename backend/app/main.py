"""Pillar 1: FastAPI SSE + Deterministic REST API + Mobile-First Web UI server."""

from __future__ import annotations

import base64
import json
import os
from collections.abc import AsyncIterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from google.genai import types
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from pydantic import BaseModel

from app.agent import runner, session_service
from app.config import get_settings
from app.models import (
    FridgeItem,
    FridgeStatus,
    GroceryItem,
    MealLog,
    MealSlot,
    MealSource,
    WeeklyPlan,
    WeeklyPlanSlot,
)
from app.models.schemas import FridgeCategory
from app.storage import get_repository
from app.telemetry import log_audit_event, setup_telemetry

settings = get_settings()

# Ensure Google GenAI SDK picks up Vertex AI / API key settings from config
os.environ.setdefault(
    "GOOGLE_GENAI_USE_VERTEXAI", "TRUE" if settings.google_genai_use_vertexai else "FALSE"
)
os.environ.setdefault("GOOGLE_CLOUD_PROJECT", settings.google_cloud_project)
os.environ.setdefault("GOOGLE_CLOUD_LOCATION", settings.google_cloud_location)
if settings.google_api_key:
    os.environ.setdefault("GOOGLE_API_KEY", settings.google_api_key)

tracer = setup_telemetry()

app = FastAPI(title="Meal Planner Agent", version="0.1.0")
FastAPIInstrumentor.instrument_app(app)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
(STATIC_DIR / "assets").mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _resolve_user_id(request: Request) -> str:
    """Resolve authenticated user_id (Firebase JWT in staging/prod; header/default in local dev)."""
    return request.headers.get("X-User-Id") or settings.default_user_id


class ChatRequest(BaseModel):
    message: str
    session_id: str | None = None
    image_base64: str | None = None
    image_mime_type: str = "image/jpeg"


class FridgeStatusPatch(BaseModel):
    status: FridgeStatus


class FridgeItemCreate(BaseModel):
    name: str
    quantity: float = 1.0
    unit: str = "pcs"
    category: FridgeCategory = "other"
    shelf_life_days: int = 7


class FridgeBulkCreate(BaseModel):
    items: list[dict[str, Any]]


class MealConfirmCreate(BaseModel):
    name: str
    source: MealSource = "ordered"
    calories: int
    protein_g: float = 0.0
    carbs_g: float = 0.0
    fat_g: float = 0.0
    estimated_cost: float = 0.0
    effort_mins: int = 5
    meal_slot: MealSlot = "lunch"
    vendor: str | None = None
    fridge_items_used: list[str] = []


class ProfilePatch(BaseModel):
    display_name: str | None = None
    email: str | None = None
    weekly_food_budget: float | None = None
    daily_kcal_target: int | None = None
    protein_target_g: int | None = None
    carbs_target_g: int | None = None
    fat_target_g: int | None = None
    currency: str | None = None
    default_effort_budget_mins_per_day: int | None = None
    dietary_rules: list[str] | None = None
    favorite_vendors: list[str] | None = None
    home_location: str | None = None


class WeeklyPlanSaveBody(BaseModel):
    week_start: str = ""
    slots: list[dict[str, Any]]
    grocery_list: list[dict[str, Any]] = []


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "model": settings.gemini_model, "storage": settings.storage_backend}


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/dashboard")
async def get_dashboard(request: Request) -> dict[str, Any]:
    """Deterministic dashboard snapshot (0 LLM tokens): daily budget, fridge, weekly insights, plan."""
    user_id = _resolve_user_id(request)
    repo = get_repository()
    today = date.today()
    week_start = (today - timedelta(days=today.weekday())).isoformat()

    profile = repo.get_profile(user_id)
    daily = repo.get_daily_summary(user_id, today)
    fridge = repo.list_fridge_items(user_id, include_consumed=False)
    insights = repo.get_weekly_insights(user_id, today - timedelta(days=6), today)
    plan = repo.get_weekly_plan(user_id, week_start)

    fridge_out = []
    for item in fridge:
        days_left = (item.expires_at - today).days if item.expires_at else None
        freshness = (
            "expired"
            if days_left is not None and days_left < 0
            else "expiring_soon"
            if days_left is not None and days_left <= 2
            else "fresh"
        )
        fridge_out.append({**item.model_dump(mode="json"), "days_left": days_left, "freshness": freshness})

    return {
        "profile": profile.model_dump(mode="json"),
        "daily": daily.model_dump(mode="json"),
        "fridge": fridge_out,
        "insights": insights.model_dump(mode="json"),
        "weekly_plan": plan.model_dump(mode="json") if plan else None,
    }


@app.post("/api/actions/plan")
async def save_plan_direct(body: WeeklyPlanSaveBody, request: Request) -> dict[str, Any]:
    """Deterministic 1-tap Save Plan button for draft WeeklyPlanCard."""
    user_id = _resolve_user_id(request)
    repo = get_repository()
    today = date.today()
    monday = (today - timedelta(days=today.weekday())).isoformat()
    key = body.week_start or monday
    parsed_slots = [WeeklyPlanSlot.model_validate(s) for s in body.slots]
    parsed_groceries = [GroceryItem.model_validate(g) for g in body.grocery_list]
    plan = WeeklyPlan(week_start=key, slots=parsed_slots, grocery_list=parsed_groceries)
    saved = repo.save_weekly_plan(user_id, plan)
    log_audit_event("weekly_plan_confirmed_direct", user_id, week_start=key, meals=len(saved.slots))
    return {"status": "ok", "plan": saved.model_dump(mode="json")}


@app.patch("/api/actions/profile")
async def patch_profile(body: ProfilePatch, request: Request) -> dict[str, Any]:
    """Deterministic 1-tap profile update (account info, weekly budget, goals, dietary preferences, vendors)."""
    user_id = _resolve_user_id(request)
    repo = get_repository()
    profile = repo.get_profile(user_id)
    if body.display_name is not None:
        profile.display_name = body.display_name.strip()
    if body.email is not None:
        profile.email = body.email.strip().lower()
    if body.weekly_food_budget is not None and body.weekly_food_budget > 0:
        profile.weekly_food_budget = round(float(body.weekly_food_budget), 2)
    if body.daily_kcal_target is not None and body.daily_kcal_target > 0:
        profile.daily_kcal_target = int(body.daily_kcal_target)
    if body.protein_target_g is not None and body.protein_target_g > 0:
        profile.protein_target_g = int(body.protein_target_g)
    if body.carbs_target_g is not None and body.carbs_target_g > 0:
        profile.carbs_target_g = int(body.carbs_target_g)
    if body.fat_target_g is not None and body.fat_target_g > 0:
        profile.fat_target_g = int(body.fat_target_g)
    if body.currency:
        profile.currency = body.currency.strip().upper()
    if body.default_effort_budget_mins_per_day is not None and body.default_effort_budget_mins_per_day >= 0:
        profile.default_effort_budget_mins_per_day = int(body.default_effort_budget_mins_per_day)
    if body.dietary_rules is not None:
        profile.dietary_rules = [r.strip() for r in body.dietary_rules if r.strip()]
    if body.favorite_vendors is not None:
        profile.favorite_vendors = [v.strip() for v in body.favorite_vendors if v.strip()]
    if body.home_location:
        profile.home_location = body.home_location.strip()
    saved = repo.save_profile(profile)
    log_audit_event("profile_patched_direct", user_id, weekly_food_budget=saved.weekly_food_budget)
    return {"status": "ok", "profile": saved.model_dump(mode="json")}


@app.post("/api/actions/meals")
async def confirm_meal_log(
    body: MealConfirmCreate, request: Request
) -> dict[str, Any]:
    """Deterministic 1-tap Confirm & Save for photo/low-confidence meal cards."""
    user_id = _resolve_user_id(request)
    repo = get_repository()
    meal = MealLog(
        name=body.name.strip(),
        source=body.source,
        calories=body.calories,
        protein_g=body.protein_g,
        carbs_g=body.carbs_g,
        fat_g=body.fat_g,
        estimated_cost=body.estimated_cost,
        effort_mins=body.effort_mins,
        meal_slot=body.meal_slot,
        vendor=body.vendor,
        fridge_items_used=body.fridge_items_used,
        write_mode="hitl_confirm",
    )
    saved = repo.add_meal_log(user_id, meal)
    if body.source == "cooked" and body.fridge_items_used:
        repo.decrement_fridge_items(user_id, body.fridge_items_used)
    log_audit_event("meal_confirmed_direct", user_id, meal_id=saved.id, calories=saved.calories)
    return {"status": "ok", "meal": saved.model_dump(mode="json")}


@app.post("/api/actions/fridge/bulk")
async def create_fridge_items_bulk(
    body: FridgeBulkCreate, request: Request
) -> dict[str, Any]:
    """Deterministic 1-tap Save All for photo-extracted fridge items."""
    user_id = _resolve_user_id(request)
    repo = get_repository()
    today = date.today()
    parsed: list[FridgeItem] = []
    for raw in body.items:
        exp = raw.get("expires_at")
        expires_at = (
            date.fromisoformat(exp)
            if isinstance(exp, str) and exp
            else today + timedelta(days=int(raw.get("shelf_life_days", 7)))
        )
        parsed.append(
            FridgeItem(
                name=str(raw.get("name", "Item")).strip(),
                quantity=float(raw.get("quantity", 1.0)),
                unit=str(raw.get("unit", "pcs")),
                category=raw.get("category", "other"),
                expires_at=expires_at,
            )
        )
    saved = repo.upsert_fridge_items(user_id, parsed)
    log_audit_event("fridge_bulk_confirmed", user_id, count=len(saved))
    return {"status": "ok", "count": len(saved)}


@app.delete("/api/actions/meals/{meal_id}")
async def undo_meal_log(meal_id: str, request: Request) -> dict[str, Any]:
    """Deterministic 1-tap Undo for auto-saved meal logs (feeds Auto-Save Undo Rate KPI)."""
    user_id = _resolve_user_id(request)
    repo = get_repository()
    deleted = repo.delete_meal_log(user_id, meal_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Meal log not found")
    log_audit_event("meal_undo", user_id, meal_id=meal_id, undo_triggered=True)
    return {"status": "deleted", "meal_id": meal_id}


@app.post("/api/actions/fridge")
async def create_fridge_item(
    body: FridgeItemCreate, request: Request
) -> dict[str, Any]:
    """Deterministic 1-tap add for pantry/fridge items (zero LLM latency)."""
    user_id = _resolve_user_id(request)
    repo = get_repository()
    item = FridgeItem(
        name=body.name.strip(),
        quantity=body.quantity,
        unit=body.unit.strip() or "pcs",
        category=body.category,
        expires_at=date.today() + timedelta(days=max(1, body.shelf_life_days)),
    )
    saved = repo.upsert_fridge_items(user_id, [item])
    log_audit_event("fridge_item_added_direct", user_id, item_id=saved[0].id, name=item.name)
    return {"status": "ok", "item": saved[0].model_dump(mode="json")}


@app.patch("/api/actions/fridge/{item_id}")
async def patch_fridge_item(
    item_id: str, body: FridgeStatusPatch, request: Request
) -> dict[str, Any]:
    """Deterministic 1-tap fridge item status update."""
    user_id = _resolve_user_id(request)
    repo = get_repository()
    updated = repo.update_fridge_item_status(user_id, item_id, body.status)
    if not updated:
        raise HTTPException(status_code=404, detail="Fridge item not found")
    log_audit_event("fridge_status_updated", user_id, item_id=item_id, status=body.status)
    return {"status": "ok", "item": updated.model_dump(mode="json")}


@app.delete("/api/actions/fridge/{item_id}")
async def delete_fridge_item(item_id: str, request: Request) -> dict[str, Any]:
    """Deterministic 1-tap permanent Remove button for pantry/fridge items."""
    user_id = _resolve_user_id(request)
    repo = get_repository()
    deleted = repo.delete_fridge_item(user_id, item_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Fridge item not found")
    log_audit_event("fridge_item_removed", user_id, item_id=item_id)
    return {"status": "deleted", "item_id": item_id}


@app.post("/api/chat/stream")
async def chat_stream(body: ChatRequest, request: Request) -> StreamingResponse:
    """Stream ADK Mono-Agent progress, structured UI cards, and final reply via SSE."""
    user_id = _resolve_user_id(request)
    session_id = body.session_id or f"sess_{uuid4().hex[:10]}"

    existing = await session_service.get_session(
        app_name=settings.app_name, user_id=user_id, session_id=session_id
    )
    if existing is None:
        await session_service.create_session(
            app_name=settings.app_name,
            user_id=user_id,
            session_id=session_id,
            state={"user_id": user_id, "ui_cards": [], "turn_tool_calls": 0, "skills_loaded": []},
        )
    turn_state_delta: dict[str, Any] = {
        "user_id": user_id,
        "ui_cards": [],
        "turn_tool_calls": 0,
    }

    parts: list[types.Part] = [types.Part.from_text(text=body.message)]
    if body.image_base64:
        raw_b64 = body.image_base64.split(",", 1)[-1]
        parts.append(
            types.Part.from_bytes(
                data=base64.b64decode(raw_b64), mime_type=body.image_mime_type
            )
        )
    content = types.Content(role="user", parts=parts)

    async def event_generator() -> AsyncIterator[str]:
        def _sse(event: str, data: dict[str, Any]) -> str:
            return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"

        yield _sse("session", {"session_id": session_id})
        final_text = ""

        try:
            with tracer.start_as_current_span("meal_agent.turn") as span:
                async for event in runner.run_async(
                    user_id=user_id,
                    session_id=session_id,
                    new_message=content,
                    state_delta=turn_state_delta,
                ):
                    if event.content and event.content.parts:
                        for part in event.content.parts:
                            if getattr(part, "function_call", None):
                                fc = part.function_call
                                yield _sse("tool_call", {"name": fc.name})
                            elif getattr(part, "text", None) and event.is_final_response():
                                final_text += part.text

                sess = await session_service.get_session(
                    app_name=settings.app_name, user_id=user_id, session_id=session_id
                )
                cards = list(sess.state.get("ui_cards") or []) if sess else []
                span.set_attribute("meal_agent.card_count", len(cards))

                yield _sse(
                    "final",
                    {
                        "session_id": session_id,
                        "text": final_text.strip(),
                        "cards": cards,
                    },
                )
        except Exception as exc:  # noqa: BLE001  # pragma: no cover - runtime safety
            msg = str(exc)
            if "RefreshError" in type(exc).__name__ or "metadata.google.internal" in msg or "DefaultCredentialsError" in type(exc).__name__:
                msg = (
                    "Vertex AI Application Default Credentials (ADC) not found on this machine. "
                    "Run once in your terminal: gcloud auth application-default login --project=ces-japac-demos "
                    "(or set GOOGLE_GENAI_USE_VERTEXAI=false and GOOGLE_API_KEY=... in .env), then retry."
                )
            yield _sse("error", {"message": msg})

    return StreamingResponse(event_generator(), media_type="text/event-stream")
