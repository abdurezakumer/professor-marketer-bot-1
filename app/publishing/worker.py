from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError, TimedOut

from app.ai.schemas import StructuredContent
from app.config import Settings
from app.database.repositories import ContentRepository
from app.marketing.formatter import format_content

logger = logging.getLogger(__name__)


class PublishingWorker:
    def __init__(self, config: Settings, content: ContentRepository, bot: Bot) -> None:
        self.config = config
        self.content = content
        self.bot = bot
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"
        self._stop = asyncio.Event()
        self.last_poll_at: datetime | None = None
        self.last_error: str | None = None
        self.running = False

    async def run(self) -> None:
        self.running = True
        logger.info("Persistent publishing worker started", extra={"worker_id": self.worker_id})
        try:
            while not self._stop.is_set():
                await self.run_once()
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.config.scheduler_poll_interval_seconds)
                except TimeoutError:
                    pass
        finally:
            self.running = False
            logger.info("Persistent publishing worker stopped", extra={"worker_id": self.worker_id})

    def stop(self) -> None:
        self._stop.set()

    async def run_once(self) -> int:
        self.last_poll_at = datetime.now(timezone.utc)
        try:
            await self.content.reconcile_expired_jobs(self.config.publish_lease_seconds)
            jobs = await self.content.due_jobs(self.worker_id, self.config.scheduler_batch_size)
            for job in jobs:
                try:
                    await self._process_job(job)
                except Exception:
                    logger.exception("Claimed publishing job stopped unexpectedly", extra={"job_id": job.get("id")})
            self.last_error = None
            return len(jobs)
        except Exception as exc:
            self.last_error = type(exc).__name__
            logger.exception("Publishing worker iteration failed", extra={"worker_id": self.worker_id})
            return 0

    async def _process_job(self, job: dict[str, Any]) -> None:
        post_id = UUID(str(job["related_record_id"]))
        post = await self.content.get_post(post_id)
        if not post:
            logger.error("Claimed publishing job has no content post", extra={"job_id": job.get("id")})
            return
        destination = str(job.get("destination_chat_id") or "").strip()
        publication = await self.content.start_publication(UUID(job["id"]), self.worker_id, destination)
        if not publication:
            logger.error("Unable to record publication attempt", extra={"job_id": job.get("id")})
            return
        publication_id = UUID(publication["id"])

        approved_by = post.get("approved_by")
        created_by = post.get("created_by")
        if approved_by is None or int(approved_by) not in self.config.admin_ids or created_by is None:
            await self._finish(publication_id, "FAILED", [], "authorization_invalid", "The approving administrator is no longer authorized. Reapprove the post before scheduling it again.")
            await self._notify("A scheduled post was stopped because its approval could not be validated against the current administrator allowlist.")
            return
        configured_channel = self.config.telegram_channel_id.strip()
        if not configured_channel or destination != configured_channel:
            await self._finish(publication_id, "FAILED", [], "channel_configuration_changed", "The scheduled channel does not match TELEGRAM_CHANNEL_ID. Verify the channel and schedule the approved post again.")
            await self._notify("A scheduled post was stopped because the configured destination channel changed or is missing.")
            return

        try:
            bot_username = await self._verify_channel(destination)
        except (BadRequest, Forbidden) as exc:
            await self._finish(publication_id, "FAILED", [], type(exc).__name__, "The bot cannot post to the configured channel. Check that it is an administrator with permission to post.")
            await self._notify("A scheduled post failed channel permission checks. Add the bot as a channel administrator with permission to post, then schedule the post again.")
            return
        except (NetworkError, TimedOut):
            await self._retry_or_fail(job, publication_id, "channel_check_network_error", "The channel check could not reach Telegram.")
            return
        except TelegramError as exc:
            await self._finish(publication_id, "FAILED", [], type(exc).__name__, "Telegram rejected the configured channel. Run Test Channel Connection and correct the channel configuration.")
            await self._notify("A scheduled post failed because Telegram rejected the configured channel.")
            return

        try:
            content = StructuredContent.model_validate(post["structured_content"])
            messages = format_content(content.model_dump(mode="json"))
        except Exception:
            await self._finish(publication_id, "FAILED", [], "invalid_content", "The stored content could not be formatted for Telegram. Revise and approve the post again.")
            await self._notify("A scheduled post failed validation before sending. Open the content in the pipeline and revise it.")
            return

        if post.get("campaign_id"):
            try:
                campaign_active = await self.content.referral_promotion_allowed(UUID(str(post["campaign_id"])), post_id)
            except Exception as exc:
                logger.warning("Unable to verify referral campaign before publication", extra={"error_type": type(exc).__name__})
                campaign_active = False
            if not campaign_active:
                await self._finish(publication_id, "FAILED", [], "referral_campaign_inactive", "The associated referral campaign is no longer active or has reached its promotion limit. Review the post and campaign before rescheduling.")
                await self._notify("A scheduled referral promotion was stopped because its campaign is inactive, expired, exhausted, or over its promotion limit.")
                return

        message_ids: list[int] = []
        try:
            for index, message in enumerate(messages):
                sent = await self.bot.send_message(
                    chat_id=destination,
                    text=message,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    reply_markup=self._call_to_action_keyboard(post, bot_username) if index == len(messages) - 1 else None,
                )
                message_ids.append(int(sent.message_id))
        except RetryAfter as exc:
            if message_ids:
                await self._finish(publication_id, "RECONCILIATION", message_ids, "partial_rate_limit", "Telegram accepted part of a split post and rate-limited the next message. Check the channel before retrying.")
                await self._notify("A multi-message post was only partly published before Telegram rate-limited it. Check the channel and resolve the job under Reconciliation.")
            else:
                retry_seconds = max(1, int(exc.retry_after))
                await self._retry_or_fail(job, publication_id, "telegram_rate_limit", "Telegram rate-limited publication.", retry_after=retry_seconds)
            return
        except (TimedOut, NetworkError) as exc:
            await self._finish(publication_id, "RECONCILIATION", message_ids, type(exc).__name__, "Telegram's response was lost; the message may already be visible. Check the channel before retrying.")
            await self._notify("Telegram did not confirm a scheduled post. It may already be visible, so the bot paused automatic retries for reconciliation.")
            return
        except (BadRequest, Forbidden) as exc:
            if message_ids:
                await self._finish(publication_id, "RECONCILIATION", message_ids, type(exc).__name__, "Telegram rejected a later part after earlier parts were sent. Check the channel before retrying.")
                await self._notify("A split post was only partly published. Check the channel and revise the post before retrying.")
            else:
                await self._finish(publication_id, "FAILED", [], type(exc).__name__, "Telegram rejected the post. Check channel permissions and message formatting.")
                await self._notify("Telegram rejected a post before publication. Check the channel permissions and review the formatting.")
            return
        except TelegramError as exc:
            await self._finish(publication_id, "RECONCILIATION", message_ids, type(exc).__name__, "Telegram returned an unexpected result. Check the channel before retrying.")
            await self._notify("Telegram returned an uncertain result for a scheduled post. Automatic retries are paused until the channel is checked.")
            return

        await self._finish(publication_id, "SUCCEEDED", message_ids, None, None)
        logger.info("Scheduled post published", extra={"post_id": str(post_id), "job_id": str(job["id"]), "message_count": len(message_ids)})

    async def _verify_channel(self, destination: str) -> str | None:
        chat = await self.bot.get_chat(destination)
        if getattr(chat, "type", None) != "channel":
            raise BadRequest("Configured destination is not a channel")
        bot_user = await self.bot.get_me()
        member = await self.bot.get_chat_member(destination, bot_user.id)
        if getattr(member, "status", None) not in {"administrator", "creator"}:
            raise Forbidden("Bot is not an administrator in this channel")
        if getattr(member, "status", None) == "administrator" and not getattr(member, "can_post_messages", False):
            raise Forbidden("Bot cannot post messages in this channel")
        return getattr(bot_user, "username", None)

    def _call_to_action_keyboard(self, post: dict[str, Any], bot_username: str | None) -> InlineKeyboardMarkup | None:
        content = post.get("structured_content") or {}
        cta = str(content.get("call_to_action") or "").casefold()
        buttons: list[InlineKeyboardButton] = []
        if bot_username and any(word in cta for word in ("bot", "ask", "message", "contact", "inquir")):
            buttons.append(InlineKeyboardButton(
                text="Ask in the bot",
                url=f"https://t.me/{bot_username}?start=post_{post['id']}",
            ))
        discussion = self.config.telegram_discussion_group.strip()
        discussion_url = self._discussion_url(discussion)
        if discussion_url:
            buttons.append(InlineKeyboardButton(text="Open discussion", url=discussion_url))
        return InlineKeyboardMarkup([buttons]) if buttons else None

    @staticmethod
    def _discussion_url(value: str) -> str | None:
        if not value:
            return None
        if value.startswith("@") and re.fullmatch(r"[A-Za-z0-9_]{5,32}", value[1:]):
            return f"https://t.me/{value[1:]}"
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.netloc == "t.me" and not parsed.query and not parsed.fragment and len(value) <= 120:
            if re.fullmatch(r"/[A-Za-z0-9_+-]{5,64}", parsed.path):
                return value
        return None

    async def _retry_or_fail(
        self, job: dict[str, Any], publication_id: UUID, code: str, message: str, retry_after: int | None = None,
    ) -> None:
        attempt = int(job.get("attempt_count") or 1)
        maximum = int(job.get("max_attempts") or self.config.max_publish_attempts)
        if attempt >= maximum:
            await self._finish(publication_id, "FAILED", [], code, f"{message} Maximum attempts reached.")
            await self._notify(f"A scheduled post failed after {attempt} attempts. {message}")
            return
        delay = retry_after if retry_after is not None else min(3600, 30 * (2 ** max(0, attempt - 1)))
        next_retry = datetime.now(timezone.utc) + timedelta(seconds=min(delay, 86400))
        await self._finish(publication_id, "RETRY_WAIT", [], code, message, next_retry)
        await self._notify(f"A scheduled post could not be sent. It will retry after {next_retry.astimezone(ZoneInfo(self.config.default_timezone)).strftime('%Y-%m-%d %H:%M %Z')}.")

    async def _finish(
        self, publication_id: UUID, status: str, message_ids: list[int],
        error_code: str | None, error_message: str | None, next_retry_at: datetime | None = None,
    ) -> None:
        await self.content.finish_publication(publication_id, status, message_ids, error_code, error_message, next_retry_at)

    async def _notify(self, message: str) -> None:
        for admin_id in self.config.admin_ids:
            try:
                await self.bot.send_message(chat_id=admin_id, text=message)
            except TelegramError:
                logger.warning("Unable to notify administrator about a publishing failure", extra={"admin_id": admin_id})

