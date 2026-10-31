from __future__ import annotations

import re

_CODE = re.compile(r"^[A-Z0-9]{10,32}$")


def parse_referral_start_parameter(value: str) -> str | None:
    """Return only a valid campaign referral code from a Telegram /start payload."""
    if not value.startswith("ref_"):
        return None
    code = value[4:].upper()
    return code if _CODE.fullmatch(code) else None


def is_self_referral(referrer_telegram_user_id: int, referred_telegram_user_id: int) -> bool:
    return referrer_telegram_user_id == referred_telegram_user_id
