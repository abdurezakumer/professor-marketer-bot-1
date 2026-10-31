from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any


_MONEY = re.compile(r"(?<![A-Za-z0-9])(?:(?P<prefix>[A-Z]{3})\s*(?P<a>[\d,]+(?:\.\d+)?)|(?P<b>[\d,]+(?:\.\d+)?)\s*(?P<suffix>[A-Z]{3}))(?![A-Za-z])")
_PERCENT = re.compile(r"(?<!\d)(\d+(?:\.\d+)?)\s*%")
_ISO_DATE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")


def validate_campaign_copy(content: dict[str, Any], campaign: dict[str, Any]) -> list[str]:
    """Reject machine-checkable financial/date claims that disagree with saved terms."""
    text = " ".join(str(content.get(key) or "") for key in ("title", "hook", "body", "call_to_action"))
    errors: list[str] = []
    allowed_money: set[Decimal] = set()
    for key in (
        "reward_amount", "maximum_reward_per_order", "maximum_reward_per_customer",
        "maximum_reward_per_referrer", "minimum_qualifying_amount", "minimum_withdrawal_amount",
    ):
        value = campaign.get(key)
        if value not in (None, ""):
            try:
                allowed_money.add(Decimal(str(value)))
            except InvalidOperation:
                pass
    currency = str(campaign.get("currency") or "").upper()
    for match in _MONEY.finditer(text):
        code = match.group("prefix") or match.group("suffix")
        raw = match.group("a") or match.group("b")
        try:
            amount = Decimal(raw.replace(",", ""))
        except InvalidOperation:
            errors.append("The campaign draft contains an unreadable currency amount.")
            continue
        if code != currency or amount not in allowed_money:
            errors.append("The campaign draft contains a currency amount that is not in the saved campaign terms.")
            break
    rate = campaign.get("reward_percentage")
    allowed_rates = {Decimal(str(rate))} if rate not in (None, "") else set()
    for raw in _PERCENT.findall(text):
        try:
            value = Decimal(raw)
        except InvalidOperation:
            errors.append("The campaign draft contains an invalid percentage.")
            continue
        if value not in allowed_rates:
            errors.append("The campaign draft contains a percentage that is not the saved reward rate.")
            break
    try:
        allowed_dates = {
            str(campaign.get("campaign_start_at", ""))[:10],
            str(campaign.get("campaign_end_at", ""))[:10],
        }
        for claimed_date in _ISO_DATE.findall(text):
            if claimed_date not in allowed_dates:
                errors.append("The campaign draft contains a date outside the saved campaign period.")
                break
    except Exception:
        errors.append("The campaign dates could not be validated.")
    return list(dict.fromkeys(errors))
