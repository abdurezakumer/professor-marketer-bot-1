from __future__ import annotations

import asyncio
import logging
import random
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError, TimedOut

from app.config import Settings
from app.crm.repository import CRMRepository
from app.i18n import set_cached_language, translate, translate_markup

logger = logging.getLogger(__name__)


def followup_keyboard(job: dict[str, Any]) -> InlineKeyboardMarkup | None:
    job_id = str(job["id"])
    kind = job.get("follow_up_type")
    if kind == "DELIVERY_CONFIRMATION":
        rows = [[InlineKeyboardButton("Received and opens", callback_data=f"crm:act:{job_id}:delivered")],
                [InlineKeyboardButton("I found a problem", callback_data=f"crm:act:{job_id}:problem")]]
    elif kind in {"SATISFACTION", "FEEDBACK_REMINDER"}:
        labels = ["Very dissatisfied", "Dissatisfied", "Neutral", "Satisfied", "Very satisfied"]
        choices = [InlineKeyboardButton(f"{n} · {labels[n - 1]}", callback_data=f"crm:act:{job_id}:rate{n}") for n in range(1, 6)]
        rows = [choices[0:2], choices[2:4], choices[4:5],
                [InlineKeyboardButton("Report a problem", callback_data=f"crm:act:{job_id}:problem"),
                 InlineKeyboardButton("Skip", callback_data=f"crm:act:{job_id}:skip")]]
        if kind == "FEEDBACK_REMINDER":
            rows.append([InlineKeyboardButton("Dismiss future reminders", callback_data=f"crm:act:{job_id}:dismiss")])
    elif kind == "ACADEMIC_OUTCOME":
        rows = [[InlineKeyboardButton("I received my result", callback_data=f"crm:act:{job_id}:received")],
                [InlineKeyboardButton("Not yet", callback_data=f"crm:act:{job_id}:notyet"),
                 InlineKeyboardButton("Prefer not to share", callback_data=f"crm:act:{job_id}:decline")],
                [InlineKeyboardButton("I need assistance", callback_data=f"crm:act:{job_id}:problem")]]
    elif kind == "RETENTION":
        rows = [[InlineKeyboardButton("Manage message preferences", callback_data="crm:prefs")]]
    else:
        return None
    return InlineKeyboardMarkup(rows)


class CRMFollowupWorker:
    def __init__(self, config: Settings, crm: CRMRepository, bot: Any) -> None:
        self.config = config
        self.crm = crm
        self.bot = bot
        self._stop = asyncio.Event()
        self.worker_id = f"crm-{uuid.uuid4()}"
        self._last_lifecycle_refresh: datetime | None = None

    def stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("CRM follow-up polling failed", extra={"error_type": type(exc).__name__})
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.config.scheduler_poll_interval_seconds)
            except TimeoutError:
                pass

    async def run_once(self, *, refresh_lifecycle: bool = True) -> int:
        now = datetime.now(timezone.utc)
        if refresh_lifecycle and (self._last_lifecycle_refresh is None or now - self._last_lifecycle_refresh >= timedelta(hours=1)):
            await self.crm.refresh_inactive_customers()
            self._last_lifecycle_refresh = now
        jobs = await self.crm.claim_due(self.worker_id, self.config.scheduler_batch_size)
        for job in jobs:
            await self._send(job)
        return len(jobs)

    async def _send(self, job: dict[str, Any]) -> None:
        user_id = int(job["telegram_user_id"])
        job_id = str(job["id"])
        try:
            try:
                language_code = await self.crm.language(user_id)
                set_cached_language(user_id, language_code)
            except Exception:
                language_code = "en"
            message = await self.bot.send_message(
                chat_id=user_id, text=translate(str(job["message_text"]), user_id),
                reply_markup=translate_markup(followup_keyboard(job), user_id),
                read_timeout=20, write_timeout=20, connect_timeout=10,
            )
        except RetryAfter as exc:
            retry_after = getattr(exc, "retry_after", 5)
            delay = float(getattr(retry_after, "total_seconds", lambda: retry_after)())
            attempt = int(job.get("attempt_count", 1))
            backoff = min(6 * 60 * 60, 2 ** min(attempt, 14))
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=max(1, delay, backoff) + random.uniform(0, 1))
            await self.crm.finish(job_id, "SCHEDULED", "Telegram rate limit", retry_at=retry_at)
        except Forbidden:
            await self.crm.mark_blocked(user_id)
            await self.crm.finish(job_id, "SKIPPED", "Telegram blocked or unavailable")
        except BadRequest as exc:
            await self.crm.finish(job_id, "FAILED", type(exc).__name__)
        except (NetworkError, TimedOut) as exc:
            # Telegram may have accepted a timed-out request. Require manual reconciliation.
            await self.crm.finish(job_id, "RECONCILIATION", type(exc).__name__)
        except TelegramError as exc:
            await self.crm.finish(job_id, "RECONCILIATION", type(exc).__name__)
        else:
            await self.crm.finish(job_id, "SENT", message_id=message.message_id)
