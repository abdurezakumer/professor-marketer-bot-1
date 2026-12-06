from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from telegram import Update
from telegram.ext import BasePersistence, PersistenceInput

from app.crm.worker import CRMFollowupWorker
from app.database.client import SupabaseDatabase, result_rows
from app.publishing.worker import PublishingWorker
from app.referrals.worker import ReferralLifecycleWorker

logger = logging.getLogger(__name__)


class SupabaseTelegramPersistence(BasePersistence[dict[str, Any], dict[str, Any], dict[str, Any]]):
    """Persist PTB per-user workflow state while loading only the active user's state."""

    def __init__(self, db: SupabaseDatabase) -> None:
        super().__init__(
            store_data=PersistenceInput(bot_data=False, chat_data=False, user_data=True, callback_data=False),
            update_interval=60,
        )
        self.db = db

    async def get_user_data(self) -> dict[int, dict[str, Any]]:
        # User state is fetched lazily by refresh_user_data for each webhook invocation.
        return {}

    async def refresh_user_data(self, user_id: int, user_data: dict[str, Any]) -> None:
        response = await self.db.execute(
            self.db.client.table("telegram_user_state").select("state")
            .eq("telegram_user_id", user_id).limit(1)
        )
        rows = result_rows(response)
        state = rows[0].get("state") if rows else {}
        user_data.clear()
        if isinstance(state, dict):
            user_data.update(state)

    async def update_user_data(self, user_id: int, data: dict[str, Any]) -> None:
        # PTB context data is JSON-shaped; converting tuples and non-JSON scalar types here
        # keeps it safe for Supabase JSONB and compatible with its normal JSON decoder.
        normalized = json.loads(json.dumps(data, ensure_ascii=False, default=str))
        await self.db.execute(
            self.db.client.table("telegram_user_state").upsert(
                {
                    "telegram_user_id": user_id,
                    "state": normalized,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="telegram_user_id",
            )
        )

    async def drop_user_data(self, user_id: int) -> None:
        await self.db.execute(
            self.db.client.table("telegram_user_state").delete().eq("telegram_user_id", user_id)
        )

    async def get_chat_data(self) -> dict[int, dict[str, Any]]:
        return {}

    async def get_bot_data(self) -> dict[str, Any]:
        return {}

    async def get_callback_data(self) -> None:
        return None

    async def get_conversations(self, name: str) -> dict[Any, Any]:
        return {}

    async def update_conversation(self, name: str, key: Any, new_state: object | None) -> None:
        return None

    async def update_chat_data(self, chat_id: int, data: dict[str, Any]) -> None:
        return None

    async def update_bot_data(self, data: dict[str, Any]) -> None:
        return None

    async def update_callback_data(self, data: Any) -> None:
        return None

    async def drop_chat_data(self, chat_id: int) -> None:
        return None

    async def refresh_chat_data(self, chat_id: int, chat_data: dict[str, Any]) -> None:
        return None

    async def refresh_bot_data(self, bot_data: dict[str, Any]) -> None:
        return None

    async def flush(self) -> None:
        return None

    async def claim_webhook_update(self, update_id: int, payload: dict[str, Any], lease_seconds: int = 360) -> bool:
        result = await self.db.rpc("claim_telegram_webhook_update", {
            "p_update_id": update_id,
            "p_payload": payload,
            "p_lease_seconds": lease_seconds,
        })
        value = getattr(result, "data", None)
        if isinstance(value, bool):
            return value
        if isinstance(value, list) and value and isinstance(value[0], bool):
            return value[0]
        if isinstance(value, dict):
            return bool(value.get("claim_telegram_webhook_update"))
        if isinstance(value, list) and value and isinstance(value[0], dict):
            return bool(value[0].get("claim_telegram_webhook_update"))
        return False

    async def claim_due_webhook_updates(self, limit: int = 5, lease_seconds: int = 360) -> list[dict[str, Any]]:
        result = await self.db.rpc("claim_due_telegram_webhook_updates", {
            "p_limit": max(1, min(limit, 25)),
            "p_lease_seconds": lease_seconds,
        })
        return result_rows(result)

    async def complete_webhook_update(self, update_id: int) -> None:
        await self.db.rpc("complete_telegram_webhook_update", {"p_update_id": update_id})

    async def fail_webhook_update(self, update_id: int, error_code: str) -> None:
        await self.db.rpc("fail_telegram_webhook_update", {
            "p_update_id": update_id,
            "p_error_code": error_code[:100],
        })

    async def pending_membership_checks(self, limit: int = 25) -> list[dict[str, Any]]:
        result = await self.db.rpc("pending_telegram_membership_checks", {
            "p_limit": max(1, min(limit, 100)),
        })
        return result_rows(result)

    async def purge_old_processed_updates(self) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        await self.db.execute(
            self.db.client.table("telegram_webhook_updates").delete()
            .eq("status", "PROCESSED").lt("processed_at", cutoff)
        )


async def configure_runtime_notifications(application: Any) -> None:
    services = application.bot_data["services"]

    async def send_referral_notification(telegram_user_id: int, message: str) -> None:
        await application.bot.send_message(chat_id=telegram_user_id, text=message)

    services["referrals"].notification_sender = send_referral_notification


async def process_webhook_update(
    application: Any,
    payload: dict[str, Any],
    *,
    update_already_claimed: bool = False,
) -> bool:
    update = Update.de_json(payload, application.bot)
    if update is None:
        raise ValueError("Telegram webhook payload is not a valid Update.")
    persistence = application.persistence
    if not isinstance(persistence, SupabaseTelegramPersistence):
        raise RuntimeError("Webhook application is missing Supabase Telegram persistence.")

    update_id = int(update.update_id)
    if not update_already_claimed and not await persistence.claim_webhook_update(update_id, payload):
        return False

    try:
        await application.process_update(update)
        user = update.effective_user
        if user:
            application.mark_data_for_update_persistence(user_ids={user.id})
        await application.update_persistence()
        await persistence.complete_webhook_update(update_id)
        return True
    except Exception as exc:
        logger.exception("Telegram webhook update failed", extra={"update_id": update_id})
        try:
            await persistence.fail_webhook_update(update_id, type(exc).__name__)
        except Exception:
            logger.exception("Could not record failed Telegram webhook update", extra={"update_id": update_id})
        raise


async def run_scheduled_tasks(application: Any) -> dict[str, int]:
    """Drain durable updates and process database-backed jobs in one scheduled request."""
    services = application.bot_data["services"]
    persistence = application.persistence
    if not isinstance(persistence, SupabaseTelegramPersistence):
        raise RuntimeError("Scheduled runtime is missing Supabase Telegram persistence.")

    counts = {"updates": 0, "publishing": 0, "referrals": 0, "crm": 0, "membership_checks": 0}
    if datetime.now(timezone.utc).minute == 0:
        try:
            await persistence.purge_old_processed_updates()
        except Exception:
            logger.warning("Could not purge old Telegram webhook deduplication rows", exc_info=True)
    for row in await persistence.claim_due_webhook_updates(limit=5):
        update_id = int(row["update_id"])
        try:
            if await process_webhook_update(application, row["payload"], update_already_claimed=True):
                counts["updates"] += 1
        except Exception:
            logger.warning("Queued Telegram webhook update will be retried", extra={"update_id": update_id})

    try:
        counts["membership_checks"] = await _run_membership_checks(application, persistence)
    except Exception:
        logger.exception("Scheduled Telegram membership checks failed")

    if not services["config"].demo_mode:
        try:
            await services["referrals"].ensure_service_commission_campaign()
            await services["referrals"].active_campaigns()
            referral_worker = ReferralLifecycleWorker(services["config"], services["referrals"], application.bot)
            counts["referrals"] = len(await referral_worker.run_once())
        except Exception:
            logger.exception("Scheduled referral lifecycle processing failed")

    try:
        publishing_worker = PublishingWorker(services["config"], services["content"], application.bot)
        counts["publishing"] = await publishing_worker.run_once()
    except Exception:
        logger.exception("Scheduled publishing processing failed")

    try:
        await services["crm"].followup_settings()
        crm_worker = CRMFollowupWorker(services["config"], services["crm"], application.bot)
        refresh_lifecycle = datetime.now(timezone.utc).minute == 0
        counts["crm"] = await crm_worker.run_once(refresh_lifecycle=refresh_lifecycle)
    except Exception:
        logger.exception("Scheduled CRM follow-up processing failed")

    return counts


async def _run_membership_checks(application: Any, persistence: SupabaseTelegramPersistence) -> int:
    from app.telegram.handlers import _channel_membership_for_user

    services = application.bot_data["services"]
    channels = await services["channel_access"].required_channels()
    if not channels:
        return 0

    completed = 0
    for row in await persistence.pending_membership_checks():
        user_id = int(row["telegram_user_id"])
        try:
            if await _run_one_membership_check(application, user_id, channels):
                completed += 1
        except Exception:
            logger.warning("Scheduled channel membership check failed", extra={"telegram_user_id": user_id}, exc_info=True)
    return completed


async def _run_one_membership_check(
    application: Any,
    user_id: int,
    channels: list[dict[str, Any]],
) -> bool:
    from telegram.ext import ContextTypes

    from app.telegram.handlers import (
        _channel_membership_for_user,
        _complete_start,
        _show_channel_join,
        _take_start_parameter,
    )

    placeholder_update = _synthetic_private_start(application, user_id, 1, "there")
    context = ContextTypes.DEFAULT_TYPE.from_update(placeholder_update, application)
    await context.refresh_data()
    state = context.user_data
    if not state.get("membership_check_pending"):
        return False

    join_message = state.get("required_join_message")
    if isinstance(join_message, (list, tuple)) and len(join_message) == 2:
        try:
            message_id = int(join_message[1])
        except (TypeError, ValueError):
            message_id = 1
    else:
        message_id = 1
    first_name = "there"
    try:
        chat = await application.bot.get_chat(user_id)
        first_name = str(getattr(chat, "first_name", "") or first_name)[:80]
    except Exception:
        pass
    update = _synthetic_private_start(application, user_id, message_id, first_name)

    missing, verification_error = await _channel_membership_for_user(application.bot, channels, user_id)
    if verification_error:
        if verification_error.get("kind") == "temporarily_unavailable":
            await _persist_membership_check_state(application, user_id, state)
            return False
        await _show_channel_join(update, context, channels, verification_error=verification_error)
        state.pop("membership_check_pending", None)
        state.pop("membership_check_last_checked_at", None)
        await _persist_membership_check_state(application, user_id, state)
        return False
    if missing:
        await _persist_membership_check_state(application, user_id, state)
        return False

    state.pop("membership_check_pending", None)
    state.pop("membership_check_last_checked_at", None)
    state.pop("membership_monitor_id", None)
    start_parameter = await _take_start_parameter(update, context)
    await _complete_start(update, context, start_parameter)
    await _persist_membership_check_state(application, user_id, state)
    return True


async def _persist_membership_check_state(application: Any, user_id: int, state: dict[str, Any]) -> None:
    state["membership_check_last_checked_at"] = datetime.now(timezone.utc).isoformat()
    application.mark_data_for_update_persistence(user_ids={user_id})
    await application.update_persistence()


def _synthetic_private_start(application: Any, user_id: int, message_id: int, first_name: str) -> Update:
    now = int(datetime.now(timezone.utc).timestamp())
    return Update.de_json({
        "update_id": 0,
        "message": {
            "message_id": max(1, message_id),
            "date": now,
            "chat": {"id": user_id, "type": "private", "first_name": first_name},
            "from": {"id": user_id, "is_bot": False, "first_name": first_name},
            "text": "/start",
        },
    }, application.bot)
