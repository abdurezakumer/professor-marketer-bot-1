from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any


def round_currency(amount: Decimal, minor_units: int) -> Decimal:
    if not 0 <= minor_units <= 4:
        raise ValueError("Currency minor units must be from 0 to 4.")
    quantum = Decimal(1).scaleb(-minor_units)
    return amount.quantize(quantum, rounding=ROUND_HALF_UP)


def calculate_reward(
    campaign: dict[str, Any], qualifying_amount: Decimal, *, customer_rewards: Decimal = Decimal("0"),
    referrer_rewards: Decimal = Decimal("0"), budget_remaining: Decimal | None = None,
) -> Decimal:
    """Pure preview/test calculation. PostgreSQL remains the financial source of truth."""
    minimum = Decimal(str(campaign.get("minimum_qualifying_amount") or 0))
    if qualifying_amount < minimum:
        raise ValueError("Qualifying amount is below the campaign minimum.")
    if campaign["reward_type"] == "FIXED":
        reward = Decimal(str(campaign["reward_amount"]))
    elif campaign["reward_type"] == "PERCENTAGE":
        rate = Decimal(str(campaign["reward_percentage"]))
        if not Decimal(0) < rate <= Decimal(100):
            raise ValueError("Reward percentage must be greater than 0 and at most 100.")
        reward = qualifying_amount * rate / Decimal(100)
    else:
        raise ValueError("Only fixed and percentage rewards are implemented.")
    cap = campaign.get("maximum_reward_per_order")
    if cap is not None:
        reward = min(reward, Decimal(str(cap)))
    customer_cap = campaign.get("maximum_reward_per_customer")
    if customer_cap is not None:
        reward = min(reward, max(Decimal(0), Decimal(str(customer_cap)) - customer_rewards))
    referrer_cap = campaign.get("maximum_reward_per_referrer")
    if referrer_cap is not None:
        reward = min(reward, max(Decimal(0), Decimal(str(referrer_cap)) - referrer_rewards))
    reward = round_currency(reward, int(campaign.get("currency_minor_units", 2)))
    if budget_remaining is not None and reward > budget_remaining:
        raise ValueError("Campaign budget does not cover this full reward.")
    if reward <= 0:
        raise ValueError("Campaign reward cap has been reached.")
    return reward
