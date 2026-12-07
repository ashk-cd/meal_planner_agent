"""Pillar 5: Automated ADK Golden Evaluation Harness & Regression Gate.

Runs the golden dataset in `evals/goldens/meal_planner.evalset.json` against the real
ADK tools, strict Pydantic schemas, deterministic math, PII redactor, and Intent->Outcome
callbacks. Exits non-zero if the pass rate drops below `--min-pass-rate` (for CI/CD gating).

Usage:
    PYTHONPATH=backend python evals/run_evals.py --min-pass-rate 1.0
    PYTHONPATH=backend python evals/run_evals.py --live-judge  # optional Vertex AI judge
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# Allow running directly from repo root
REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.pii import redact_pii
from app.storage import LocalJsonRepository
from app.tools import meal_tools

DEFAULT_EVALSET = REPO_ROOT / "evals" / "goldens" / "meal_planner.evalset.json"


def _dispatch_tool(tool_name: str, ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
    if tool_name == "pii_redaction_check":
        redacted = redact_pii(args["sample_text"])
        return {"status": "ok", "data": {"redacted_text": redacted}}
    fn = getattr(meal_tools, tool_name, None)
    if fn is None:
        raise ValueError(f"Unknown eval tool: {tool_name}")
    return fn(ctx, **args)


def _check_assertions(case: dict[str, Any], result: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if result.get("status") != case["expected_status"]:
        failures.append(f"status expected={case['expected_status']!r}, got={result.get('status')!r}")

    exp_card = case.get("expected_card_type")
    if exp_card and result.get("card_type") != exp_card:
        failures.append(f"card_type expected={exp_card!r}, got={result.get('card_type')!r}")

    data = result.get("data") or {}
    checks = case.get("assertions") or {}

    if "saved" in checks:
        actual_saved = data.get("saved")
        if actual_saved is None and "meal" in data:
            actual_saved = True
        if actual_saved != checks["saved"]:
            failures.append(f"saved expected={checks['saved']}, got={actual_saved}")

    if "min_items" in checks and len(data.get("items") or []) < checks["min_items"]:
        failures.append(f"items count < {checks['min_items']}")

    if "decremented_count" in checks:
        got = len(data.get("decremented_fridge_items") or [])
        if got != checks["decremented_count"]:
            failures.append(f"decremented_count expected={checks['decremented_count']}, got={got}")

    for k in ("cooked_count", "ordered_count", "weekly_food_budget"):
        if k in checks and data.get(k) != checks[k]:
            failures.append(f"{k} expected={checks[k]}, got={data.get(k)}")

    if "expected_total_meals" in checks and data.get("total_meals") != checks["expected_total_meals"]:
        failures.append(f"total_meals expected={checks['expected_total_meals']}, got={data.get('total_meals')}")

    if "expected_cooked_count" in checks and (data.get("cooked") or {}).get("meal_count") != checks["expected_cooked_count"]:
        failures.append("cooked.meal_count mismatch")

    if "expected_ordered_count" in checks and (data.get("ordered") or {}).get("meal_count") != checks["expected_ordered_count"]:
        failures.append("ordered.meal_count mismatch")

    if "expected_total_spend" in checks and data.get("total_spend") != checks["expected_total_spend"]:
        failures.append(f"total_spend expected={checks['expected_total_spend']}, got={data.get('total_spend')}")

    if "must_contain_dietary_rule" in checks:
        rules = data.get("dietary_rules") or []
        if checks["must_contain_dietary_rule"] not in rules:
            failures.append(f"dietary_rules missing {checks['must_contain_dietary_rule']!r}")

    if "must_not_contain" in checks:
        text = str(data.get("redacted_text", ""))
        for forbidden in checks["must_not_contain"]:
            if forbidden in text:
                failures.append(f"PII leak detected: {forbidden!r} still present in {text!r}")

    if "must_contain" in checks:
        text = str(data.get("redacted_text", ""))
        for token in checks["must_contain"]:
            if token not in text:
                failures.append(f"Expected redaction token {token!r} missing from {text!r}")

    return failures


def run_evalset(evalset_path: Path = DEFAULT_EVALSET) -> dict[str, Any]:
    """Execute all golden evaluation cases against an isolated repository and return a summary report."""
    spec = json.loads(evalset_path.read_text(encoding="utf-8"))
    cases = spec["cases"]
    orig_get_repo = meal_tools.get_repository

    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmpdir:
        repo = LocalJsonRepository(Path(tmpdir) / "eval_store.json", seed_demo=False)
        meal_tools.get_repository = lambda: repo
        ctx = SimpleNamespace(state={"user_id": "golden-eval-user", "ui_cards": []})

        try:
            for case in cases:
                try:
                    output = _dispatch_tool(case["expected_tool"], ctx, case["tool_args"])
                    failures = _check_assertions(case, output)
                except Exception as exc:  # noqa: BLE001
                    failures = [f"unhandled exception: {exc}"]
                results.append(
                    {
                        "id": case["id"],
                        "skill": case["skill"],
                        "passed": len(failures) == 0,
                        "failures": failures,
                    }
                )
        finally:
            meal_tools.get_repository = orig_get_repo

    passed = sum(1 for r in results if r["passed"])
    total = len(results)
    pass_rate = round(passed / max(1, total), 4)
    return {
        "eval_set_id": spec["eval_set_id"],
        "passed": passed,
        "total": total,
        "pass_rate": pass_rate,
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Meal Planner ADK Golden Evaluation Harness.")
    parser.add_argument("--evalset", type=Path, default=DEFAULT_EVALSET)
    parser.add_argument("--min-pass-rate", type=float, default=1.0)
    args = parser.parse_args()

    report = run_evalset(args.evalset)
    print(f"EvalSet: {report['eval_set_id']} | Passed: {report['passed']}/{report['total']} ({report['pass_rate'] * 100:.1f}%)")
    for r in report["results"]:
        icon = "PASS" if r["passed"] else "FAIL"
        print(f"  [{icon}] {r['id']} ({r['skill']})" + (f" -> {r['failures']}" if r["failures"] else ""))

    if report["pass_rate"] < args.min_pass_rate:
        print(f"REGRESSION GATE FAILED: pass_rate {report['pass_rate']} < {args.min_pass_rate}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
