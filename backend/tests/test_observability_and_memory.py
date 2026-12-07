"""Tests for Pillar 1-5 upgrades: strict Pydantic inputs, Intent->Outcome logging, active PII redaction, async memory consolidation, and Golden Eval Harness."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app.agent import (
    after_tool_callback,
    before_tool_callback,
    create_meal_planner_agent,
    route_model_for_request,
    schedule_memory_consolidation,
)
from app.models import FridgeItemInput, GroceryItemInput, WeeklyPlanSlotInput
from app.pii import PIIRedactor, redact_pii
from app.telemetry import _JsonLogFormatter


def test_active_pii_redactor_scrubs_sensitive_data() -> None:
    redactor = PIIRedactor(enable_cloud_dlp=False)
    raw = "Email me at jane.doe@example.com or +65 9123 4567; NRIC S1234567A; key AIzaSyD1234567890123456789012345678901234"
    cleaned = redactor.redact_text(raw)
    assert "jane.doe@example.com" not in cleaned
    assert "9123 4567" not in cleaned
    assert "S1234567A" not in cleaned
    assert "AIzaSyD" not in cleaned
    assert "[REDACTED_EMAIL]" in cleaned
    assert "[REDACTED_PHONE]" in cleaned
    assert "[REDACTED_SG_NRIC]" in cleaned

    nested = redact_pii({"email": "secret@corp.com", "note": "Call +65 8888 7777"})
    assert nested["email"] == "[REDACTED_EMAIL]"
    assert "[REDACTED_PHONE]" in nested["note"]


def test_json_log_formatter_redacts_pii() -> None:
    formatter = _JsonLogFormatter()
    record = logging.LogRecord(
        name="meal_agent.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="User email is alice@example.com",
        args=(),
        exc_info=None,
    )
    record.audit_fields = {"email": "alice@example.com", "action": "test"}  # type: ignore[attr-defined]
    rendered = json.loads(formatter.format(record))
    assert "alice@example.com" not in rendered["message"]
    assert rendered["email"] == "[REDACTED_EMAIL]"


def test_explicit_intent_and_outcome_logging_correlates_action_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tool = SimpleNamespace(name="log_meal")
    ctx = SimpleNamespace(state={"user_id": "u-trace", "turn_tool_calls": 0})

    with caplog.at_level(logging.INFO, logger="meal_agent.intent_outcome"):
        res_before = before_tool_callback(
            tool, {"name": "Chicken Rice", "email": "leak@example.com"}, ctx  # type: ignore[arg-type]
        )
        assert res_before is None
        after_tool_callback(
            tool,
            {"name": "Chicken Rice"},
            ctx,  # type: ignore[arg-type]
            {"status": "ok", "card_type": "MealLogConfirmCard"},
        )

    intent_rec = next(r for r in caplog.records if getattr(r, "audit_fields", {}).get("event_type") == "tool_intent")
    outcome_rec = next(r for r in caplog.records if getattr(r, "audit_fields", {}).get("event_type") == "tool_outcome")

    intent_fields = intent_rec.audit_fields  # type: ignore[attr-defined]
    outcome_fields = outcome_rec.audit_fields  # type: ignore[attr-defined]

    assert intent_fields["action_id"] == outcome_fields["action_id"]
    assert intent_fields["phase"] == "pre_execution"
    assert outcome_fields["phase"] == "post_execution"
    assert intent_fields["intended_args"]["email"] == "[REDACTED_EMAIL]"
    assert outcome_fields["status"] == "ok"
    assert outcome_fields["latency_ms"] >= 0.0


@pytest.mark.asyncio
async def test_async_background_memory_consolidation() -> None:
    called = asyncio.Event()
    consolidated_ids: list[str] = []

    class _FakeMemoryService:
        async def add_session_to_memory(self, session: Any) -> None:
            await asyncio.sleep(0.01)
            consolidated_ids.append(session.id)
            called.set()

    fake_session = SimpleNamespace(id="sess_bg_1", user_id="u-bg", state={"user_id": "u-bg"})
    task = schedule_memory_consolidation(fake_session, _FakeMemoryService())  # type: ignore[arg-type]
    assert task is not None
    # Non-blocking: task has not finished synchronously on creation
    assert not called.is_set()
    await asyncio.wait_for(called.wait(), timeout=1.0)
    assert consolidated_ids == ["sess_bg_1"]


def test_strict_pydantic_tool_input_models() -> None:
    fridge_in = FridgeItemInput.model_validate({"name": "Spinach", "quantity": 2, "unit": "pack"})
    assert fridge_in.name == "Spinach"

    slot_in = WeeklyPlanSlotInput.model_validate(
        {"day": "Mon", "slot": "lunch", "source": "ordered", "dish": "Poke Bowl", "calories": 610, "cost": 14.0}
    )
    assert slot_in.title == "Poke Bowl"
    assert slot_in.estimated_kcal == 610
    assert slot_in.estimated_cost == 14.0

    groc_in = GroceryItemInput.model_validate({"item": "Eggs", "qty": "12 pcs"})
    assert groc_in.name == "Eggs"
    assert groc_in.quantity == "12 pcs"


def test_golden_eval_harness_passes_all_cases() -> None:
    import importlib.util

    eval_script = Path(__file__).resolve().parents[2] / "evals" / "run_evals.py"
    spec = importlib.util.spec_from_file_location("run_evals", eval_script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    report = mod.run_evalset()
    assert report["total"] >= 10
    assert report["pass_rate"] == 1.0


def test_multi_agent_topology_and_dynamic_model_routing() -> None:
    agent = create_meal_planner_agent()
    sub_names = {sa.name for sa in agent.sub_agents}
    assert sub_names == {"weekly_planner_agent", "weekly_insights_agent"}

    fast_model, fast_tier, _ = route_model_for_request("what's in my fridge")
    assert fast_tier == "fast_lookup"
    assert fast_model == "gemini-2.5-flash"

    plan_model, plan_tier, plan_thinking = route_model_for_request("Create a 7-day meal plan for this week")
    assert plan_tier == "planning_deep"
    assert plan_model == "gemini-4-neon"
    assert plan_thinking is not None

    vis_model, vis_tier, _ = route_model_for_request("Analyze this photo", has_image=True)
    assert vis_tier == "multimodal_vision"
    assert vis_model == "gemini-4-neon"


def test_secret_manager_loader_env_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.secrets import get_secret

    get_secret.cache_clear()
    monkeypatch.setenv("MEAL_PLANNER_TEST_SECRET", "top-secret-value")
    assert get_secret("meal-planner-test-secret", project_id="your-gcp-project-id") == "top-secret-value"
    get_secret.cache_clear()
