"""Pydantic schemas for Tier 2 operational state, tool envelopes, and UI cards."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

MealSource = Literal["cooked", "ordered"]
MealSlot = Literal["breakfast", "lunch", "dinner", "snack"]
FridgeStatus = Literal["available", "low", "consumed", "expired"]
FridgeCategory = Literal["produce", "protein", "dairy", "pantry", "beverages", "other"]


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:10]}"


class ToolResult(BaseModel):
    """Uniform envelope returned by every ADK tool for graceful fallback."""

    status: Literal["ok", "needs_confirmation", "error"] = "ok"
    data: dict[str, Any] = Field(default_factory=dict)
    card_type: str | None = None
    error_hint: str | None = None


class UserProfile(BaseModel):
    user_id: str
    display_name: str = ""
    email: str = ""
    daily_kcal_target: int = 1900
    protein_target_g: int = 120
    carbs_target_g: int = 180
    fat_target_g: int = 65
    weekly_food_budget: float = 140.0
    currency: str = "SGD"
    default_effort_budget_mins_per_day: int = 25
    dietary_rules: list[str] = Field(default_factory=list)
    favorite_vendors: list[str] = Field(default_factory=list)
    home_location: str = "Singapore"


class FridgeItem(BaseModel):
    id: str = Field(default_factory=lambda: _new_id("frg"))
    name: str
    normalized_name: str = ""
    quantity: float = 1.0
    unit: str = "pcs"
    category: FridgeCategory = "other"
    added_at: datetime = Field(default_factory=_now_utc)
    expires_at: date | None = None
    status: FridgeStatus = "available"

    def model_post_init(self, context: Any, /) -> None:
        if not self.normalized_name:
            self.normalized_name = self.name.strip().lower()


class MealLog(BaseModel):
    id: str = Field(default_factory=lambda: _new_id("meal"))
    logged_at: datetime = Field(default_factory=_now_utc)
    date_key: str = Field(default_factory=lambda: date.today().isoformat())
    meal_slot: MealSlot = "lunch"
    source: MealSource = "ordered"
    name: str
    vendor: str | None = None
    calories: int = Field(ge=0)
    protein_g: float = Field(default=0.0, ge=0.0)
    carbs_g: float = Field(default=0.0, ge=0.0)
    fat_g: float = Field(default=0.0, ge=0.0)
    estimated_cost: float = Field(default=0.0, ge=0.0)
    effort_mins: int = Field(default=5, ge=0)
    fridge_items_used: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    write_mode: Literal["auto_save", "hitl_confirm"] = "auto_save"
    rating: int | None = Field(default=None, ge=1, le=5)
    media_uri: str | None = None


class DailyBudgetSummary(BaseModel):
    date_key: str
    target_kcal: int
    consumed_kcal: int
    remaining_kcal: int
    protein_g: float
    protein_target_g: int
    carbs_g: float
    fat_g: float
    total_cost: float
    total_effort_mins: int
    meals: list[MealLog] = Field(default_factory=list)


class WeeklySourceStats(BaseModel):
    meal_count: int = 0
    total_cost: float = 0.0
    avg_cost_per_meal: float = 0.0
    total_effort_mins: int = 0
    avg_effort_mins: float = 0.0
    avg_kcal_per_meal: float = 0.0


class WeeklyInsights(BaseModel):
    start_date: str
    end_date: str
    currency: str = "SGD"
    total_meals: int = 0
    cooked: WeeklySourceStats = Field(default_factory=WeeklySourceStats)
    ordered: WeeklySourceStats = Field(default_factory=WeeklySourceStats)
    total_spend: float = 0.0
    weekly_budget: float = 140.0
    budget_remaining: float = 140.0
    avg_daily_kcal: float = 0.0
    target_daily_kcal: int = 1900
    cost_delta_ordered_vs_cooked: float = 0.0
    effort_saved_by_ordering_mins: int = 0
    cost_per_hour_saved: float | None = None


class OrderRecommendation(BaseModel):
    dish_name: str
    vendor_or_cuisine: str
    estimated_kcal: int
    protein_g: float
    estimated_cost: float
    delivery_or_pickup_mins: int
    fit_reason: str
    mode: Literal["order", "quick_cook_nudge"] = "order"


class WeeklyPlanSlot(BaseModel):
    day: str  # e.g., "Monday"
    meal_slot: MealSlot
    source: MealSource
    title: str
    estimated_kcal: int
    estimated_cost: float
    effort_mins: int
    uses_fridge_items: list[str] = Field(default_factory=list)


class GroceryItem(BaseModel):
    name: str
    quantity: str = "1"
    checked: bool = False
    already_in_fridge: bool = False


class WeeklyPlan(BaseModel):
    id: str = Field(default_factory=lambda: _new_id("plan"))
    week_start: str
    slots: list[WeeklyPlanSlot] = Field(default_factory=list)
    grocery_list: list[GroceryItem] = Field(default_factory=list)
    total_estimated_cost: float = 0.0
    total_effort_mins: int = 0
    cooked_count: int = 0
    ordered_count: int = 0
    created_at: datetime = Field(default_factory=_now_utc)
