"""Pillar 3: Google ADK Mono-Agent + Multi-Skills (SkillToolset) + Callback Control Plane."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.memory import BaseMemoryService, InMemoryMemoryService, VertexAiMemoryBankService
from google.adk.models import LlmRequest
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService, Session
from google.adk.skills import load_skill_from_dir
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.skill_toolset import SkillToolset
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry import trace

from app.config import get_settings
from app.storage import get_repository
from app.telemetry import hash_user_id, log_audit_event, log_tool_intent, log_tool_outcome
from app.tools import ALL_MEAL_TOOLS
from app.tools.meal_tools import (
    compute_weekly_insights,
    get_daily_summary,
    get_fridge_inventory,
    get_weekly_plan,
    save_weekly_plan,
)

logger = logging.getLogger("meal_agent.orchestration")
tracer = trace.get_tracer("meal-planner-agent")
_background_tasks: set[asyncio.Task[Any]] = set()

SKILLS_DIR = Path(__file__).resolve().parent / "skills"

ROOT_INSTRUCTION = """You are Chef Dumpling, a warm, upbeat, ultra-concise personal Meal Planner Agent.
You help the user with:
1. Logging meals & tracking daily calories/macros (cooked vs. ordered)
2. Managing fridge & pantry inventory (prioritizing expiring items)
3. Recommending what to order next (or a quick-cook nudge if fridge items expire soon)
4. Building realistic 7-day meal plans (cook/order mix + grocery list)
5. Sharing weekly Cooked vs. Ordered insights (cost, effort minutes, calories)

Speed & Photo Fast-Path:
- When the user uploads a **meal photo**, immediately identify the dish, estimate calories, protein, carbs, fat, cost, and effort, and call `log_meal` directly in 1 step (skip `list_skills`/`load_skill` for simple photo logging). Use `confidence=0.75` for ambiguous portions so the user gets a 1-tap Confirm button, or `confidence=0.85` if clearly identifiable.
- When the user uploads a **fridge or grocery photo**, immediately extract the visible items with realistic shelf-life days and call `upsert_fridge_items` directly in 1 step (use `confidence=0.75` so the user can review and tap Save All).
- For complex multi-step requests (weekly plans, order recommendations, weekly insights), load the relevant skill SOP on demand.

Style Rules (CRITICAL):
- Write like a friendly, savvy foodie friend — NEVER like a robotic prompt, JSON dump, or checklist.
- Keep prose to **2–4 short, punchy lines max**. The UI automatically renders rich visual cards for meals, macros, fridge items, plans, and insights, so do NOT repeat raw numbers in long bullet lists or markdown tables.
- NEVER calculate daily totals, weekly spend, or effort sums in your head — always call `get_daily_summary` or `compute_weekly_insights`.
- Always respect the user's dietary hard-rules and remaining daily calorie/protein budget shown in the Live Context Header.
"""


def _build_live_context_header(user_id: str) -> str:
    """Compact (~250 token) dynamic header injected fresh on every turn via before_model_callback."""
    repo = get_repository()
    today = date.today()
    profile = repo.get_profile(user_id)
    summary = repo.get_daily_summary(user_id, today)
    fridge = repo.list_fridge_items(user_id, include_consumed=False)

    expiring = []
    for item in fridge:
        if item.expires_at:
            days_left = (item.expires_at - today).days
            if days_left <= 2:
                expiring.append(f"{item.name} ({days_left}d)")
    expiring_str = ", ".join(expiring[:5]) if expiring else "none"
    rules_str = ", ".join(profile.dietary_rules) if profile.dietary_rules else "none"

    return (
        f"[LIVE CONTEXT | {today.isoformat()}]\n"
        f"- Daily Budget: {summary.consumed_kcal}/{summary.target_kcal} kcal "
        f"(Remaining: {summary.remaining_kcal} kcal) | Protein: {summary.protein_g}/{summary.protein_target_g}g\n"
        f"- Weekly Food Budget: {profile.currency} {profile.weekly_food_budget:.0f} | "
        f"Effort Cap: {profile.default_effort_budget_mins_per_day} mins/day | Location: {profile.home_location}\n"
        f"- Dietary Hard-Rules: {rules_str}\n"
        f"- Expiring Fridge Items (<=48h): {expiring_str} (Total fridge items: {len(fridge)})"
    )


def route_model_for_request(
    user_text: str, has_image: bool = False
) -> tuple[str, str, types.ThinkingLevel | None]:
    """Dynamic model & thinking-tier router based on task complexity.

    Returns `(model_id, routing_tier, thinking_level)`:
    - Deep multi-constraint 7-day planning -> `gemini_planning_model` (Gemini 4 Neon, MEDIUM thinking)
    - Multimodal vision or daily recommendations -> `gemini_model` (Gemini 4 Neon, LOW thinking)
    - Lightweight deterministic lookups (status/summary/pantry list) -> `gemini_fast_model` (Gemini 2.5 Flash)
    """
    settings = get_settings()
    low = (user_text or "").lower()

    if any(k in low for k in ("7-day", "7 day", "weekly plan", "meal plan", "weekly menu", "plan my week")):
        return settings.gemini_planning_model, "planning_deep", types.ThinkingLevel.MEDIUM

    if has_image:
        return settings.gemini_model, "multimodal_vision", types.ThinkingLevel.LOW

    lightweight_triggers = (
        "how many calories left",
        "what is in my fridge",
        "what's in my fridge",
        "show my pantry",
        "daily summary",
        "weekly insights",
    )
    if any(k in low for k in lightweight_triggers) and len(low) < 90:
        return settings.gemini_fast_model, "fast_lookup", None

    return settings.gemini_model, "standard_chat", types.ThinkingLevel.LOW


def _extract_latest_user_turn(llm_request: LlmRequest) -> tuple[str, bool]:
    """Extract latest user message text and whether it includes an image attachment."""
    text_parts: list[str] = []
    has_image = False
    for content in reversed(llm_request.contents or []):
        if getattr(content, "role", None) == "user":
            for part in content.parts or []:
                if getattr(part, "text", None):
                    text_parts.append(part.text)
                if getattr(part, "inline_data", None) or getattr(part, "file_data", None):
                    has_image = True
            break
    return " ".join(text_parts), has_image


def before_model_callback(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Any:
    """Inject live operational context header, apply dynamic model routing, and record trace metadata."""
    user_id = str(callback_context.state.get("user_id") or get_settings().default_user_id)
    header = _build_live_context_header(user_id)

    user_text, has_image = _extract_latest_user_turn(llm_request)
    routed_model, routing_tier, thinking_level = route_model_for_request(user_text, has_image=has_image)
    llm_request.model = routed_model

    span = trace.get_current_span()
    if span:
        span.set_attribute("meal_agent.user_hash", hash_user_id(user_id))
        span.set_attribute("meal_agent.routed_model", routed_model)
        span.set_attribute("meal_agent.routing_tier", routing_tier)

    if llm_request.config is None:
        llm_request.config = types.GenerateContentConfig()

    if thinking_level is not None and "neon" in routed_model:
        llm_request.config.thinking_config = types.ThinkingConfig(thinking_level=thinking_level)
    elif "neon" not in routed_model:
        llm_request.config.thinking_config = None

    existing_sys = llm_request.config.system_instruction
    if isinstance(existing_sys, str):
        llm_request.config.system_instruction = f"{existing_sys}\n\n{header}"
    elif isinstance(existing_sys, types.Content):
        parts = list(existing_sys.parts or [])
        parts.append(types.Part.from_text(text=f"\n\n{header}"))
        llm_request.config.system_instruction = types.Content(role="system", parts=parts)
    else:
        llm_request.config.system_instruction = header
    return None


def before_tool_callback(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext
) -> dict[str, Any] | None:
    """Enforce loop guard and emit explicit pre-execution INTENT telemetry with PII redaction."""
    settings = get_settings()
    user_id = str(tool_context.state.get("user_id") or settings.default_user_id)
    count = int(tool_context.state.get("turn_tool_calls", 0)) + 1
    tool_context.state["turn_tool_calls"] = count

    action_id = f"act_{uuid4().hex[:10]}"
    pending = dict(tool_context.state.get("pending_tool_intents") or {})
    pending[tool.name] = {"action_id": action_id, "started_at": time.perf_counter()}
    tool_context.state["pending_tool_intents"] = pending

    log_tool_intent(
        action_id=action_id,
        tool_name=tool.name,
        user_id=user_id,
        intended_args=args if isinstance(args, dict) else {},
        turn_tool_call_index=count,
    )

    span = trace.get_current_span()
    if span:
        span.set_attribute("meal_agent.last_tool", tool.name)
        span.set_attribute("meal_agent.turn_tool_calls", count)

    if count > settings.max_tool_calls_per_turn:
        logger.warning("Tool call cap exceeded (%s) on tool %s", count, tool.name)
        log_tool_outcome(
            action_id=action_id,
            tool_name=tool.name,
            user_id=user_id,
            status="blocked_loop_guard",
            latency_ms=0.0,
            error_hint="Max tool calls per turn exceeded",
        )
        return {
            "status": "error",
            "error_hint": (
                f"Reached max tool calls ({settings.max_tool_calls_per_turn}) for this turn. "
                "Respond concisely to the user with the information gathered so far."
            ),
        }
    return None


def after_tool_callback(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
    tool_response: dict[str, Any],
) -> dict[str, Any] | None:
    """Emit correlated post-execution OUTCOME telemetry and track loaded skills."""
    user_id = str(tool_context.state.get("user_id") or get_settings().default_user_id)
    pending = dict(tool_context.state.get("pending_tool_intents") or {})
    meta = pending.pop(tool.name, None) or {}
    tool_context.state["pending_tool_intents"] = pending

    action_id = str(meta.get("action_id") or f"act_{uuid4().hex[:10]}")
    started_at = float(meta.get("started_at") or time.perf_counter())
    latency_ms = max(0.0, (time.perf_counter() - started_at) * 1000.0)

    status = str(tool_response.get("status", "ok")) if isinstance(tool_response, dict) else "ok"
    card_type = tool_response.get("card_type") if isinstance(tool_response, dict) else None
    error_hint = tool_response.get("error_hint") if isinstance(tool_response, dict) else None

    log_tool_outcome(
        action_id=action_id,
        tool_name=tool.name,
        user_id=user_id,
        status=status,
        latency_ms=latency_ms,
        card_type=card_type,
        error_hint=error_hint,
    )

    if "skill" in tool.name.lower() and isinstance(args, dict):
        skill_name = args.get("skill_name") or args.get("name")
        if skill_name:
            loaded = list(tool_context.state.get("skills_loaded") or [])
            if skill_name not in loaded:
                loaded.append(skill_name)
                tool_context.state["skills_loaded"] = loaded
            span = trace.get_current_span()
            if span:
                span.set_attribute("meal_agent.skills_loaded", ",".join(loaded))
    return None


async def _consolidate_session_memory_async(
    session: Session, mem_service: BaseMemoryService, user_id: str
) -> None:
    """Background coroutine that consolidates durable user preferences into Memory Bank off the critical path."""
    started = time.perf_counter()
    try:
        with tracer.start_as_current_span("meal_agent.memory.consolidate_async") as span:
            span.set_attribute("meal_agent.user_hash", hash_user_id(user_id))
            await mem_service.add_session_to_memory(session)
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            span.set_attribute("meal_agent.memory.latency_ms", elapsed_ms)
            log_audit_event(
                "memory_consolidated_async",
                user_id,
                session_id=session.id,
                latency_ms=elapsed_ms,
                status="ok",
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Async memory consolidation failed (non-blocking): %s", exc)


def schedule_memory_consolidation(
    session: Session, mem_service: BaseMemoryService | None = None
) -> asyncio.Task[Any] | None:
    """Fire-and-forget async background task for expensive memory generation & consolidation."""
    target_service = mem_service or memory_service
    user_id = str(session.state.get("user_id") or session.user_id)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(_consolidate_session_memory_async(session, target_service, user_id))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


def after_agent_callback(callback_context: CallbackContext) -> Any:
    """Schedule non-blocking async memory consolidation after the agent completes a turn."""
    inv_ctx = getattr(callback_context, "_invocation_context", None)
    session = getattr(inv_ctx, "session", None) if inv_ctx is not None else None
    mem_svc = getattr(inv_ctx, "memory_service", None) if inv_ctx is not None else None
    if session is not None:
        schedule_memory_consolidation(session, mem_svc or memory_service)
    return None


def build_memory_service() -> BaseMemoryService:
    """Use Vertex AI Memory Bank when configured, otherwise InMemoryMemoryService for local dev."""
    settings = get_settings()
    if settings.memory_bank_agent_engine_id:
        return VertexAiMemoryBankService(
            project=settings.google_cloud_project,
            location=settings.google_cloud_location,
            agent_engine_id=settings.memory_bank_agent_engine_id,
        )
    return InMemoryMemoryService()


def create_weekly_planner_subagent() -> LlmAgent:
    """Specialist sub-agent on the deep-planning model tier for 7-day multi-constraint meal plans."""
    settings = get_settings()
    return LlmAgent(
        name="weekly_planner_agent",
        model=settings.gemini_planning_model,
        description=(
            "Specialist sub-agent for generating and optimizing 7-day meal plans (cook vs. order mix) "
            "and deduplicated grocery lists around calorie, budget, effort, and expiring pantry constraints."
        ),
        instruction=(
            "You are the Weekly Meal Planning Specialist. Always inspect `get_fridge_inventory` and "
            "`get_weekly_plan`, prioritize expiring fridge items in Days 1-3, respect dietary hard-rules "
            "and weekly spend budget, and persist via `save_weekly_plan`. Keep your reply to 2-3 punchy lines."
        ),
        generate_content_config=types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM)
        ),
        tools=[get_fridge_inventory, get_weekly_plan, save_weekly_plan],
        before_model_callback=before_model_callback,
        before_tool_callback=before_tool_callback,
        after_tool_callback=after_tool_callback,
    )


def create_weekly_insights_subagent() -> LlmAgent:
    """Fast-tier specialist sub-agent for deterministic Cooked vs. Ordered analytics and coaching."""
    settings = get_settings()
    return LlmAgent(
        name="weekly_insights_agent",
        model=settings.gemini_fast_model,
        description=(
            "Specialist sub-agent for computing and explaining weekly Cooked vs. Ordered spend, "
            "active kitchen effort minutes, cost per hour saved, and calorie adherence."
        ),
        instruction=(
            "You are the Weekly Insights Analyst. ALWAYS call `compute_weekly_insights` (never do math "
            "in your head), cite exact spend/effort tradeoffs, and share 2 concise, actionable nudges."
        ),
        tools=[compute_weekly_insights, get_daily_summary],
        before_model_callback=before_model_callback,
        before_tool_callback=before_tool_callback,
        after_tool_callback=after_tool_callback,
    )


def create_meal_planner_agent() -> LlmAgent:
    """Construct the ADK Coordinator Agent with Multi-Skills, Specialist Sub-Agents, and Model Routing."""
    settings = get_settings()
    loaded_skills = [
        load_skill_from_dir(skill_md.parent)
        for skill_md in sorted(SKILLS_DIR.glob("*/SKILL.md"))
    ]
    skill_toolset = SkillToolset(skills=loaded_skills)
    return LlmAgent(
        name="meal_planner_agent",
        model=settings.gemini_model,
        description="Personal Meal Planner Coordinator with 5 modular skills, specialist sub-agents, and dynamic model routing.",
        instruction=ROOT_INSTRUCTION,
        generate_content_config=types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
        ),
        tools=[skill_toolset, *ALL_MEAL_TOOLS],
        sub_agents=[
            create_weekly_planner_subagent(),
            create_weekly_insights_subagent(),
        ],
        before_model_callback=before_model_callback,
        before_tool_callback=before_tool_callback,
        after_tool_callback=after_tool_callback,
        after_agent_callback=after_agent_callback,
    )


session_service = InMemorySessionService()
memory_service = build_memory_service()
root_agent = create_meal_planner_agent()
runner = Runner(
    agent=root_agent,
    app_name=get_settings().app_name,
    session_service=session_service,
    memory_service=memory_service,
)
