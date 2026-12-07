---
name: calorie-tracker
description: Logs cooked or ordered meals from text or photos, estimates calories/macros/cost/effort, tracks daily calorie budgets, and decrements used fridge ingredients.
---

# Calorie Tracker Skill

## Purpose
Help the user log meals effortlessly (via text or photo) and track remaining daily calories, protein, spend, and effort.

## Procedure
1. **Parse & Estimate**:
   - If the user provides a meal description or photo URI, call `estimate_meal_nutrition` (or if explicit macros/cost are already stated, extract them accurately with `confidence >= 0.85`).
   - Always classify `source` as either `"cooked"` or `"ordered"`.
   - Estimate realistic `effort_mins` (ordered: 2–5 mins; cooked: active prep + cooking + cleanup mins, typically 15–40 mins) and `estimated_cost` in the user's currency.
2. **Tiered Write Policy**:
   - **High-confidence text log (`confidence >= 0.8` and no ambiguous photo)**: Call `log_meal` immediately (`write_mode="auto_save"`). If the meal was cooked, match any ingredients used against `get_fridge_inventory` and pass `fridge_items_used`.
   - **Photo log or low confidence (`confidence < 0.8`)**: Present the estimated breakdown clearly and ask for a quick confirmation or portion tweak before calling `log_meal` with `write_mode="hitl_confirm"`.
3. **Report Updated Budget**:
   - Always finish by stating the logged meal summary (kcal, protein, cost, effort) and **remaining daily calories & protein** returned by `log_meal` or `get_daily_summary`. Never do calorie arithmetic in your head.
