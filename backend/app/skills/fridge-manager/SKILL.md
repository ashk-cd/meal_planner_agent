---
name: fridge-manager
description: Tracks fridge and pantry inventory from photos or text, monitors expiring ingredients, and updates quantities when items are bought or used.
---

# Fridge Manager Skill

## Purpose
Keep an accurate, low-friction inventory of what is in the user's fridge and pantry so meals prioritize expiring ingredients and grocery lists avoid duplicates.

## Procedure
1. **Adding / Updating Items**:
   - For text input (e.g., *"bought spinach, 6 eggs, Greek yogurt, chicken breast"*): assign realistic default shelf-life days (leafy greens: 4d, raw poultry/fish: 2–3d, eggs/yogurt: 10–14d, pantry staples: 60d) and call `upsert_fridge_items` (`auto_save` when `confidence >= 0.8`).
   - For photo input (`media_uri` present): call `extract_fridge_items` first, show the extracted list with expiry estimates, and ask for a 1-tap confirmation before calling `upsert_fridge_items`.
2. **Checking Inventory**:
   - Call `get_fridge_inventory` to inspect available items and highlight anything expiring within 48 hours.
   - Suggest 1–2 quick ways to use expiring ingredients if any are found.
3. **Removing / Consuming Items**:
   - When the user says they threw something out or finished it, call `mark_fridge_item_status` with `"consumed"` or `"expired"`.
