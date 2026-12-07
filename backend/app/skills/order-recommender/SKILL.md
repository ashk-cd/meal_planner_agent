---
name: order-recommender
description: Recommends what to order next (or surfaces a quick-cook nudge if fridge items are expiring) based on remaining daily calories, budget, recent order variety, and preferences.
---

# Order Recommender Skill

## Purpose
Eliminate decision fatigue when deciding *"What should I eat/order next?"* by balancing nutrition, budget, variety, and fridge waste prevention.

## Procedure
1. **Gather Live Context**:
   - Call `get_daily_summary` (remaining kcal & protein today), `get_fridge_inventory(expiring_within_days=2)`, and `get_recent_order_history(days=14)`.
   - Respect all user dietary hard-rules (allergies, restrictions) from the profile and semantic preferences from Memory Bank.
2. **Rank 3 Tailored Options**:
   - Avoid repeating dishes/cuisines ordered in the last 3 days unless the user explicitly asks for them.
   - Every option MUST fit within remaining daily calories (or explicitly flag a small tradeoff) and include estimated kcal, protein, cost, and delivery/pickup time.
   - If the user has **expiring fridge items (≤48h)** that can make a ≤15-min meal, include 1 optional **"Quick-Cook Nudge"** card alongside the 2–3 order picks so the user sees the cost & waste savings.
3. **Actionable Output**:
   - Keep descriptions crisp and visual. Offer to log whichever option they pick in 1 tap.
