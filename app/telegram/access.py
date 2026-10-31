from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

from app.config import Settings
from app.database.client import SupabaseDatabase, result_rows

logger = logging.getLogger(__name__)


class TelegramAccess:
    """Loads required channels and keeps referral start payloads through join checks."""

    def __init__(self, settings: Settings, db: SupabaseDatabase) -> None:
        self.settings = settings
        self.db = db
        self._channels: list[dict[str, Any]] = []
        self._channels_expire_at = 0.0

    async def required_channels(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        if not refresh and time.monotonic() < self._channels_expire_at:
            return list(self._channels)

        try:
            response = await self.db.execute(
                self.db.client.table("required_telegram_channels")
                .select("id,telegram_chat_id,title,invite_url,is_active")
                .order("created_at")
            )
            rows = result_rows(response)
            if not rows:
                rows = await self._seed_configured_channels()
            channels = [row for row in rows if row.get("is_active", True)]
        except Exception as exc:
            logger.warning("Required channel settings unavailable; using environment configuration", extra={"error_type": type(exc).__name__})
            channels = [dict(channel, is_active=True, managed=False) for channel in self.settings.required_channel_specs]

        self._channels = channels
        self._channels_expire_at = time.monotonic() + 30
        return list(channels)

    async def channel_records(self) -> tuple[list[dict[str, Any]], bool]:
        try:
            response = await self.db.execute(
                self.db.client.table("required_telegram_channels")
                .select("id,telegram_chat_id,title,invite_url,is_active")
                .order("created_at")
            )
            rows = result_rows(response)
            if not rows:
                rows = await self._seed_configured_channels()
            return rows, True
        except Exception as exc:
            logger.warning("Required channel admin list unavailable", extra={"error_type": type(exc).__name__})
            return [dict(channel, is_active=True) for channel in self.settings.required_channel_specs], False

    async def _seed_configured_channels(self) -> list[dict[str, Any]]:
        configured = self.settings.required_channel_specs
        if not configured:
            return []
        rows = []
        for channel in configured:
            response = await self.db.execute(
                self.db.client.table("required_telegram_channels").upsert(
                    {**channel, "is_active": True}, on_conflict="telegram_chat_id"
                )
            )
            rows.extend(result_rows(response))
        if rows:
            return rows
        response = await self.db.execute(
            self.db.client.table("required_telegram_channels")
            .select("id,telegram_chat_id,title,invite_url,is_active")
            .order("created_at")
        )
        return result_rows(response)

    async def add_channel(self, chat_id: str, title: str, invite_url: str, admin_id: int) -> None:
        await self.db.execute(
            self.db.client.table("required_telegram_channels").upsert(
                {
                    "telegram_chat_id": chat_id,
                    "title": title,
                    "invite_url": invite_url,
                    "is_active": True,
                    "created_by": admin_id,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="telegram_chat_id",
            )
        )
        self._channels_expire_at = 0

    async def remove_channel(self, channel_id: str) -> None:
        await self.db.execute(
            self.db.client.table("required_telegram_channels")
            .update({"is_active": False})
            .eq("id", channel_id)
        )
        self._channels_expire_at = 0

    async def save_pending_start(self, telegram_user_id: int, start_parameter: str) -> bool:
        if not start_parameter:
            return False
        await self.db.rpc("save_pending_telegram_start", {
            "p_telegram_user_id": telegram_user_id,
            "p_start_parameter": start_parameter[:128],
        })
        return True

    async def consume_pending_start(self, telegram_user_id: int) -> str:
        response = await self.db.rpc("consume_pending_telegram_start", {
            "p_telegram_user_id": telegram_user_id,
        })
        rows = result_rows(response)
        return str(rows[0].get("start_parameter") or "") if rows else ""
