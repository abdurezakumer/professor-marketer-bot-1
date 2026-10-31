from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from app.referrals.models import VerifiedPaymentEvent


def payment_ineligibility_reason(
    event: VerifiedPaymentEvent, campaign: dict[str, Any], attributed_at: datetime,
) -> str | None:
    """Pure preflight logic mirrored by the transactional SQL reward function."""
    start = datetime.fromisoformat(str(campaign["campaign_start_at"]).replace("Z", "+00:00"))
    end = datetime.fromisoformat(str(campaign["campaign_end_at"]).replace("Z", "+00:00"))
    if event.payment_status != "VERIFIED" or event.refund_status != "NOT_REFUNDED":
        return "payment_not_verified"
    if not start <= event.verified_at < end:
        return "outside_campaign_period"
    window = int(campaign.get("attribution_window_days", 30))
    if event.verified_at > attributed_at + timedelta(days=window):
        return "attribution_expired"
    if event.currency != str(campaign["currency"]).strip().upper():
        return "currency_mismatch"
    if event.amount_received < Decimal(str(campaign.get("minimum_qualifying_amount") or 0)):
        return "below_minimum"
    services = campaign.get("eligible_services") or []
    if services and event.service_key not in services:
        return "service_not_eligible"
    if campaign.get("new_customer_only", True) and not event.is_first_time_customer:
        return "existing_customer"
    return None
