from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError
from telegram.error import RetryAfter, TimedOut

from app.config import Settings
from app.crm.worker import CRMFollowupWorker, followup_keyboard
from app.crm.recommendations import MarketingIdea


def test_crm_migration_has_private_owner_checked_idempotent_workflows() -> None:
    sql = (Path(__file__).parents[1] / "migrations" / "003_phase3_crm.sql").read_text(encoding="utf-8").lower()
    assert "telegram_user_id bigint not null unique" in sql
    assert "idempotency_key text not null unique" in sql
    assert "j.customer_id<>c.id" in sql
    assert "crm_validate_followup_action" in sql
    assert "j.follow_up_type=any(p_types)" in sql
    assert "for update of j skip locked" in sql
    assert "worker lease expired" in sql and "reconciliation" in sql
    assert "on conflict(idempotency_key) do nothing" in sql
    assert "enable row level security" in sql
    assert "grant execute on function public.crm_feedback_action" in sql
    assert "qualification_status='qualified'" in sql
    assert "drop table" not in sql
    assert "truncate" not in sql


def test_followup_callback_payloads_are_within_telegram_limit() -> None:
    job_id = str(uuid4())
    for kind in ("DELIVERY_CONFIRMATION", "SATISFACTION", "ACADEMIC_OUTCOME", "FEEDBACK_REMINDER", "RETENTION"):
        keyboard = followup_keyboard({"id": job_id, "follow_up_type": kind})
        assert keyboard is not None
        assert all(len(button.callback_data or "") <= 64 for row in keyboard.inline_keyboard for button in row)


def test_ai_marketing_ideas_reject_unverified_numeric_claims() -> None:
    with pytest.raises(ValidationError):
        MarketingIdea(area="retention", action="Offer a 20 percent discount", measure="repeat orders")
    with pytest.raises(ValidationError):
        MarketingIdea(area="satisfaction", action="Suggest a follow-up survey", measure="increase ratings by 15 points")


class _FakeCRM:
    def __init__(self) -> None:
        self.finished: list[tuple] = []
        self.blocked: list[int] = []

    async def finish(self, job_id, status, reason=None, message_id=None, retry_at=None):
        self.finished.append((job_id, status, reason, message_id, retry_at))
        return True

    async def mark_blocked(self, user_id):
        self.blocked.append(user_id)


class _FakeBot:
    def __init__(self, error=None):
        self.error = error
        self.calls = 0

    async def send_message(self, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return type("Message", (), {"message_id": 321})()


@pytest.mark.asyncio
async def test_uncertain_timeout_is_reconciled_without_automatic_retry() -> None:
    crm = _FakeCRM()
    bot = _FakeBot(TimedOut("response timed out"))
    worker = CRMFollowupWorker(Settings(_env_file=None), crm, bot)
    job_id = str(uuid4())
    await worker._send({"id": job_id, "telegram_user_id": 12345, "follow_up_type": "SATISFACTION", "message_text": "Rate this", "attempt_count": 1})
    assert bot.calls == 1
    assert crm.finished[0][0:3] == (job_id, "RECONCILIATION", "TimedOut")


@pytest.mark.asyncio
async def test_telegram_rate_limit_is_rescheduled_after_backoff() -> None:
    crm = _FakeCRM()
    worker = CRMFollowupWorker(Settings(_env_file=None), crm, _FakeBot(RetryAfter(2)))
    await worker._send({"id": str(uuid4()), "telegram_user_id": 12345, "follow_up_type": "RETENTION", "message_text": "Hello", "attempt_count": 2})
    status, reason, retry_at = crm.finished[0][1], crm.finished[0][2], crm.finished[0][4]
    assert status == "SCHEDULED"
    assert reason == "Telegram rate limit"
    assert isinstance(retry_at, datetime) and retry_at > datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_successful_followup_records_telegram_message_id() -> None:
    crm = _FakeCRM()
    worker = CRMFollowupWorker(Settings(_env_file=None), crm, _FakeBot())
    job_id = str(uuid4())
    await worker._send({"id": job_id, "telegram_user_id": 12345, "follow_up_type": "RETENTION", "message_text": "Hello", "attempt_count": 1})
    assert crm.finished[0][0:4] == (job_id, "SENT", None, 321)
