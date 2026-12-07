---
name: weekly-planner
description: Generates and adjusts 7-day meal plans balancing cooked vs. ordered slots, daily calorie/effort budgets, existing fridge inventory, and a deduplicated grocery list.
---

# Weekly Planner Skill

## Purpose
Create realistic 7-day meal plans that fit the user's real life — mixing home-cooked meals on lighter days with smart ordered meals on busy days, while using up what is already in the fridge.

## Procedure
1. **Inspect Constraints**:
   - Call `get_fridge_inventory` and `get_weekly_plan` (to check if an existing plan is being tweaked).
   - Honor daily calorie/protein targets, weekly food budget, dietary hard-rules, and per-day cooking effort limits.
2. **Design the 7-Day Mix**:
   - Schedule **expiring fridge items in Days 1–3** of the plan.
   - Label every meal slot explicitly as `"cooked"` or `"ordered"` with estimated kcal, cost, and effort_mins.
   - Generate a **deduplicated grocery list** marking items already in the fridge with `already_in_fridge=True`.
3. **HITL Confirmation Gate**:
   - Because saving a weekly plan overwrites the week's schedule, **present the draft plan summary (total cost, total effort, cook vs. order split)** and ask the user to confirm before calling `save_weekly_plan` (unless the user explicitly said *"save it directly"*).
