"""Pillar 3: Google ADK Mono-Agent + Multi-Skills (SkillToolset) + Callback Control Plane."""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.memory import BaseMemoryService, InMemoryMemoryService, VertexAiMemoryBankService
from google.adk.models import LlmRequest
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.skills import load_skill_from_dir
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.skill_toolset import SkillToolset
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry import trace

from app.config import get_settings
from app.storage import get_repository
from app.telemetry import hash_user_id
from app.tools import ALL_MEAL_TOOLS

logger = logging.getLogger("meal_agent.orchestration")
tracer = trace.get_tracer("meal-planner-agent")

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


def before_model_callback(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Any:
    """Inject live operational context header and record turn tracing metadata."""
    user_id = str(callback_context.state.get("user_id") or get_settings().default_user_id)
    header = _build_live_context_header(user_id)

    span = trace.get_current_span()
    if span:
        span.set_attribute("meal_agent.user_hash", hash_user_id(user_id))

    if llm_request.config is None:
        llm_request.config = types.GenerateContentConfig()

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
    """Enforce loop guard (max tool calls per turn) and record span telemetry."""
    settings = get_settings()
    count = int(tool_context.state.get("turn_tool_calls", 0)) + 1
    tool_context.state["turn_tool_calls"] = count

    span = trace.get_current_span()
    if span:
        span.set_attribute("meal_agent.last_tool", tool.name)
        span.set_attribute("meal_agent.turn_tool_calls", count)

    if count > settings.max_tool_calls_per_turn:
        logger.warning("Tool call cap exceeded (%s) on tool %s", count, tool.name)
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
    """Track loaded skills in OpenTelemetry spans."""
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


def create_meal_planner_agent() -> LlmAgent:
    """Construct the ADK Mono-Agent with progressive Multi-Skill loading and deterministic callbacks."""
    settings = get_settings()
    loaded_skills = [
        load_skill_from_dir(skill_md.parent)
        for skill_md in sorted(SKILLS_DIR.glob("*/SKILL.md"))
    ]
    skill_toolset = SkillToolset(skills=loaded_skills)
    return LlmAgent(
        name="meal_planner_agent",
        model=settings.gemini_model,
        description="Personal Meal Planner Mono-Agent with 5 modular skills.",
        instruction=ROOT_INSTRUCTION,
        generate_content_config=types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
        ),
        tools=[skill_toolset, *ALL_MEAL_TOOLS],
        before_model_callback=before_model_callback,
        before_tool_callback=before_tool_callback,
        after_tool_callback=after_tool_callback,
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
