from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken


def _fernet(key: str | None) -> Fernet:
    if not key:
        raise ValueError("Set REFERRAL_PAYOUT_ENCRYPTION_KEY before accepting payout details.")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise ValueError("REFERRAL_PAYOUT_ENCRYPTION_KEY must be a valid Fernet key.") from exc


def encrypt_payout_details(value: str, key: str | None) -> str:
    cleaned = " ".join(value.strip().split())
    if not 5 <= len(cleaned) <= 500:
        raise ValueError("Payout details must be between 5 and 500 characters.")
    lowered = cleaned.casefold()
    if any(word in lowered for word in ("password", "pin", "passcode", "secret code")):
        raise ValueError("Never send a password, PIN, or payment authorization code.")
    return _fernet(key).encrypt(cleaned.encode("utf-8")).decode("ascii")


def decrypt_payout_details(ciphertext: str, key: str | None) -> str:
    try:
        return _fernet(key).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Payout details could not be decrypted. Check the configured encryption key.") from exc


def mask_payout_details(value: str) -> str:
    compact = "".join(char for char in value if char.isalnum())
    if len(compact) <= 4:
        return "••••"
    return "••••" + compact[-4:]
