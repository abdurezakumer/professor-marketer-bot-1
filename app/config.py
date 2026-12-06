from __future__ import annotations

from functools import lru_cache
from decimal import Decimal, InvalidOperation
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    telegram_bot_token: SecretStr = SecretStr("")
    telegram_admin_ids: str = ""
    telegram_channel_id: str = ""
    telegram_discussion_group: str = ""
    telegram_required_channels: str = ""
    telegram_project_storage_channel_id: str = ""

    supabase_url: str = ""
    supabase_service_role_key: SecretStr = SecretStr("")

    gemini_api_key: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")
    deepseek_api_key: SecretStr = SecretStr("")
    referral_payout_encryption_key: SecretStr = SecretStr("")
    system_coin_topup_etb_per_coin: str = ""
    system_coin_topup_receiver_account: str = ""
    system_coin_topup_receiver_name: str = "Abedurazak Umer Imam"
    system_coin_topup_payment_instructions: str = ""
    system_coin_topup_max_receipt_age_hours: int = Field(default=72, ge=1, le=720)

    telegram_webapp_url: str = ""
    telegram_webhook_url: str = ""
    telegram_webhook_secret: SecretStr = SecretStr("")
    cron_secret: SecretStr = SecretStr("")
    demo_mode: bool = False
    web_host: str = "127.0.0.1"
    web_port: int = Field(default=8765, ge=1024, le=65535)
    enable_local_admin_server: bool = True

    default_ai_provider: Literal["gemini", "openai", "deepseek"] = "gemini"
    default_ai_model_id: str = "gemini-3.8-flash"
    default_timezone: str = "Africa/Addis_Ababa"
    log_level: str = "INFO"
    scheduler_poll_interval_seconds: int = Field(default=5, ge=1, le=300)
    scheduler_batch_size: int = Field(default=10, ge=1, le=100)
    max_publish_attempts: int = Field(default=5, ge=1, le=20)
    publish_lease_seconds: int = Field(default=120, ge=30, le=3600)
    ai_request_timeout_seconds: int = Field(default=60, ge=5, le=300)
    ai_max_output_tokens: int = Field(default=1200, ge=100, le=16000)
    max_alternatives_per_request: int = Field(default=3, ge=1, le=5)
    default_referral_currency: str = Field(default="ETB", min_length=3, max_length=3)
    default_referral_attribution_policy: Literal["first_valid"] = "first_valid"
    referral_reward_review_required: bool = True
    referral_risk_review_enabled: bool = True
    max_referral_reward_percentage: float = Field(default=50, gt=0, le=100)
    referral_service_commission_percentage: Decimal = Field(default=Decimal("10"), gt=0, le=100)
    referral_service_commission_minimum_withdrawal: Decimal = Field(default=Decimal("100"), gt=0)

    @field_validator("default_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone: {value}") from exc
        return value

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        value = value.upper()
        if value not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL")
        return value

    @field_validator("default_referral_currency")
    @classmethod
    def validate_referral_currency(cls, value: str) -> str:
        value = value.upper()
        if not value.isalpha():
            raise ValueError("DEFAULT_REFERRAL_CURRENCY must be a three-letter currency code.")
        return value

    @field_validator("system_coin_topup_etb_per_coin")
    @classmethod
    def validate_coin_topup_rate(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return ""
        try:
            rate = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError("SYSTEM_COIN_TOPUP_ETB_PER_COIN must be a positive decimal.") from exc
        if not rate.is_finite() or rate <= 0 or rate.as_tuple().exponent < -4:
            raise ValueError("SYSTEM_COIN_TOPUP_ETB_PER_COIN must be positive with no more than four decimal places.")
        return value

    @field_validator("telegram_webapp_url")
    @classmethod
    def validate_telegram_webapp_url(cls, value: str) -> str:
        value = value.strip()
        if value:
            parsed = urlsplit(value)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("TELEGRAM_WEBAPP_URL must be an HTTPS URL without embedded credentials.")
        return value

    @field_validator("telegram_webhook_url")
    @classmethod
    def validate_telegram_webhook_url(cls, value: str) -> str:
        value = value.strip()
        if value:
            parsed = urlsplit(value)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("TELEGRAM_WEBHOOK_URL must be an HTTPS URL without embedded credentials.")
        return value

    @field_validator("telegram_webhook_secret")
    @classmethod
    def validate_telegram_webhook_secret(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if raw and (len(raw) > 256 or any(char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for char in raw)):
            raise ValueError("TELEGRAM_WEBHOOK_SECRET must use 1-256 letters, numbers, underscores, or hyphens.")
        return value

    @property
    def admin_ids(self) -> frozenset[int]:
        ids: set[int] = set()
        for part in self.telegram_admin_ids.replace(";", ",").split(","):
            part = part.strip()
            if part:
                try:
                    ids.add(int(part))
                except ValueError as exc:
                    raise ValueError("TELEGRAM_ADMIN_IDS must contain comma-separated Telegram user IDs") from exc
        return frozenset(ids)

    @property
    def required_channel_specs(self) -> list[dict[str, str]]:
        """Configured membership channels, as chat ID, join URL, and display title."""
        configured = self.telegram_required_channels.strip()
        if not configured and self.telegram_channel_id.strip():
            configured = self.telegram_channel_id.strip()

        channels: list[dict[str, str]] = []
        for entry in configured.split(";"):
            entry = entry.strip()
            if not entry:
                continue
            chat_id, separator, rest = entry.partition("|")
            invite_url, title_separator, title = rest.partition("|") if separator else ("", "", "")
            chat_id = chat_id.strip()
            invite_url = invite_url.strip()
            title = title.strip() if title_separator else ""
            if not invite_url and chat_id.startswith("@"):
                invite_url = f"https://t.me/{chat_id[1:]}"
            if not title:
                title = chat_id.lstrip("@")
            channels.append({"telegram_chat_id": chat_id, "invite_url": invite_url, "title": title})
        return channels

    @property
    def project_storage_channel_id(self) -> str:
        return self.telegram_project_storage_channel_id.strip()

    def provider_key(self, provider: str) -> str | None:
        values = {
            "gemini": self.gemini_api_key,
            "openai": self.openai_api_key,
            "deepseek": self.deepseek_api_key,
        }
        key = values.get(provider)
        return key.get_secret_value() if key and key.get_secret_value() else None

    def provider_configured(self, provider: str) -> bool:
        return self.provider_key(provider) is not None

    @property
    def system_coin_topup_rate(self) -> Decimal | None:
        # Coins and ETB are 1:1 unless an operator explicitly configures another rate.
        raw = self.system_coin_topup_etb_per_coin.strip() or "1"
        try:
            rate = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError("SYSTEM_COIN_TOPUP_ETB_PER_COIN must be a positive decimal.") from exc
        if not rate.is_finite() or rate <= 0 or rate.as_tuple().exponent < -4:
            raise ValueError("SYSTEM_COIN_TOPUP_ETB_PER_COIN must be positive with no more than four decimal places.")
        return rate

    def validate_startup(self) -> None:
        missing = []
        if not self.telegram_bot_token.get_secret_value():
            missing.append("TELEGRAM_BOT_TOKEN")
        if not self.admin_ids:
            missing.append("TELEGRAM_ADMIN_IDS")
        if not self.supabase_url:
            missing.append("SUPABASE_URL")
        if not self.supabase_service_role_key.get_secret_value():
            missing.append("SUPABASE_SERVICE_ROLE_KEY")
        if missing:
            raise ValueError("Missing required configuration: " + ", ".join(missing))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

