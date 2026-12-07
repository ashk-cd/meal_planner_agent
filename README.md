# Munch & Match — Personal Meal Planner Agent

Production-grade Personal Meal Planner Agent built on **Google ADK (Python)** with **Mono-Agent + 5 Modular Skills**, **Dynamic Model Routing (`gemini-4-neon` + `gemini-2.5-flash`)**, **Firestore**, **Async Vertex AI Memory Bank**, **OpenTelemetry + Cloud DLP PII Redaction**, **Google Cloud Secret Manager**, **Terraform IaC**, and **Google Cloud Build CI/CD**.

## 5-Pillar Architecture
1. **Tool & Interface Design**: Strict Pydantic tool input schemas (`FridgeItemInput`, `WeeklyPlanSlotInput`, `GroceryItemInput`) in `backend/app/models/schemas.py` & `backend/app/tools/meal_tools.py`; FastAPI SSE streaming + deterministic 1-tap REST actions (`backend/app/main.py`) + mobile-first Web UI (`backend/static/index.html`).
2. **Context & Memory**: 3-tier memory — ADK `SessionService` (Tier 1), **Firestore** operational store (Tier 2, `backend/app/storage/repository.py`), and **Vertex AI Memory Bank** (Tier 3) with non-blocking **async background consolidation** via `after_agent_callback` + `schedule_memory_consolidation()` (`backend/app/agent.py`).
3. **Orchestration & Logic**: Deliberate **Mono-Agent + 5 ADK `SkillToolset` Skills** (`calorie-tracker`, `fridge-manager`, `order-recommender`, `weekly-planner`, `weekly-insights`) to preserve prompt-cache hit rate and cross-cutting meal reasoning + **Dynamic Model Routing** (`route_model_for_request` routing lightweight lookups to `gemini-2.5-flash`, daily/vision to `gemini-4-neon` `LOW`, and 7-day planning to `gemini-4-neon` `MEDIUM`) + **HITL `needs_confirmation` gates** & loop guards.
4. **Observability & Tracing**: OpenTelemetry → **Cloud Trace**, trace-correlated JSON logs, **explicit pre-execution Intent vs. post-execution Outcome logging** (`log_tool_intent` / `log_tool_outcome` in `backend/app/telemetry.py`), and **active PII redaction** via **Google Cloud DLP** + regex fallback (`backend/app/pii.py`).
5. **Infrastructure & CI/CD**:
   - **Terraform IaC** (`infra/terraform/main.tf`, `variables.tf`, `outputs.tf`, `envs/{dev,prod}.tfvars`) provisioning GCP APIs, Firestore Native, GCS (30d TTL), Artifact Registry, **Google Cloud Secret Manager** secrets (`google_secret_manager_secret` + Cloud Run `secret_key_ref` + `backend/app/secrets.py`), least-privilege IAM, Cloud Run v2, and Cloud Monitoring alerts.
   - **Golden Evaluation Harness** (`evals/goldens/meal_planner.evalset.json` + `evals/run_evals.py`) gated in **Google Cloud Build** (`cloudbuild.yaml`).

## Quickstart (Local Dev)
```bash
cp .env.example .env
PYTHONPATH=backend .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8080 --reload
```

## Run Lint, Unit Tests, E2E Simulation & Golden Eval Gate
```bash
.venv/bin/ruff check backend/ evals/
PYTHONPATH=backend .venv/bin/pytest -v
PYTHONPATH=backend .venv/bin/python evals/run_evals.py --min-pass-rate 1.0
```

## Provision Infrastructure (Terraform)
```bash
cd infra/terraform
terraform init
terraform plan -var-file=envs/dev.tfvars
```
