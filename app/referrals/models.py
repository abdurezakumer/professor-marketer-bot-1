from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ReferralCampaignDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=3, max_length=120)
    description: str = Field(min_length=10, max_length=2000)
    objective: str = Field(min_length=3, max_length=500)
    reward_type: Literal["FIXED", "PERCENTAGE"]
    reward_amount: Decimal | None = None
    reward_percentage: Decimal | None = None
    currency: str = Field(min_length=3, max_length=3)
    currency_minor_units: int = Field(ge=0, le=4)
    minimum_qualifying_amount: Decimal = Field(ge=0)
    maximum_reward_per_order: Decimal | None = Field(default=None, gt=0)
    maximum_reward_per_customer: Decimal | None = Field(default=None, gt=0)
    maximum_reward_per_referrer: Decimal | None = Field(default=None, gt=0)
    minimum_withdrawal_amount: Decimal = Field(gt=0)
    budget_limit: Decimal | None = Field(default=None, gt=0)
    budget_reserves_pending: bool = True
    eligible_services: list[str] = Field(default_factory=list, max_length=30)
    target_audience: str = Field(default="University and college students", max_length=500)
    landing_message: str | None = Field(default=None, max_length=1000)
    campaign_start_at: datetime
    campaign_end_at: datetime
    attribution_window_days: int = Field(default=30, ge=1, le=365)
    new_customer_only: bool = True
    reward_requires_manual_approval: bool = True
    maximum_referrals_per_participant: int | None = Field(default=None, ge=1, le=10000)
    maximum_referral_posts_per_week: int = Field(default=2, ge=0, le=20)
    minimum_promotion_spacing_hours: int = Field(default=72, ge=0, le=8760)
    terms: str = Field(min_length=20, max_length=4000)

    @field_validator("currency")
    @classmethod
    def uppercase_currency(cls, value: str) -> str:
        value = value.upper()
        if not value.isalpha():
            raise ValueError("Currency must be an explicit three-letter code such as ETB or USD.")
        return value

    @field_validator("eligible_services")
    @classmethod
    def clean_services(cls, values: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(item.strip()[:100] for item in values if item.strip()))
        return cleaned

    @model_validator(mode="after")
    def validate_reward_and_dates(self) -> "ReferralCampaignDraft":
        if self.campaign_start_at.tzinfo is None or self.campaign_end_at.tzinfo is None:
            raise ValueError("Campaign start and end must include a timezone.")
        if self.campaign_end_at <= self.campaign_start_at:
            raise ValueError("Campaign end must be later than campaign start.")
        if self.minimum_withdrawal_amount <= 0:
            raise ValueError("Minimum withdrawal amount must be positive.")
        if self.currency == "ETB" and self.currency_minor_units != 2:
            raise ValueError("ETB amounts must use two minor currency units.")
        if self.reward_type == "FIXED":
            if self.reward_amount is None or self.reward_amount <= 0:
                raise ValueError("A fixed campaign needs a positive reward amount.")
            if self.reward_percentage is not None:
                raise ValueError("A fixed campaign cannot also set a reward percentage.")
        else:
            if self.reward_percentage is None or not Decimal("0") < self.reward_percentage <= Decimal("100"):
                raise ValueError("Percentage rewards must be greater than 0 and no more than 100%.")
            if self.reward_amount is not None:
                raise ValueError("A percentage campaign cannot also set a fixed reward amount.")
        for name in ("maximum_reward_per_order", "maximum_reward_per_customer", "maximum_reward_per_referrer", "budget_limit"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be positive when supplied.")
        if self.reward_amount is not None and self.maximum_reward_per_order is not None and self.reward_amount > self.maximum_reward_per_order:
            raise ValueError("Fixed reward cannot exceed its per-order maximum.")
        for name in ("reward_amount", "minimum_qualifying_amount", "maximum_reward_per_order", "maximum_reward_per_customer", "maximum_reward_per_referrer", "minimum_withdrawal_amount", "budget_limit"):
            value = getattr(self, name)
            if value is not None and max(0, -value.as_tuple().exponent) > self.currency_minor_units:
                raise ValueError(f"{name} has more decimal places than the selected currency supports.")
        if self.reward_percentage is not None and max(0, -self.reward_percentage.as_tuple().exponent) > 4:
            raise ValueError("Reward percentage supports at most four decimal places.")
        if self.reward_type == "FIXED" and self.budget_limit is not None and self.reward_amount > self.budget_limit:
            raise ValueError("Campaign budget must cover at least one fixed reward.")
        if self.budget_limit is not None and self.minimum_withdrawal_amount > self.budget_limit:
            raise ValueError("Minimum withdrawal cannot exceed the campaign reward budget.")
        return self


class VerifiedPaymentEvent(BaseModel):
    """Trusted order-system input. Never build this event from Telegram user data."""

    model_config = ConfigDict(extra="forbid")

    payment_id: str = Field(min_length=1, max_length=160)
    order_id: str = Field(min_length=1, max_length=160)
    customer_id: str = Field(min_length=1, max_length=160)
    customer_telegram_user_id: int = Field(gt=0)
    amount_received: Decimal = Field(gt=0)
    currency: str = Field(min_length=3, max_length=3)
    payment_status: Literal["VERIFIED"]
    refund_status: Literal["NOT_REFUNDED"] = "NOT_REFUNDED"
    verified_at: datetime
    service_key: str = Field(min_length=1, max_length=100)
    is_first_time_customer: bool

    @field_validator("currency")
    @classmethod
    def payment_currency_uppercase(cls, value: str) -> str:
        value = value.upper()
        if not value.isalpha():
            raise ValueError("Payment currency must be a three-letter code.")
        return value

    @field_validator("verified_at")
    @classmethod
    def require_aware_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("Payment verification time must include a timezone.")
        return value


class CampaignContentContext(BaseModel):
    campaign_id: UUID
    name: str
    reward_type: Literal["FIXED", "PERCENTAGE"]
    reward_amount: Decimal | None
    reward_percentage: Decimal | None
    currency: str
    campaign_start_at: datetime
    campaign_end_at: datetime
    minimum_qualifying_amount: Decimal
    minimum_withdrawal_amount: Decimal
    eligible_services: list[str]
    terms: str

