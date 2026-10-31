from __future__ import annotations


def classify_referral_risk(*, self_referral: bool, referrals_in_last_24_hours: int, enabled: bool = True) -> tuple[str, str] | None:
    if self_referral:
        return ("SELF_REFERRAL", "HIGH")
    if enabled and referrals_in_last_24_hours > 10:
        return ("HIGH_REFERRAL_VELOCITY", "MEDIUM")
    return None
