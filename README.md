# Meal Planner Agent

Personal Meal Planner Agent built on **Google ADK (Python)** + **Gemini 4 Neon (`gemini-4-neon`)** + **FastAPI** + **Firestore** + **Vertex AI Memory Bank** + **OpenTelemetry**, deployed via **Google Cloud Build** to **Cloud Run**.

## Capabilities (5 Modular ADK Skills)
- **`calorie-tracker`**: Photo or text meal logging, auto-save with 1-tap Undo, live daily calorie/protein budget.
- **`fridge-manager`**: Fridge & pantry inventory tracking, expiry alerts, auto-decrement when cooking.
- **`order-recommender`**: Personalized "What to order next" suggestions factoring remaining calories, budget, variety, and expiring fridge nudges.
- **`weekly-planner`**: 7-day cook vs. order schedule + deduplicated grocery list.
- **`weekly-insights`**: Deterministic Cooked vs. Ordered spend, active cooking effort minutes, and cost-per-hour-saved tradeoffs.

## Quickstart (Local Dev)
```bash
cp .env.example .env
PYTHONPATH=backend .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8080 --reload
```

## Run Lint & Tests
```bash
.venv/bin/ruff check backend/
PYTHONPATH=backend .venv/bin/pytest -v
```
