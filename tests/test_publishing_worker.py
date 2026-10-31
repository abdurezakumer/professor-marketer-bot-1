from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from telegram.error import TimedOut

from app.config import Settings
from app.publishing.worker import PublishingWorker


class FakeContentRepository:
    def __init__(self, post):
        self.post = post
        self.finished = []

    async def get_post(self, post_id):
        return self.post

    async def start_publication(self, job_id, worker_id, destination):
        return {"id": str(uuid4())}

    async def finish_publication(self, publication_id, status, message_ids, error_code, error_message, next_retry_at=None):
        self.finished.append((status, message_ids, error_code, error_message, next_retry_at))


def sample_post(approved_by=7):
    return {
        "id": str(uuid4()),
        "status": "SCHEDULED",
        "created_by": 7,
        "approved_by": approved_by,
        "structured_content": {
            "title": "A clear proposal",
            "category": "educational_tips",
            "objective": "educate",
            "target_audience": "students",
            "topic": "proposal planning",
            "hook": "Start with one research question.",
            "body": "Write down what your study needs to find out before selecting a method.",
            "call_to_action": None,
            "hashtags": [],
            "suggested_media": None,
            "suggested_publication_time": None,
            "campaign_id": None,
            "requires_fact_check": False,
            "quality_notes": [],
        },
    }


def sample_job():
    return {"id": str(uuid4()), "related_record_id": str(uuid4()), "destination_chat_id": "@students", "attempt_count": 1, "max_attempts": 5}


def fake_bot(send_message=None):
    bot = SimpleNamespace(
        get_chat=AsyncMock(return_value=SimpleNamespace(type="channel")),
        get_me=AsyncMock(return_value=SimpleNamespace(id=10)),
        get_chat_member=AsyncMock(return_value=SimpleNamespace(status="administrator", can_post_messages=True)),
        send_message=send_message or AsyncMock(return_value=SimpleNamespace(message_id=123)),
    )
    return bot


@pytest.mark.asyncio
async def test_due_approved_post_is_published_and_recorded() -> None:
    config = Settings(telegram_admin_ids="7", telegram_channel_id="@students")
    repo = FakeContentRepository(sample_post())
    bot = fake_bot()
    worker = PublishingWorker(config, repo, bot)
    job = sample_job()
    job["destination_chat_id"] = "@students"
    await worker._process_job(job)
    assert bot.send_message.await_count == 1
    assert repo.finished[0][0] == "SUCCEEDED"
    assert repo.finished[0][1] == [123]


@pytest.mark.asyncio
async def test_ambiguous_telegram_timeout_requires_reconciliation() -> None:
    config = Settings(telegram_admin_ids="7", telegram_channel_id="@students")
    repo = FakeContentRepository(sample_post())
    send = AsyncMock(side_effect=TimedOut("timeout"))
    bot = fake_bot(send)
    worker = PublishingWorker(config, repo, bot)
    job = sample_job()
    job["destination_chat_id"] = "@students"
    await worker._process_job(job)
    assert repo.finished[0][0] == "RECONCILIATION"
    assert repo.finished[0][2] == "TimedOut"


@pytest.mark.asyncio
async def test_delayed_job_revalidates_approver_allowlist() -> None:
    config = Settings(telegram_admin_ids="9", telegram_channel_id="@students")
    repo = FakeContentRepository(sample_post(approved_by=7))
    bot = fake_bot()
    worker = PublishingWorker(config, repo, bot)
    job = sample_job()
    job["destination_chat_id"] = "@students"
    await worker._process_job(job)
    assert repo.finished[0][0] == "FAILED"
    assert repo.finished[0][2] == "authorization_invalid"
    bot.send_message.assert_awaited_once()
    assert bot.send_message.await_args.kwargs["chat_id"] == 9


def test_post_call_to_action_uses_unique_post_start_parameter() -> None:
    post = sample_post()
    config = Settings(telegram_channel_id="@students", telegram_discussion_group="@class_group")
    worker = PublishingWorker(config, FakeContentRepository(post), fake_bot())
    post["id"] = str(uuid4())
    post["structured_content"]["call_to_action"] = "Ask a question in the bot for service information."
    keyboard = worker._call_to_action_keyboard(post, "example_bot")
    assert keyboard is not None
    urls = [button.url for row in keyboard.inline_keyboard for button in row]
    assert f"https://t.me/example_bot?start=post_{post['id']}" in urls
    assert "https://t.me/class_group" in urls

