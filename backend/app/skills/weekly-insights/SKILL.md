---
name: weekly-insights
description: Computes and explains weekly cooked vs. ordered insights including estimated spend, active cooking effort minutes, cost per hour saved, and calorie adherence.
---

# Weekly Insights Skill

## Purpose
Give the user clear, honest visibility into the tradeoff between **cooking vs. ordering** over the past week across **cost, effort, and calories**.

## Procedure
1. **Deterministic Computation ONLY**:
   - ALWAYS call `compute_weekly_insights` for the requested date range (default: last 7 days).
   - **Never** manually sum calories, costs, or effort minutes in your head — cite the exact numbers returned by the tool.
2. **Synthesize Clear Tradeoffs**:
   - Highlight:
     1. **Cooked vs. Ordered Split** (meal counts & % share)
     2. **Estimated Spend** (total spend vs. weekly budget, avg cost per cooked vs. ordered meal)
     3. **Effort & Time Tradeoff** (total active cooking mins vs. ordering mins, and **cost per hour saved** when available)
     4. **Nutrition Adherence** (avg daily kcal vs. target)
3. **2–3 Actionable Nudges**:
   - End with 2–3 concrete, non-judgmental suggestions for next week (e.g., *"Swapping 2 weekday lunches to a 15-min fridge prep saves ~\$22/week for 30 mins of effort"*).
