from __future__ import annotations

import asyncio
import logging
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, WebAppInfo
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import Application, ApplicationHandlerStop, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, TypeHandler, filters

from app.ai.schemas import GenerationRequest, StructuredContent
from app.i18n import load_user_language, reply_localized, set_cached_language, translate, translate_markup
from app.marketing.analytics import format_analytics_report, period_range
from app.marketing.formatter import format_content
from app.marketing.reviewer import ContentReviewer
from app.referrals.attribution import parse_referral_start_parameter
from app.security import require_admin

logger = logging.getLogger(__name__)

PROVIDERS = {"gemini": "Google Gemini", "openai": "OpenAI", "deepseek": "DeepSeek"}
CATEGORIES = {
    "educational_tips": "Educational tips",
    "research_methodology": "Research methodology",
    "academic_writing": "Academic writing",
    "referencing_formatting": "Referencing and formatting",
    "student_mistakes": "Common student mistakes",
    "student_questions": "Student questions",
    "polls_engagement": "Polls and engagement",
    "free_resources": "Free learning resources",
    "service_promotion": "Service information",
    "verified_testimonials": "Verified testimonials",
    "referral_campaigns": "Referral campaign announcements",
    "seasonal_academic": "Seasonal academic content",
    "weekly_recap": "Weekly recap",
}


def _services(context: ContextTypes.DEFAULT_TYPE) -> dict[str, Any]:
    return context.application.bot_data["services"]


def _admin_id(update: Update) -> int:
    return int(update.effective_user.id)


async def _present(update: Update, text: str, keyboard: InlineKeyboardMarkup | None = None, *, parse_mode: str | None = "HTML") -> None:
    user_id = update.effective_user.id if update.effective_user else None
    text = translate(text, user_id)
    keyboard = translate_markup(keyboard, user_id)
    query = update.callback_query
    if query:
        try:
            await query.edit_message_text(text, reply_markup=keyboard, parse_mode=parse_mode, disable_web_page_preview=True)
            return
        except BadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            logger.info("Unable to edit Telegram dashboard message", extra={"error_type": type(exc).__name__})
    elif update.effective_message:
        await update.effective_message.reply_text(text, reply_markup=keyboard, parse_mode=parse_mode, disable_web_page_preview=True)


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _main_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [_button("AI Marketing Manager", "mkt:manager"), _button("AI Provider Settings", "mkt:provider")],
        [_button("Generate New Post", "mkt:generate"), _button("Content Pipeline", "mkt:pipeline:0")],
        [_button("Content Calendar", "mkt:calendar:0"), _button("Scheduled Posts", "mkt:scheduled:0")],
        [_button("Published Posts", "mkt:published:0"), _button("Marketing Strategy", "mkt:strategy")],
        [_button("Analytics and Reports", "mkt:analytics"), _button("System Status", "mkt:status")],
        [_button("Required Channels", "channel:admin")],
        [_button("Coin Top-Ups", "walletadmin:home"), _button("Referral", "refadmin:home")],
        [_button("CRM & Customers", "crma:home")],
        [_button("📋 Academic Projects", "project:admin:list")],
    ]
    return InlineKeyboardMarkup(rows)


def _admin_dashboard_keyboard(config: Any) -> InlineKeyboardMarkup:
    rows = [list(row) for row in _main_keyboard().inline_keyboard]
    if config.telegram_webapp_url:
        rows.insert(0, [InlineKeyboardButton("Open Admin Mini App", web_app=WebAppInfo(url=config.telegram_webapp_url))])
    return InlineKeyboardMarkup(rows)


def _customer_dashboard_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [_button("💼 Wallet", "wallet:home"), _button("✍️ Start Writing", "user:write")],
        [_button("📁 My Files", "user:files"), _button("👥 Referrals", "ref:home")],
        [_button("⚙️ Settings", "crm:prefs"), _button("🆘 Help & Support", "user:help")],
    ])


async def _customer_referral_rows(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> list[dict[str, Any]] | None:
    try:
        return await _services(context)["referrals"].dashboard(user_id)
    except Exception as exc:
        logger.warning("Unable to load customer referral balance", extra={"error_type": type(exc).__name__})
        return None


def _customer_balance_summary(rows: list[dict[str, Any]] | None, config: Any) -> tuple[str, int | None]:
    if rows is None:
        return "unavailable", None
    balances: dict[str, Decimal] = {}
    referral_count = 0
    for row in rows:
        currency = str(row.get("currency") or config.default_referral_currency).upper()
        try:
            balances[currency] = balances.get(currency, Decimal("0")) + Decimal(str(row.get("available_balance") or 0))
        except (InvalidOperation, ValueError):
            logger.warning("Invalid referral balance returned for customer dashboard")
        try:
            referral_count += int(row.get("total_referrals") or 0)
        except (TypeError, ValueError):
            pass
    if not balances:
        balances[config.default_referral_currency] = Decimal("0")
    balance_text = " · ".join(f"{amount:.2f} {currency}" for currency, amount in sorted(balances.items()))
    return balance_text, referral_count


async def _customer_dashboard_text(
    context: ContextTypes.DEFAULT_TYPE,
    user: Any,
    welcome_text: str = "",
) -> str:
    config = _services(context)["config"]
    referral_rows = await _customer_referral_rows(context, user.id)
    _, referral_count = _customer_balance_summary(referral_rows, config)
    try:
        balance = f"{await _services(context)['wallet'].balance(user.id):.2f} system coins"
    except Exception as exc:
        logger.warning("Unable to load customer system coin balance", extra={"error_type": type(exc).__name__})
        balance = "unavailable"
    name = str(getattr(user, "first_name", "") or getattr(user, "full_name", "") or "there")
    name = " ".join(name.split())[:80]
    referrals = str(referral_count) if referral_count is not None else "unavailable"
    lines = [f"Hi, {name}!", f"🪙 System coin balance: {balance}", f"👥 Referrals: {referrals}"]
    if welcome_text:
        lines.extend(["", welcome_text])
    lines.extend(["", "Choose an option below."])
    return "\n".join(lines)


async def _present_start_dashboard(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    keyboard: InlineKeyboardMarkup,
) -> None:
    existing = context.user_data.get("required_join_message")
    if existing and not update.callback_query:
        try:
            await context.bot.edit_message_text(
                chat_id=existing[0], message_id=existing[1], text=text,
                reply_markup=keyboard, parse_mode=None, disable_web_page_preview=True,
            )
            context.user_data.pop("required_join_message", None)
            return
        except TelegramError as exc:
            logger.info("Unable to replace the automatic channel join screen", extra={"error_type": type(exc).__name__})
    context.user_data.pop("required_join_message", None)
    await _present(update, text, keyboard, parse_mode=None)


def _back() -> list[InlineKeyboardButton]:
    return [_button("Back", "mkt:main")]


def _start_parameter_from_update(update: Update) -> str:
    message = update.effective_message
    text = (message.text or "").strip() if message else ""
    if not text:
        return ""
    command, _, arguments = text.partition(" ")
    if command.split("@", 1)[0].casefold() != "/start":
        return ""
    return arguments.split(maxsplit=1)[0][:128] if arguments.strip() else ""


async def _remember_start_parameter(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    parameter = _start_parameter_from_update(update)
    if not user or not parameter:
        return
    context.user_data["pending_start_parameter"] = parameter
    try:
        await _services(context)["channel_access"].save_pending_start(user.id, parameter)
    except Exception as exc:
        logger.warning("Could not persist pending Telegram start parameter", extra={"error_type": type(exc).__name__})


async def _take_start_parameter(update: Update, context: ContextTypes.DEFAULT_TYPE) -> str:
    user = update.effective_user
    parameter = str(context.user_data.pop("pending_start_parameter", "") or "")
    if user:
        try:
            parameter = await _services(context)["channel_access"].consume_pending_start(user.id) or parameter
        except Exception as exc:
            logger.warning("Could not consume pending Telegram start parameter", extra={"error_type": type(exc).__name__})
    return parameter or _start_parameter_from_update(update)


async def _complete_start(update: Update, context: ContextTypes.DEFAULT_TYPE, start_parameter: str) -> None:
    user = update.effective_user
    referral_result = None
    welcome_text = "Welcome. This bot shares academic learning tips and information about available support. Use /help to see what is available."
    if user:
        try:
            await _services(context)["content"].log_event(
                "bot_start", user.id, {"start_parameter": start_parameter} if start_parameter else {},
            )
        except Exception:
            logger.exception("Unable to record Telegram bot-start event")
        referral_code = parse_referral_start_parameter(start_parameter)
        if referral_code:
            try:
                referral_result = await _services(context)["referrals"].attribute_start(referral_code, user.id)
                if referral_result and referral_result.get("outcome") == "ATTRIBUTED":
                    welcome_text = "Your referral was recorded. Rewards depend on the campaign's qualifying conditions and a verified eligible purchase."
                    try:
                        campaign = await _services(context)["referrals"].campaign(UUID(referral_result["campaign_id"]))
                        landing_message = (campaign or {}).get("landing_message")
                        if landing_message:
                            welcome_text = f"{landing_message}\n\n{welcome_text}"
                    except Exception:
                        logger.exception("Unable to load the referral campaign welcome message")
                    try:
                        referrer_id = int(referral_result["referrer_telegram_user_id"])
                        try:
                            set_cached_language(referrer_id, await _services(context)["crm"].language(referrer_id))
                        except Exception:
                            pass
                        await context.bot.send_message(
                            chat_id=referrer_id,
                            text=translate("A new bot start was recorded through your referral link. A reward is considered only after a verified qualifying payment.", referrer_id),
                        )
                    except TelegramError:
                        logger.info("Referral participant could not be notified about a new attribution")
            except Exception:
                logger.exception("Unable to process Telegram referral start")
        try:
            await _services(context)["crm"].capture_customer(
                user.id, user.username, user.full_name or user.first_name or "Telegram customer", start_parameter,
            )
        except Exception as exc:
            logger.warning("CRM customer capture unavailable", extra={"error_type": type(exc).__name__})
    chat = update.effective_chat
    config = _services(context)["config"]
    if user and chat and chat.type == "private" and user.id in config.admin_ids:
        dashboard_text = f"{welcome_text}\n\nAdmin Dashboard\nChoose a section below."
        if not config.telegram_webapp_url:
            dashboard_text += "\n\nThe Admin Mini App button is unavailable until a public HTTPS URL is configured."
        await _present_start_dashboard(update, context, dashboard_text, _admin_dashboard_keyboard(config))
    elif chat and chat.type == "private":
        dashboard_text = await _customer_dashboard_text(context, user, welcome_text) if user else "Main Dashboard"
        await _present_start_dashboard(update, context, dashboard_text, _customer_dashboard_keyboard())
    else:
        await _present(update, welcome_text, parse_mode=None)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("customer_dashboard_pending", None)
    context.user_data.pop("academic_project_pending", None)
    context.user_data.pop("wallet_pending", None)
    await _complete_start(update, context, await _take_start_parameter(update, context))


async def user_dashboard_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not user:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await query.answer(translate("Open the bot in a private chat to use your dashboard.", user.id), show_alert=True)
        return

    await query.answer()
    data = query.data or ""
    context.user_data.pop("academic_project_pending", None)
    if data != "user:wallet":
        context.user_data.pop("wallet_pending", None)
    if data == "user:main":
        context.user_data.pop("customer_dashboard_pending", None)
        await _present(update, await _customer_dashboard_text(context, user), _customer_dashboard_keyboard(), parse_mode=None)
    elif data == "user:wallet":
        context.user_data.pop("customer_dashboard_pending", None)
        context.user_data.pop("wallet_pending", None)
        from app.wallet.telegram import show_user_wallet

        await show_user_wallet(update, context)
    elif data == "user:write":
        from app.academic_projects.telegram import start_project_types

        await start_project_types(update, context)
    elif data == "user:files":
        context.user_data.pop("customer_dashboard_pending", None)
        from app.academic_projects.telegram import show_user_projects

        await show_user_projects(update, context)
    elif data == "user:help":
        context.user_data.pop("customer_dashboard_pending", None)
        await _present(
            update,
            "<b>🆘 Help &amp; Support</b>\nChoose Message Support to send a question to the support team. For referral balances and campaign terms, open Referrals.",
            InlineKeyboardMarkup([[_button("Message Support", "user:support"), _button("Referrals", "ref:home")], [_button("Main Dashboard", "user:main")]]),
        )
    elif data in {"user:support", "user:cancel"}:
        if data == "user:cancel":
            context.user_data.pop("customer_dashboard_pending", None)
            await _present(update, await _customer_dashboard_text(context, user), _customer_dashboard_keyboard(), parse_mode=None)
        else:
            context.user_data["customer_dashboard_pending"] = "support_request"
            await _present(
                update,
                "Send your support question in one message (2–1,500 characters). It will be shared privately with the bot's configured administrators.",
                InlineKeyboardMarkup([[_button("Cancel", "user:cancel"), _button("Main Dashboard", "user:main")]]),
                parse_mode=None,
            )


async def _channel_membership(
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    channels = await _services(context)["channel_access"].required_channels()
    missing: list[dict[str, Any]] = []
    for channel in channels:
        for attempt in range(2):
            try:
                member = await context.bot.get_chat_member(channel["telegram_chat_id"], user_id)
                joined = member.status in {"creator", "administrator", "member"}
                if member.status == "restricted":
                    joined = bool(getattr(member, "is_member", False))
                if not joined:
                    missing.append(channel)
                break
            except (BadRequest, Forbidden) as exc:
                description = str(exc).casefold()
                needs_admin = any(phrase in description for phrase in ("member list is inaccessible", "not enough rights", "bot is not a member"))
                kind = "bot_admin_required" if needs_admin else "configuration_error"
                logger.warning("Could not check required Telegram channel membership", extra={"error_type": type(exc).__name__, "kind": kind})
                return missing, {"kind": kind, "channel": channel}
            except TelegramError as exc:
                if attempt == 0:
                    await asyncio.sleep(1)
                    continue
                logger.warning("Telegram channel membership check failed after automatic retry", extra={"error_type": type(exc).__name__})
                return missing, {"kind": "temporarily_unavailable", "channel": channel}
    return missing, None


def _start_membership_monitor(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or context.user_data.get("membership_monitor_id"):
        return
    monitor_id = uuid4().hex
    context.user_data["membership_monitor_id"] = monitor_id
    context.application.create_task(
        _monitor_channel_membership(update, context, user.id, monitor_id),
        name=f"required-channel-monitor-{user.id}",
    )


async def _monitor_channel_membership(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int,
    monitor_id: str,
) -> None:
    try:
        for _ in range(24):
            await asyncio.sleep(15)
            if context.user_data.get("membership_monitor_id") != monitor_id:
                return
            missing, verification_error = await _channel_membership(context, user_id)
            if verification_error:
                if verification_error.get("kind") == "temporarily_unavailable":
                    continue
                await _show_channel_join(
                    update,
                    context,
                    await _services(context)["channel_access"].required_channels(),
                    verification_error=verification_error,
                )
                return
            if missing:
                if not context.user_data.get("required_join_message"):
                    await _show_channel_join(update, context, missing)
                continue

            context.user_data.pop("membership_monitor_id", None)
            start_parameter = await _take_start_parameter(update, context)
            await _complete_start(update, context, start_parameter)
            return
    except Exception as exc:
        logger.warning("Automatic required-channel membership monitor stopped", extra={"error_type": type(exc).__name__})
    finally:
        if context.user_data.get("membership_monitor_id") == monitor_id:
            context.user_data.pop("membership_monitor_id", None)


async def _show_channel_join(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    channels: list[dict[str, Any]],
    *,
    verification_error: dict[str, Any] | None = None,
) -> None:
    lines = ["📢 <b>Required channel access</b>", "━━━━━━━━━━━━━━━━━━"]
    if verification_error and verification_error.get("kind") == "bot_admin_required":
        blocked_title = escape(str(verification_error["channel"].get("title") or "this channel"))
        lines.append(f"⚠️ I can't verify membership in <b>{blocked_title}</b> because the bot needs administrator access there.")
        lines.append("Ask a channel administrator to make this bot an administrator so membership can be checked automatically.")
    elif verification_error and verification_error.get("kind") == "configuration_error":
        blocked_title = escape(str(verification_error["channel"].get("title") or "this channel"))
        lines.append(f"⚠️ Telegram rejected the membership check for <b>{blocked_title}</b>. Ask the bot administrator to review its channel settings.")
    elif verification_error:
        lines.append("I'm checking automatically. Your dashboard will open as soon as Telegram responds.")
    else:
        lines.append("Join the channel to continue. I'll check automatically and open your dashboard when Telegram confirms your membership.")
    rows = []
    for channel in channels:
        title = escape(str(channel.get("title") or channel.get("telegram_chat_id") or "Required channel"))
        invite_url = str(channel.get("invite_url") or "")
        if invite_url:
            rows.append([InlineKeyboardButton(f"Join {title}"[:64], url=invite_url)])
        else:
            lines.append(f"• {title} — ask an administrator for an invite link.")
    keyboard = InlineKeyboardMarkup(rows) if rows else None
    text = "\n".join(lines)
    query = update.callback_query
    if query:
        await _present(update, text, keyboard)
        if query.message:
            context.user_data["required_join_message"] = (query.message.chat_id, query.message.message_id)
        return

    message = update.effective_message
    existing = context.user_data.get("required_join_message")
    if existing:
        chat_id, message_id = existing
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id, message_id=message_id, text=text, reply_markup=keyboard,
                parse_mode="HTML", disable_web_page_preview=True,
            )
            return
        except TelegramError as exc:
            logger.info("Unable to edit the existing channel join message", extra={"error_type": type(exc).__name__})
    if message:
        sent = await message.reply_text(text, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True)
        context.user_data["required_join_message"] = (sent.chat_id, sent.message_id)


async def required_channel_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    chat = update.effective_chat
    if not user or not chat or chat.type != "private":
        return

    start_parameter = _start_parameter_from_update(update)
    channels = await _services(context)["channel_access"].required_channels()
    if start_parameter and channels:
        await _remember_start_parameter(update, context)
    if not channels:
        return

    query = update.callback_query
    if query and query.data == "channel:check":
        await query.answer("Checking automatically…")
        missing, verification_error = await _channel_membership(context, user.id)
        if verification_error:
            if verification_error["kind"] == "temporarily_unavailable":
                _start_membership_monitor(update, context)
                raise ApplicationHandlerStop
            await _show_channel_join(update, context, channels, verification_error=verification_error)
            raise ApplicationHandlerStop
        if missing:
            await _show_channel_join(update, context, missing)
            _start_membership_monitor(update, context)
            raise ApplicationHandlerStop
        context.user_data.pop("membership_monitor_id", None)
        context.user_data.pop("required_join_message", None)
        await _complete_start(update, context, await _take_start_parameter(update, context))
        raise ApplicationHandlerStop

    missing, verification_error = await _channel_membership(context, user.id)
    if verification_error:
        if query:
            if verification_error["kind"] == "temporarily_unavailable":
                await query.answer("Checking automatically…")
                _start_membership_monitor(update, context)
                raise ApplicationHandlerStop
            if verification_error["kind"] == "bot_admin_required":
                alert = "The bot needs administrator access to verify this channel."
            elif verification_error["kind"] == "configuration_error":
                alert = "The channel settings need review by the bot administrator."
            else:
                alert = "Membership is being checked automatically."
            await query.answer(alert, show_alert=True)
        if verification_error["kind"] == "temporarily_unavailable":
            _start_membership_monitor(update, context)
        else:
            await _show_channel_join(update, context, channels, verification_error=verification_error)
        raise ApplicationHandlerStop
    if missing:
        if query:
            await query.answer("Join the required channel. I'll check automatically after you join.", show_alert=True)
        await _show_channel_join(update, context, missing)
        _start_membership_monitor(update, context)
        raise ApplicationHandlerStop
    context.user_data.pop("membership_monitor_id", None)


def _channel_admin_keyboard(records: list[dict[str, Any]], manageable: bool) -> InlineKeyboardMarkup:
    rows = []
    for channel in records:
        if channel.get("id") and channel.get("is_active"):
            title = str(channel.get("title") or channel.get("telegram_chat_id") or "Channel")[:32]
            rows.append([_button(f"Remove {title}", f"channel:remove:{channel['id']}")])
    if manageable:
        rows.append([_button("➕ Add required channel", "channel:add")])
    rows.append([_button("⬅️ Back", "mkt:main"), _button("🏠 Main Menu", "mkt:main")])
    return InlineKeyboardMarkup(rows)


def _channel_admin_text(records: list[dict[str, Any]], manageable: bool) -> str:
    lines = ["<b>Required Channels</b>", "━━━━━━━━━━━━━━━━━━"]
    active = [row for row in records if row.get("is_active", True)]
    if active:
        for channel in active:
            lines.append(f"• {escape(str(channel.get('title') or channel.get('telegram_chat_id')))} · <code>{escape(str(channel.get('telegram_chat_id')))}</code>")
    else:
        lines.append("No required channels are configured.")
    if not manageable:
        lines.append("\nApply <code>migrations/004_telegram_access.sql</code> to manage channels here. Environment-configured channels remain active.")
    return "\n".join(lines)


async def _show_required_channels(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    records, manageable = await _services(context)["channel_access"].channel_records()
    await _present(update, _channel_admin_text(records, manageable), _channel_admin_keyboard(records, manageable))
    if update.callback_query and update.callback_query.message:
        context.user_data["channel_admin_message"] = (
            update.callback_query.message.chat_id, update.callback_query.message.message_id,
        )


async def channel_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    if not await require_admin(update, _services(context)["config"].admin_ids):
        return
    await query.answer()
    data = query.data or ""
    try:
        access = _services(context)["channel_access"]
        if data == "channel:admin":
            context.user_data.pop("pending_channel_admin_input", None)
            await _show_required_channels(update, context)
        elif data == "channel:add":
            records, manageable = await access.channel_records()
            if not manageable:
                await _present(update, _channel_admin_text(records, manageable), _channel_admin_keyboard(records, manageable))
                return
            context.user_data.pop("pending_action", None)
            context.user_data["pending_channel_admin_input"] = True
            await _present(
                update,
                "Send <code>@channel | https://t.me/channel | Channel name</code>. For a private channel, include its invite URL and numeric chat ID. The bot must be an administrator there.",
                InlineKeyboardMarkup([[_button("Cancel", "channel:admin"), _button("Main Menu", "mkt:main")]]),
            )
            context.user_data["channel_admin_message"] = (query.message.chat_id, query.message.message_id)
        elif data.startswith("channel:remove:"):
            await access.remove_channel(data.split(":", 2)[2])
            await _show_required_channels(update, context)
        else:
            await _show_required_channels(update, context)
    except Exception as exc:
        logger.exception("Required channel administrator action failed")
        await _present(update, f"<b>Channel settings could not be updated.</b>\n{escape(str(exc))[:300]}", InlineKeyboardMarkup([[_button("Back", "channel:admin"), _button("Main Menu", "mkt:main")]]))


async def channel_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.user_data.get("pending_channel_admin_input") or not update.effective_message or not update.effective_user:
        return
    if update.effective_user.id not in _services(context)["config"].admin_ids:
        context.user_data.pop("pending_channel_admin_input", None)
        return

    text = (update.effective_message.text or "").strip()
    result_message = "Channel could not be added. Check the details and try again."
    try:
        parts = [part.strip() for part in text.split("|", 2)]
        if not parts[0] or len(parts[0]) > 128:
            raise ValueError("Enter a channel username or numeric chat ID.")
        chat = await context.bot.get_chat(parts[0])
        bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)
        if bot_member.status not in {"administrator", "creator"}:
            raise ValueError("Make the bot an administrator in that channel first.")
        invite_url = parts[1] if len(parts) > 1 else ""
        if not invite_url:
            invite_url = getattr(chat, "invite_link", None) or (f"https://t.me/{chat.username}" if chat.username else "")
        invite = urlsplit(invite_url)
        if invite.scheme != "https" or invite.hostname not in {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}:
            raise ValueError("A valid HTTPS Telegram invite link is required for this channel.")
        title = parts[2] if len(parts) > 2 else (getattr(chat, "title", None) or getattr(chat, "username", None) or str(chat.id))
        await _services(context)["channel_access"].add_channel(str(chat.id), title[:120], invite_url, update.effective_user.id)
        result_message = f"<b>Required channel added.</b>\n{escape(title)} is now checked for every private chat interaction."
    except ValueError as exc:
        result_message = f"<b>Channel not added.</b>\n{escape(str(exc))}"
    except Exception as exc:
        logger.exception("Unable to add a required Telegram channel", extra={"error_type": type(exc).__name__})
        result_message = "<b>Channel not added.</b>\nCheck that the bot is an administrator and that migration 004 has been applied."
    finally:
        context.user_data.pop("pending_channel_admin_input", None)
        try:
            await update.effective_message.delete()
        except TelegramError:
            pass

    destination = context.user_data.get("channel_admin_message")
    if destination:
        records, manageable = await _services(context)["channel_access"].channel_records()
        text = _channel_admin_text(records, manageable)
        keyboard = _channel_admin_keyboard(records, manageable)
        if result_message.startswith("<b>"):
            text += "\n\n" + result_message
        try:
            await context.bot.edit_message_text(
                chat_id=destination[0], message_id=destination[1], text=text,
                reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True,
            )
        except TelegramError as exc:
            logger.info("Unable to edit required channel admin screen", extra={"error_type": type(exc).__name__})


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(translate("Use /start to open the bot, /projects to view your academic projects, /preferences to manage optional follow-up messages, or /referrals to view your automatic referral link and rewards. Assigned staff can use /staffprojects. Administrators can open content management with /admin, referral management with /referraladmin, and customer records with /crm.", update.effective_user.id if update.effective_user else None))


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config = _services(context)["config"]
    if not await require_admin(update, config.admin_ids):
        return
    context.user_data.pop("pending_action", None)
    message = "Admin Dashboard\nChoose a section below."
    if not config.telegram_webapp_url:
        message += "\n\nThe Admin Mini App button is unavailable until a public HTTPS URL is configured."
    await _present(update, message, _admin_dashboard_keyboard(config), parse_mode=None)


async def health_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config = _services(context)["config"]
    if not await require_admin(update, config.admin_ids):
        return
    await _show_status(update, context)


async def _show_provider_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    active = await services["settings"].active_provider()
    configured = " · ".join(f"{name}: {'Configured' if services['registry'].is_configured(key) else 'Not configured'}" for key, name in PROVIDERS.items())
    text = (
        "<b>AI Provider Settings</b>\n"
        f"Active: {escape(PROVIDERS.get(active['active_provider'], active['active_provider']))} / {escape(active['active_model_display_name'])}\n"
        f"{configured}\n\nSelect a provider to view its catalog. A saved selection does not mean the API connection has been tested."
    )
    rows = [[_button(PROVIDERS[key], f"mkt:provider:{key}")] for key in PROVIDERS]
    rows.extend([[_button("Test Current Configuration", "mkt:test"), _button("View Current Configuration", "mkt:view")], _back()])
    await _present(update, text, InlineKeyboardMarkup(rows))


async def _show_models(update: Update, context: ContextTypes.DEFAULT_TYPE, provider_key: str) -> None:
    services = _services(context)
    if provider_key not in PROVIDERS:
        await _present(update, "That provider is not available.", InlineKeyboardMarkup([_back()]))
        return
    if not services["registry"].is_configured(provider_key):
        await _present(
            update,
            f"<b>{escape(PROVIDERS[provider_key])}</b>\nNo API key is configured. Add <code>{provider_key.upper()}_API_KEY</code> to the runtime environment, then restart the bot.",
            InlineKeyboardMarkup([_back()]),
        )
        return
    models = await services["settings"].models(provider_key)
    active = await services["settings"].active_provider()
    if not models:
        await _present(update, "No enabled models are available for this provider. Update the model catalog in Supabase.", InlineKeyboardMarkup([_back()]))
        return
    rows = []
    for model in models:
        mark = " ✓" if active["active_provider"] == provider_key and active["active_model_id"] == model["model_id"] else ""
        rows.append([_button(f"{model['display_name']}{mark}", f"mkt:model:{provider_key}:{model['model_id']}")])
    rows.append(_back())
    await _present(update, f"<b>{escape(PROVIDERS[provider_key])} models</b>\nChoose a model ID from the maintained catalog.", InlineKeyboardMarkup(rows))


async def _test_provider(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    active = await services["settings"].active_provider()
    provider_key = active["active_provider"]
    if not services["registry"].is_configured(provider_key):
        await _present(update, f"{PROVIDERS.get(provider_key, provider_key)} is selected, but its API key is not configured.", InlineKeyboardMarkup([_back()]))
        return
    await _present(update, "Testing the selected provider…", InlineKeyboardMarkup([_back()]))
    try:
        provider = services["registry"].create(provider_key)
        response = await provider.test_connection(active["active_model_id"])
        await services["settings"].audit(
            _admin_id(update), "ai_provider_test_succeeded", "ai_provider_settings", "global",
            new={"provider": provider_key, "model_id": active["active_model_id"]},
        )
        await _present(update, f"Connection test succeeded for {escape(provider_key)} / <code>{escape(active['active_model_id'])}</code>.", InlineKeyboardMarkup([_back()]))
    except Exception as exc:
        logger.warning("Provider connection test failed", extra={"provider": provider_key, "error_type": type(exc).__name__})
        await services["settings"].audit(
            _admin_id(update), "ai_provider_test_failed", "ai_provider_settings", "global",
            new={"provider": provider_key, "model_id": active["active_model_id"], "error_type": type(exc).__name__},
        )
        await _present(update, "The provider test failed. Check the key, model ID, API access, and provider status. The active selection was not changed.", InlineKeyboardMarkup([_back()]))


async def _view_provider(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    active = await services["settings"].active_provider()
    model = await services["settings"].model(active["active_provider"], active["active_model_id"])
    configured = "Configured" if services["registry"].is_configured(active["active_provider"]) else "Not configured"
    verified = (model or {}).get("last_verified_at") or "not verified"
    await _present(
        update,
        f"<b>Current AI configuration</b>\nProvider: {escape(PROVIDERS.get(active['active_provider'], active['active_provider']))} ({configured})\nDisplay name: {escape(active['active_model_display_name'])}\nAPI model ID: <code>{escape(active['active_model_id'])}</code>\nCatalog verified: {escape(str(verified))}\nLive connection: not tested in this view.",
        InlineKeyboardMarkup([_back()]),
    )


async def _generate_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rows = []
    choices = list(CATEGORIES.items())
    for index in range(0, len(choices), 2):
        rows.append([_button(label, f"mkt:category:{key}") for key, label in choices[index:index + 2]])
    rows.append(_back())
    await _present(update, "<b>Generate a post</b>\nChoose a category. You can enter a topic or ask the AI to propose one.", InlineKeyboardMarkup(rows))


async def _category_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, category: str) -> None:
    if category not in CATEGORIES:
        await _present(update, "Unknown content category.", InlineKeyboardMarkup([_back()]))
        return
    rows = [
        [_button("Enter a topic", f"mkt:topic:{category}:1"), _button("AI proposes topic", f"mkt:ai_topic:{category}:1")],
        [_button("2 alternatives", f"mkt:topic:{category}:2"), _button("3 alternatives", f"mkt:topic:{category}:3")],
        [_button("AI proposes 2", f"mkt:ai_topic:{category}:2"), _button("AI proposes 3", f"mkt:ai_topic:{category}:3")],
        _back(),
    ]
    await _present(update, f"<b>{escape(CATEGORIES[category])}</b>\nChoose how to start.", InlineKeyboardMarkup(rows))


async def _begin_generation(update: Update, context: ContextTypes.DEFAULT_TYPE, category: str, alternatives: int, topic: str | None) -> None:
    config = _services(context)["config"]
    if alternatives > min(config.max_alternatives_per_request, 5):
        await _present(update, f"The configured limit is {config.max_alternatives_per_request} alternatives.", InlineKeyboardMarkup([_back()]))
        return
    if topic is None:
        context.user_data["pending_action"] = {"kind": "generate_topic", "category": category, "alternatives": alternatives}
        await _present(update, "Send the post topic in one message. Keep it under 300 characters.", InlineKeyboardMarkup([_back()]), parse_mode=None)
        return
    await _generate_posts(update, context, category, alternatives, topic)


async def _generate_posts(update: Update, context: ContextTypes.DEFAULT_TYPE, category: str, alternatives: int, topic: str | None, calendar_slot: dict[str, Any] | None = None) -> None:
    services = _services(context)
    await _present(update, "Generating and reviewing the draft…", InlineKeyboardMarkup([_back()]))
    request = GenerationRequest(
        topic=topic,
        category=calendar_slot.get("category") if calendar_slot else category,
        objective=calendar_slot.get("objective", "educate") if calendar_slot else _objective_for(category),
        alternatives=alternatives,
        calendar_slot_id=UUID(calendar_slot["id"]) if calendar_slot else None,
    )
    try:
        posts = await services["generator"].generate(request, _admin_id(update))
        if calendar_slot:
            await services["content"].mark_calendar_generated(UUID(calendar_slot["id"]))
        lines = [f"<b>{len(posts)} draft{'s' if len(posts) != 1 else ''} added to the approval pipeline.</b>"]
        rows = []
        for index, post in enumerate(posts, 1):
            title = escape(post.get("title") or f"Draft {index}")
            lines.append(f"{index}. {title} · revision {post.get('current_revision', 1)} · quality: {'review required' if (post.get('quality_review') or {}).get('blocked') else 'ready for review'}")
            rows.append([_button(f"Open draft {index}", f"mkt:post:{post['id']}")])
        rows.append(_back())
        await _present(update, "\n".join(lines), InlineKeyboardMarkup(rows))
    except Exception as exc:
        logger.warning("Content generation failed", extra={"error_type": type(exc).__name__})
        message = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else "The content provider or database could not complete the request. Check configuration and try again."
        await _present(update, escape(message), InlineKeyboardMarkup([_back()]), parse_mode="HTML")


def _objective_for(category: str) -> str:
    if category in {"polls_engagement", "student_questions"}:
        return "encourage discussion"
    if category == "service_promotion":
        return "generate qualified service inquiries"
    if category == "free_resources":
        return "build trust through useful resources"
    return "educate and build trust"


async def _show_posts(update: Update, context: ContextTypes.DEFAULT_TYPE, status: str, page: int) -> None:
    services = _services(context)
    rows_data = await services["content"].list_posts(status, page)
    title = "Content pipeline" if status == "PENDING_APPROVAL" else "Scheduled posts" if status == "SCHEDULED" else "Published posts"
    lines = [f"<b>{title}</b>"]
    rows: list[list[InlineKeyboardButton]] = []
    for post in rows_data:
        label = f"{post.get('title', 'Untitled')[:40]} · {post.get('category', '')}"
        if post.get("scheduled_at"):
            label += " · " + str(post["scheduled_at"])[:16].replace("T", " ")
        rows.append([_button(label[:60], f"mkt:post:{post['id']}")])
    if not rows_data:
        lines.append("No posts in this section.")
    pages = []
    if page > 0:
        pages.append(_button("Previous", f"mkt:list:{status}:{page - 1}"))
    if len(rows_data) == 8:
        pages.append(_button("Next", f"mkt:list:{status}:{page + 1}"))
    if pages:
        rows.append(pages)
    rows.append(_back())
    await _present(update, "\n".join(lines), InlineKeyboardMarkup(rows))


async def _show_post(update: Update, context: ContextTypes.DEFAULT_TYPE, post_id: UUID) -> None:
    services = _services(context)
    post = await services["content"].get_post(post_id)
    if not post:
        await _present(update, "This post no longer exists. Refresh the list from /admin.", InlineKeyboardMarkup([_back()]))
        return
    try:
        structured = StructuredContent.model_validate(post["structured_content"])
        previews = format_content(structured.model_dump(mode="json"), max_length=3000)
    except Exception:
        previews = [escape(str(post.get("rendered_content", ""))[:2500])]
    quality = post.get("quality_review") or {}
    lines = [
        f"<b>{escape(post.get('title', 'Untitled'))}</b>",
        f"Status: {escape(post.get('status', 'UNKNOWN'))} · revision {post.get('current_revision', 1)}",
        f"Category: {escape(post.get('category', ''))} · objective: {escape(post.get('objective', ''))}",
    ]
    if quality.get("blocking_issues"):
        lines.append("<b>Review blocks approval:</b> " + escape("; ".join(quality["blocking_issues"])))
    elif quality.get("warnings"):
        lines.append("Review: " + escape("; ".join(quality["warnings"])))
    body = "\n".join(lines) + "\n\n" + previews[0]
    if len(previews) > 1:
        body += "\n\n<i>Continued in the following message.</i>"
    status = post.get("status")
    rows: list[list[InlineKeyboardButton]] = []
    if status == "PENDING_APPROVAL":
        rows.append([_button("Approve", f"mkt:post_action:{post_id}:approve"), _button("Reject", f"mkt:post_action:{post_id}:reject")])
        rows.append([_button("Request changes", f"mkt:post_action:{post_id}:request"), _button("Regenerate", f"mkt:post_action:{post_id}:regenerate")])
        rows.append([_button("Edit draft", f"mkt:post_action:{post_id}:edit")])
    elif status == "REVISION_REQUESTED" or status == "REJECTED":
        rows.append([_button("Revise with feedback", f"mkt:post_action:{post_id}:revise"), _button("Edit draft", f"mkt:post_action:{post_id}:edit")])
    elif status == "APPROVED":
        rows.append([_button("Schedule", f"mkt:post_action:{post_id}:schedule"), _button("Publish now", f"mkt:post_action:{post_id}:publish")])
        rows.append([_button("Edit draft", f"mkt:post_action:{post_id}:edit")])
    elif status == "SCHEDULED":
        rows.append([_button("Cancel schedule", f"mkt:post_action:{post_id}:cancel")])
    elif status == "RECONCILIATION_REQUIRED":
        rows.append([_button("Confirm published", f"mkt:resolve:{post_id}:CONFIRMED_PUBLISHED")])
        rows.append([_button("Confirm not published", f"mkt:resolve:{post_id}:CONFIRMED_NOT_PUBLISHED")])
        rows.append([_button("Cancel uncertain post", f"mkt:resolve:{post_id}:CANCEL")])
    elif status == "FAILED":
        rows.append([_button("Mark corrected and return to Approved", f"mkt:post_action:{post_id}:recover")])
    rows.append([_button("Revision history", f"mkt:history:{post_id}"), _button("Back to pipeline", "mkt:pipeline:0")])
    await _present(update, body, InlineKeyboardMarkup(rows))
    for continuation in previews[1:]:
        if update.callback_query and update.callback_query.message:
            await update.callback_query.message.reply_text(continuation, parse_mode="HTML", disable_web_page_preview=True)
        elif update.effective_message:
            await update.effective_message.reply_text(continuation, parse_mode="HTML", disable_web_page_preview=True)


async def _post_action(update: Update, context: ContextTypes.DEFAULT_TYPE, post_id: UUID, action: str) -> None:
    services = _services(context)
    admin_id = _admin_id(update)
    post = await services["content"].get_post(post_id)
    if not post:
        await _present(update, "This post no longer exists.", InlineKeyboardMarkup([_back()]))
        return
    status = post.get("status")
    if action == "approve":
        review = post.get("quality_review") or {}
        if review.get("blocked"):
            await _present(update, "Resolve the review issues through an edit or revision before approval.", InlineKeyboardMarkup([[_button("Open draft", f"mkt:post:{post_id}")], _back()]))
            return
        await services["content"].transition(post_id, "PENDING_APPROVAL", "APPROVED", admin_id)
        await _present(update, "Post approved. You can schedule it or publish it now.", InlineKeyboardMarkup([[_button("Open approved post", f"mkt:post:{post_id}")], _back()]))
    elif action == "reject":
        await services["content"].transition(post_id, "PENDING_APPROVAL", "REJECTED", admin_id)
        await _present(update, "Post rejected. You can regenerate or revise it from the post screen.", InlineKeyboardMarkup([[_button("Open post", f"mkt:post:{post_id}")], _back()]))
    elif action in {"request", "revise", "regenerate"}:
        if action == "request":
            await services["content"].transition(post_id, "PENDING_APPROVAL", "REVISION_REQUESTED", admin_id)
        context.user_data["pending_action"] = {"kind": "revision_feedback", "post_id": str(post_id), "regenerate": action == "regenerate"}
        prompt = "Send your revision feedback. The original post purpose will be preserved." if action != "regenerate" else "Send any direction for a fresh alternative, or reply with ‘new angle’ for a clean regeneration."
        await _present(update, prompt, InlineKeyboardMarkup([_back()]), parse_mode=None)
    elif action == "edit":
        if status not in {"PENDING_APPROVAL", "REVISION_REQUESTED", "REJECTED", "APPROVED"}:
            await _present(update, "This post cannot be edited in its current state.", InlineKeyboardMarkup([_back()]))
            return
        context.user_data["pending_action"] = {"kind": "manual_edit", "post_id": str(post_id)}
        await _present(update, "Send the complete replacement post body. The title, category, hook, and call to action will remain; a new revision will be saved for approval.", InlineKeyboardMarkup([_back()]), parse_mode=None)
    elif action in {"schedule", "publish"}:
        if status != "APPROVED":
            await _present(update, "Only approved posts can be scheduled.", InlineKeyboardMarkup([_back()]))
            return
        if action == "publish":
            try:
                await services["content"].schedule(post_id, datetime.now(timezone.utc), admin_id)
                await services["settings"].audit(admin_id, "publish_now_requested", "content_post", str(post_id))
                await _present(update, "Publish Now queued through the persistent worker. It will use the same channel, permission, and duplicate-publication safeguards as a scheduled post.", InlineKeyboardMarkup([[_button("Open scheduled post", f"mkt:post:{post_id}")], _back()]))
            except Exception as exc:
                logger.warning("Unable to queue immediate post", extra={"error_type": type(exc).__name__})
                await _present(update, escape(str(exc)) if isinstance(exc, ValueError) else "The post could not be queued. Check the channel configuration and database.", InlineKeyboardMarkup([_back()]))
        else:
            strategy = await services["settings"].active_strategy()
            timezone_name = (strategy or {}).get("default_timezone") or services["config"].default_timezone
            context.user_data["pending_action"] = {"kind": "schedule_datetime", "post_id": str(post_id), "timezone": timezone_name}
            await _present(update, f"Send the publication time as YYYY-MM-DD HH:MM in {escape(timezone_name)}.", InlineKeyboardMarkup([_back()]))
    elif action == "cancel":
        await services["content"].cancel_schedule(post_id, admin_id)
        await _present(update, "Scheduled post cancelled and returned to Approved.", InlineKeyboardMarkup([[_button("Open post", f"mkt:post:{post_id}")], _back()]))
    elif action == "recover":
        if status != "FAILED":
            await _present(update, "This post is no longer in a failed state.", InlineKeyboardMarkup([_back()]))
            return
        await services["content"].recover_failed_publication(post_id, admin_id)
        await _present(update, "Returned to Approved. Correct the reported channel, permission, or formatting issue before scheduling again.", InlineKeyboardMarkup([[_button("Open approved post", f"mkt:post:{post_id}")], _back()]))


async def _show_calendar(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
    services = _services(context)
    slots = await services["content"].calendar_slots(page)
    rows = []
    for slot in slots:
        label = f"{slot.get('planned_date')} {str(slot.get('planned_time', ''))[:5]} · {slot.get('category')} · {slot.get('status')}"
        rows.append([_button(label[:60], f"mkt:calendar_slot:{slot['id']}")])
    rows.append([_button("Propose next week with AI", "mkt:calendar_propose"), _button("Add a calendar slot", "mkt:calendar_add")])
    nav = []
    if page:
        nav.append(_button("Previous", f"mkt:calendar:{page-1}"))
    if len(slots) == 8:
        nav.append(_button("Next", f"mkt:calendar:{page+1}"))
    if nav:
        rows.append(nav)
    rows.append(_back())
    await _present(update, "<b>Content Calendar</b>\nAI proposals stay inactive until you approve them. Calendar slots never publish content automatically.", InlineKeyboardMarkup(rows))


async def _calendar_slot(update: Update, context: ContextTypes.DEFAULT_TYPE, slot_id: UUID) -> None:
    services = _services(context)
    slot = await services["content"].get_calendar_slot(slot_id)
    if not slot:
        await _present(update, "Calendar slot not found.", InlineKeyboardMarkup([_back()]))
        return
    text = f"<b>{escape(slot.get('topic', 'Untitled topic'))}</b>\n{escape(str(slot.get('planned_date')))} {escape(str(slot.get('planned_time'))[:5])} {escape(slot.get('timezone', ''))}\nCategory: {escape(slot.get('category', ''))} · objective: {escape(slot.get('objective', ''))}\nStatus: {escape(slot.get('status', ''))}"
    rows = []
    if slot.get("status") == "PROPOSED":
        rows.append([_button("Approve slot", f"mkt:calendar_action:{slot_id}:approve")])
    elif slot.get("status") == "APPROVED":
        rows.append([_button("Generate post for this slot", f"mkt:calendar_action:{slot_id}:generate")])
    if slot.get("status") in {"PROPOSED", "APPROVED"}:
        rows.append([_button("Edit slot", f"mkt:calendar_action:{slot_id}:edit")])
        rows.append([_button("Cancel slot", f"mkt:calendar_action:{slot_id}:cancel")])
    rows.append(_back())
    await _present(update, text, InlineKeyboardMarkup(rows))


async def _calendar_action(update: Update, context: ContextTypes.DEFAULT_TYPE, slot_id: UUID, action: str) -> None:
    services = _services(context)
    slot = await services["content"].get_calendar_slot(slot_id)
    if not slot:
        await _present(update, "Calendar slot no longer exists.", InlineKeyboardMarkup([_back()]))
        return
    if action == "approve":
        updated = await services["content"].set_calendar_status(slot_id, "PROPOSED", "APPROVED", _admin_id(update))
        await _present(update, "Calendar slot approved. It will not generate or publish a post until you request it.", InlineKeyboardMarkup([[_button("Open slot", f"mkt:calendar_slot:{slot_id}")], _back()]))
    elif action == "cancel":
        await services["content"].set_calendar_status(slot_id, slot["status"], "CANCELLED", _admin_id(update))
        await _present(update, "Calendar slot cancelled.", InlineKeyboardMarkup([_back()]))
    elif action == "generate":
        await _generate_posts(update, context, slot["category"], 1, slot["topic"], slot)
    elif action == "edit":
        context.user_data["pending_action"] = {
            "kind": "calendar_edit", "slot_id": str(slot_id),
            "timezone": slot.get("timezone") or _services(context)["config"].default_timezone,
        }
        await _present(
            update,
            "Send the updated slot as: YYYY-MM-DD HH:MM | category_key | objective | topic",
            InlineKeyboardMarkup([_back()]), parse_mode=None,
        )


async def _propose_calendar(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _present(update, "Preparing a proposed calendar for next week…", InlineKeyboardMarkup([_back()]))
    try:
        rows = await _services(context)["calendar"].propose_next_week(_admin_id(update))
        if not rows:
            await _present(update, "The model returned no calendar slots. Try again.", InlineKeyboardMarkup([_back()]))
            return
        await _present(update, f"Added {len(rows)} proposed calendar slots. Review each one and approve it before generating any posts.", InlineKeyboardMarkup([[_button("Review calendar", "mkt:calendar:0")], _back()]))
    except Exception as exc:
        logger.warning("Calendar proposal failed", extra={"error_type": type(exc).__name__})
        message = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else "The calendar could not be generated. Check provider configuration and try again."
        await _present(update, escape(message), InlineKeyboardMarkup([_back()]))


async def _show_strategy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    strategy = await _services(context)["settings"].active_strategy()
    if not strategy:
        await _present(update, "No active strategy. Apply the Supabase migration and reopen this page.", InlineKeyboardMarkup([_back()]))
        return
    objectives = strategy.get("marketing_objectives") or []
    services = strategy.get("available_services") or []
    text = (
        "<b>Approved Marketing Strategy</b>\n"
        f"Business: {escape(strategy.get('business_description', ''))}\n"
        f"Audience: {escape(strategy.get('target_audience', ''))}\n"
        f"Market: {escape(strategy.get('geographic_market', ''))}\n"
        f"Voice: {escape(strategy.get('brand_voice', ''))}\n"
        f"Services: {escape(', '.join(services) if isinstance(services, list) else str(services))}\n"
        f"Objectives: {escape(', '.join(objectives) if isinstance(objectives, list) else str(objectives))}\n"
        f"Timezone: {escape(strategy.get('default_timezone', ''))} · frequency: {escape(strategy.get('posting_frequency', ''))}\n"
        f"Promotion limit: {escape(strategy.get('promotional_content_limit', ''))}"
    )
    await _present(update, text, InlineKeyboardMarkup([[_button("Edit strategy settings", "mkt:strategy_edit")], _back()]))


async def _strategy_fields(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rows = [
        [_button("Business description", "mkt:strategy_field:business_description"), _button("Target audience", "mkt:strategy_field:target_audience")],
        [_button("Brand voice", "mkt:strategy_field:brand_voice"), _button("Geographic market", "mkt:strategy_field:geographic_market")],
        [_button("Channel description", "mkt:strategy_field:channel_description"), _button("Timezone", "mkt:strategy_field:default_timezone")],
        [_button("Posting frequency", "mkt:strategy_field:posting_frequency"), _button("Preferred times", "mkt:strategy_field:preferred_posting_times")],
        [_button("Available services", "mkt:strategy_field:available_services"), _button("Marketing objectives", "mkt:strategy_field:marketing_objectives")],
        [_button("Languages", "mkt:strategy_field:language_preferences"), _button("Content categories", "mkt:strategy_field:content_categories")],
        [_button("Approved calls to action", "mkt:strategy_field:approved_ctas"), _button("Contact details", "mkt:strategy_field:approved_contact_details")],
        [_button("Prohibited claims", "mkt:strategy_field:prohibited_claims"), _button("Promotion limit", "mkt:strategy_field:promotional_content_limit")],
        [_button("Content and safety rules", "mkt:strategy_field:content_rules")],
        _back(),
    ]
    await _present(update, "Choose one approved strategy field to edit. Separate list items with semicolons.", InlineKeyboardMarkup(rows))


async def _show_analytics(update: Update, context: ContextTypes.DEFAULT_TYPE, period: str | None = None) -> None:
    if not period:
        rows = [
            [_button("Today's Summary", "mkt:analytics:today"), _button("Weekly Report", "mkt:analytics:weekly")],
            [_button("Monthly Report", "mkt:analytics:monthly")],
            [_button("Content Pipeline Statistics", "mkt:analytics:weekly"), _button("Publishing Reliability", "mkt:analytics:weekly")],
            [_button("AI Usage and Cost", "mkt:analytics:monthly"), _button("Top Content Categories", "mkt:analytics:monthly")],
            _back(),
        ]
        await _present(update, "<b>Analytics and Reports</b>\nReports use recorded database values. Channel views and impressions are not inferred.", InlineKeyboardMarkup(rows))
        return
    strategy = await _services(context)["settings"].active_strategy()
    zone = ZoneInfo((strategy or {}).get("default_timezone") or _services(context)["config"].default_timezone)
    start, end, title = period_range(period, datetime.now(zone))
    report = await _services(context)["analytics"].report(start, end)
    await _present(update, format_analytics_report(title, report), InlineKeyboardMarkup([_back()]))


async def _show_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    config = services["config"]
    active = await services["settings"].active_provider()
    counts = await services["content"].publication_status_counts()
    last_published = await services["content"].latest_published_at()
    worker = services.get("worker")
    scheduler = "Running" if worker and worker.running else "Not running"
    last_poll = worker.last_poll_at.isoformat() if worker and worker.last_poll_at else "not polled yet"
    channel = "Configured" if config.telegram_channel_id.strip() else "Not configured"
    configured = "Configured" if services["registry"].is_configured(active["active_provider"]) else "Not configured"
    try:
        await services["content"].recent_summaries(1)
        database = "Connected"
    except Exception:
        database = "Unavailable"
    lines = [
        "<b>System Status</b>",
        f"Database: {database}",
        f"Active provider: {escape(active['active_provider'])} / <code>{escape(active['active_model_id'])}</code> ({configured})",
        f"Scheduler: {scheduler} · last poll {escape(last_poll)}",
        f"Channel: {channel}",
        f"Last successful publication: {escape(str(last_published or 'none recorded'))}",
        "Jobs: " + ", ".join(f"{escape(key.lower())} {value}" for key, value in sorted(counts.items())) if counts else "Jobs: none recorded",
    ]
    if worker and worker.last_error:
        lines.append(f"Recent worker error: {escape(worker.last_error)}")
    referral_worker = services.get("referral_worker")
    lines.append(f"Referral lifecycle: {'Running' if referral_worker else 'Migration not detected'}")
    if referral_worker and referral_worker.last_error:
        lines.append(f"Recent referral worker error: {escape(referral_worker.last_error)}")
    rows = [[_button("Test Channel Connection", "mkt:test_channel")], [_button("Review uncertain publications", "mkt:reconciliation:0")], [_button("Review failed publications", "mkt:failed:0")], _back()]
    await _present(update, "\n".join(lines), InlineKeyboardMarkup(rows))


async def _test_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    services = _services(context)
    destination = services["config"].telegram_channel_id.strip()
    if not destination:
        await _present(update, "TELEGRAM_CHANNEL_ID is not configured in the runtime environment.", InlineKeyboardMarkup([_back()]))
        return
    try:
        chat = await context.bot.get_chat(destination)
        bot_user = await context.bot.get_me()
        member = await context.bot.get_chat_member(destination, bot_user.id)
        if chat.type != "channel" or member.status not in {"administrator", "creator"} or (member.status == "administrator" and not getattr(member, "can_post_messages", False)):
            raise ValueError("The bot must be an administrator in the channel with permission to post.")
        await services["settings"].audit(_admin_id(update), "telegram_channel_test_succeeded", "telegram_channel", destination)
        await _present(update, f"Channel connection succeeded for <code>{escape(destination)}</code>. The bot is an administrator and can post.", InlineKeyboardMarkup([_back()]))
    except ValueError as exc:
        await _present(update, escape(str(exc)), InlineKeyboardMarkup([_back()]))
    except TelegramError as exc:
        logger.info("Telegram channel connection check failed", extra={"error_type": type(exc).__name__})
        await services["settings"].audit(_admin_id(update), "telegram_channel_test_failed", "telegram_channel", destination, metadata={"error_type": type(exc).__name__})
        await _present(update, "The channel connection check failed. Confirm the channel ID or username and add the bot as an administrator with permission to post.", InlineKeyboardMarkup([_back()]))


async def _show_history(update: Update, context: ContextTypes.DEFAULT_TYPE, post_id: UUID) -> None:
    revisions = await _services(context)["content"].revisions(post_id)
    lines = ["<b>Revision history</b>"]
    for row in revisions:
        reason = escape(str(row.get("revision_reason") or "Initial draft")[:100])
        lines.append(f"Revision {row.get('revision_number')}: {reason} · {escape(str(row.get('created_at', ''))[:16])}")
    if len(lines) == 1:
        lines.append("No revisions were found.")
    await _present(update, "\n".join(lines), InlineKeyboardMarkup([[_button("Back to post", f"mkt:post:{post_id}")], _back()]))


async def _show_reconciliation(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
    posts = await _services(context)["content"].reconciliation_posts(page)
    rows = [[_button(f"{post.get('title', 'Untitled')[:45]} · check channel", f"mkt:post:{post['id']}")] for post in posts]
    if page:
        rows.append([_button("Previous", f"mkt:reconciliation:{page-1}")])
    if len(posts) == 8:
        rows.append([_button("Next", f"mkt:reconciliation:{page+1}")])
    rows.append(_back())
    text = "<b>Publication reconciliation</b>\nCheck the channel manually before choosing an outcome. Uncertain sends are not automatically retried."
    if not posts:
        text += "\nNo jobs need reconciliation."
    await _present(update, text, InlineKeyboardMarkup(rows))


async def _show_failed_posts(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
    posts = await _services(context)["content"].failed_posts(page)
    rows = [[_button(f"{post.get('title', 'Untitled')[:45]} · review failure", f"mkt:post:{post['id']}")] for post in posts]
    if page:
        rows.append([_button("Previous", f"mkt:failed:{page-1}")])
    if len(posts) == 8:
        rows.append([_button("Next", f"mkt:failed:{page+1}")])
    rows.append(_back())
    text = "<b>Failed publications</b>\nRead the failure, fix its cause, then return the post to Approved before scheduling again."
    if not posts:
        text += "\nNo failed posts."
    await _present(update, text, InlineKeyboardMarkup(rows))


async def _handle_customer_dashboard_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    kind = context.user_data.get("customer_dashboard_pending")
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if kind not in {"writing_request", "support_request"} or not message or not user:
        return False
    if not chat or chat.type != "private":
        return False
    text = (message.text or "").strip()
    if not 2 <= len(text) <= 1500:
        await reply_localized(message, "Please send one message between 2 and 1,500 characters, or cancel from the menu.", user.id)
        return True

    config = _services(context)["config"]
    display_name = " ".join((user.full_name or user.first_name or "Telegram user").split())[:100]
    username = f"@{user.username}" if user.username else "not set"
    request_label = "Writing request" if kind == "writing_request" else "Support request"
    notification = f"{request_label}\nFrom: {display_name} ({username})\nTelegram user ID: {user.id}\n\n{text}"
    sent = 0
    for admin_id in config.admin_ids:
        try:
            await context.bot.send_message(chat_id=admin_id, text=notification, disable_web_page_preview=True)
            sent += 1
        except TelegramError as exc:
            logger.info("Customer dashboard request could not be delivered to an administrator", extra={"error_type": type(exc).__name__})
    context.user_data.pop("customer_dashboard_pending", None)
    if sent:
        confirmation = "Your writing request was sent to the team. They will follow up in this chat." if kind == "writing_request" else "Your support question was sent to the team. They will follow up in this chat."
    else:
        confirmation = "The team could not be reached right now. Please try again later from Help & Support."
    await reply_localized(message, confirmation, user.id, reply_markup=_customer_dashboard_keyboard(), disable_web_page_preview=True)
    return True


async def _collect_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    from app.telegram.referral_handlers import handle_pending_referral_text
    from app.crm.telegram import crm_text_input
    from app.wallet.telegram import wallet_text_input
    from app.academic_projects.telegram import project_text_input

    if await wallet_text_input(update, context):
        return
    if await project_text_input(update, context):
        return
    if await _handle_customer_dashboard_input(update, context):
        return
    if await handle_pending_referral_text(update, context):
        return
    if await crm_text_input(update, context):
        return
    if not await require_admin(update, _services(context)["config"].admin_ids):
        return
    action = context.user_data.get("pending_action")
    if not action or not update.effective_message:
        return
    value = (update.effective_message.text or "").strip()
    kind = action.get("kind")
    admin_id = _admin_id(update)
    services = _services(context)
    try:
        if kind == "generate_topic":
            if len(value) < 2 or len(value) > 300:
                await update.effective_message.reply_text("Enter a topic between 2 and 300 characters.")
                return
            context.user_data.pop("pending_action", None)
            await _generate_posts(update, context, action["category"], int(action["alternatives"]), value)
        elif kind == "revision_feedback":
            if action.get("regenerate") and value.casefold() in {"new angle", "regenerate", "skip"}:
                value = "Create a fresh alternative using a substantially different hook, structure, and examples while preserving the original purpose."
            if len(value) < 2 or len(value) > 2000:
                await update.effective_message.reply_text("Enter revision feedback between 2 and 2,000 characters.")
                return
            context.user_data.pop("pending_action", None)
            post = await services["content"].get_post(UUID(action["post_id"]))
            if not post:
                await update.effective_message.reply_text("The post no longer exists.")
                return
            await update.effective_message.reply_text("Revising the draft…")
            revised = await services["generator"].revise(post, value, admin_id)
            await _show_post(update, context, UUID(revised["id"]))
        elif kind == "manual_edit":
            if len(value) < 20 or len(value) > 12000:
                await update.effective_message.reply_text("The replacement body must be between 20 and 12,000 characters.")
                return
            context.user_data.pop("pending_action", None)
            post = await services["content"].get_post(UUID(action["post_id"]))
            if not post:
                await update.effective_message.reply_text("The post no longer exists.")
                return
            content = StructuredContent.model_validate(post["structured_content"])
            revised = content.model_copy(update={"body": value})
            strategy = await services["settings"].active_strategy() or {}
            review = ContentReviewer().review(revised, strategy, await services["content"].recent_summaries())
            updated = await services["content"].save_revision(
                UUID(post["id"]), revised.model_dump(mode="json"),
                "\n\n---\n\n".join(format_content(revised.model_dump(mode="json"))),
                "Administrator manual edit", post.get("provider_key") or "gemini", post.get("model_id") or "manual",
                admin_id, review,
            )
            await services["settings"].audit(admin_id, "content_manually_edited", "content_post", post["id"])
            await _show_post(update, context, UUID(updated["id"]))
        elif kind == "schedule_datetime":
            try:
                scheduled = datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(action["timezone"]))
            except ValueError:
                await update.effective_message.reply_text("Use exactly YYYY-MM-DD HH:MM in the strategy timezone.")
                return
            if scheduled <= datetime.now(timezone.utc):
                await update.effective_message.reply_text("Choose a future time.")
                return
            context.user_data.pop("pending_action", None)
            await services["content"].schedule(UUID(action["post_id"]), scheduled, admin_id)
            await update.effective_message.reply_text("Post scheduled. The database-backed worker will publish it at that time.")
        elif kind == "strategy_field":
            field = action["field"]
            if not 1 <= len(value) <= 2000:
                await update.effective_message.reply_text("Enter a value between 1 and 2,000 characters.")
                return
            if field in {"default_timezone"}:
                ZoneInfo(value)
            if field in {"available_services", "approved_ctas", "prohibited_claims", "marketing_objectives", "language_preferences", "content_categories", "approved_contact_details", "preferred_posting_times"}:
                value_to_save: Any = [item.strip() for item in value.split(";") if item.strip()]
            elif field == "content_rules":
                value_to_save = json.loads(value)
                if not isinstance(value_to_save, dict):
                    raise ValueError("Content and safety rules must be a JSON object.")
            else:
                value_to_save = value
            await services["settings"].update_strategy_field(field, value_to_save, admin_id)
            context.user_data.pop("pending_action", None)
            await update.effective_message.reply_text("Approved strategy updated.")
            await _show_strategy(update, context)
        elif kind == "calendar_topic":
            if not 2 <= len(value) <= 300:
                await update.effective_message.reply_text("Enter a topic between 2 and 300 characters.")
                return
            action["topic"] = value
            action["kind"] = "calendar_datetime"
            context.user_data["pending_action"] = action
            strategy = await services["settings"].active_strategy()
            zone = (strategy or {}).get("default_timezone") or services["config"].default_timezone
            action["timezone"] = zone
            await update.effective_message.reply_text(f"Now send YYYY-MM-DD HH:MM in {zone}.")
        elif kind == "calendar_datetime":
            try:
                planned = datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(action["timezone"]))
            except ValueError:
                await update.effective_message.reply_text("Use YYYY-MM-DD HH:MM in the strategy timezone.")
                return
            if planned <= datetime.now(ZoneInfo(action["timezone"])):
                await update.effective_message.reply_text("Choose a future calendar slot.")
                return
            strategy = await services["settings"].active_strategy()
            await services["content"].add_calendar_slot(
                planned, action["timezone"], "educational_tips", "educate and build trust",
                action["topic"], admin_id, (strategy or {}).get("id"),
            )
            context.user_data.pop("pending_action", None)
            await update.effective_message.reply_text("Calendar slot added as approved. Generating a post remains a separate action.")
        elif kind == "calendar_edit":
            parts = [part.strip() for part in value.split("|", 3)]
            if len(parts) != 4:
                await update.effective_message.reply_text("Use YYYY-MM-DD HH:MM | category_key | objective | topic.")
                return
            try:
                planned = datetime.strptime(parts[0], "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(action["timezone"]))
            except ValueError:
                await update.effective_message.reply_text("Use a valid date and time as YYYY-MM-DD HH:MM.")
                return
            if planned <= datetime.now(ZoneInfo(action["timezone"])):
                await update.effective_message.reply_text("Choose a future calendar slot.")
                return
            if parts[1] not in CATEGORIES or not parts[2] or not parts[3] or len(parts[3]) > 300:
                await update.effective_message.reply_text("Use an available category key and provide an objective and a topic under 300 characters.")
                return
            saved = await services["content"].update_calendar_slot(
                UUID(action["slot_id"]), planned, action["timezone"], parts[1], parts[2], parts[3], admin_id,
            )
            if not saved:
                await update.effective_message.reply_text("The calendar slot changed state and could not be edited.")
                return
            context.user_data.pop("pending_action", None)
            await update.effective_message.reply_text("Calendar slot updated.")
            await _calendar_slot(update, context, UUID(action["slot_id"]))
        else:
            context.user_data.pop("pending_action", None)
    except Exception as exc:
        logger.warning("Administrator text action failed", extra={"action": kind, "error_type": type(exc).__name__})
        if isinstance(exc, (ValueError, RuntimeError)):
            await update.effective_message.reply_text(str(exc))
        else:
            await update.effective_message.reply_text("The requested change could not be saved. Check the system status and try again.")


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config = _services(context)["config"]
    if not await require_admin(update, config.admin_ids):
        return
    query = update.callback_query
    if not query:
        return
    await query.answer()
    context.user_data.pop("pending_action", None)
    data = query.data or ""
    try:
        if data == "mkt:main":
            context.user_data.pop("pending_action", None)
            await _present(update, "Admin Dashboard\nChoose a section.", _main_keyboard(), parse_mode=None)
        elif data == "mkt:manager":
            strategy = await _services(context)["settings"].active_strategy()
            await _present(update, f"<b>AI Marketing Manager</b>\nStrategy: {escape((strategy or {}).get('name', 'not configured'))}\nThe bot generates structured drafts for administrator review. Publishing requires approval and a persistent schedule.", InlineKeyboardMarkup([[_button("Generate New Post", "mkt:generate")], _back()]))
        elif data == "mkt:provider":
            await _show_provider_settings(update, context)
        elif data.startswith("mkt:provider:"):
            await _show_models(update, context, data.split(":", 2)[2])
        elif data.startswith("mkt:model:"):
            _, _, provider_key, model_id = data.split(":", 3)
            if provider_key not in PROVIDERS or not _services(context)["registry"].is_configured(provider_key):
                await _present(update, f"Configure {provider_key.upper()}_API_KEY before selecting this provider.", InlineKeyboardMarkup([_back()]))
                return
            model = await _services(context)["settings"].model(provider_key, model_id)
            if not model or model.get("availability_status") != "AVAILABLE":
                await _present(update, "That model is not enabled for content generation. Choose an available catalog entry.", InlineKeyboardMarkup([_back()]))
                return
            try:
                _services(context)["registry"].validate_model(provider_key, model)
            except ValueError as exc:
                await _present(update, escape(str(exc)), InlineKeyboardMarkup([_back()]))
                return
            await _services(context)["settings"].set_active_provider(provider_key, model_id, model["display_name"], _admin_id(update))
            await _present(update, f"Active AI model set to {escape(PROVIDERS[provider_key])} / {escape(model['display_name'])} (<code>{escape(model_id)}</code>). The API connection has not been tested.", InlineKeyboardMarkup([[_button("Test Current Configuration", "mkt:test")], _back()]))
        elif data == "mkt:test":
            await _test_provider(update, context)
        elif data == "mkt:view":
            await _view_provider(update, context)
        elif data == "mkt:generate":
            await _generate_menu(update, context)
        elif data.startswith("mkt:category:"):
            await _category_menu(update, context, data.split(":", 2)[2])
        elif data.startswith("mkt:topic:"):
            _, _, category, alternatives = data.split(":", 3)
            await _begin_generation(update, context, category, int(alternatives), None)
        elif data.startswith("mkt:ai_topic:"):
            _, _, category, alternatives = data.split(":", 3)
            await _generate_posts(update, context, category, int(alternatives), None)
        elif data == "mkt:pipeline:0":
            await _show_posts(update, context, "PENDING_APPROVAL", 0)
        elif data.startswith("mkt:list:"):
            _, _, status, page = data.split(":", 3)
            await _show_posts(update, context, status, int(page))
        elif data.startswith("mkt:post:"):
            await _show_post(update, context, UUID(data.split(":", 2)[2]))
        elif data.startswith("mkt:post_action:"):
            _, _, post_id, action = data.split(":", 3)
            await _post_action(update, context, UUID(post_id), action)
        elif data.startswith("mkt:history:"):
            await _show_history(update, context, UUID(data.split(":", 2)[2]))
        elif data.startswith("mkt:reconciliation:"):
            await _show_reconciliation(update, context, int(data.split(":", 2)[2]))
        elif data.startswith("mkt:failed:"):
            await _show_failed_posts(update, context, int(data.split(":", 2)[2]))
        elif data.startswith("mkt:resolve:"):
            _, _, post_id, resolution = data.split(":", 3)
            if resolution not in {"CONFIRMED_PUBLISHED", "CONFIRMED_NOT_PUBLISHED", "CANCEL"}:
                raise ValueError("invalid reconciliation action")
            await _services(context)["content"].resolve_reconciliation(UUID(post_id), resolution, _admin_id(update))
            if resolution == "CONFIRMED_PUBLISHED":
                message = "Marked published after your channel check. The Telegram message ID could not be recovered."
            elif resolution == "CONFIRMED_NOT_PUBLISHED":
                message = "Cleared for rescheduling. Open the approved post and choose a new publication time."
            else:
                message = "Uncertain post cancelled."
            await _present(update, message, InlineKeyboardMarkup([[_button("Review reconciliation", "mkt:reconciliation:0")], _back()]))
        elif data.startswith("mkt:calendar:"):
            await _show_calendar(update, context, int(data.split(":", 2)[2]))
        elif data.startswith("mkt:calendar_slot:"):
            await _calendar_slot(update, context, UUID(data.split(":", 2)[2]))
        elif data.startswith("mkt:calendar_action:"):
            _, _, slot_id, action = data.split(":", 3)
            await _calendar_action(update, context, UUID(slot_id), action)
        elif data == "mkt:calendar_propose":
            await _propose_calendar(update, context)
        elif data == "mkt:calendar_add":
            context.user_data["pending_action"] = {"kind": "calendar_topic"}
            await _present(update, "Send the topic for the new calendar slot.", InlineKeyboardMarkup([_back()]), parse_mode=None)
        elif data.startswith("mkt:scheduled:"):
            await _show_posts(update, context, "SCHEDULED", int(data.split(":", 2)[2]))
        elif data.startswith("mkt:published:"):
            await _show_posts(update, context, "PUBLISHED", int(data.split(":", 2)[2]))
        elif data == "mkt:strategy":
            await _show_strategy(update, context)
        elif data == "mkt:strategy_edit":
            await _strategy_fields(update, context)
        elif data.startswith("mkt:strategy_field:"):
            field = data.split(":", 2)[2]
            context.user_data["pending_action"] = {"kind": "strategy_field", "field": field}
            prompt = "Enter a timezone such as Africa/Addis_Ababa." if field == "default_timezone" else "Send the new value. For lists, separate entries with semicolons. For content and safety rules, send a JSON object."
            await _present(update, prompt, InlineKeyboardMarkup([_back()]), parse_mode=None)
        elif data == "mkt:analytics":
            await _show_analytics(update, context)
        elif data.startswith("mkt:analytics:"):
            await _show_analytics(update, context, data.split(":", 2)[2])
        elif data == "mkt:status":
            await _show_status(update, context)
        elif data == "mkt:test_channel":
            await _test_channel(update, context)
        else:
            await _present(update, "This menu action expired or is invalid. Reopen /admin.", _main_keyboard())
    except (ValueError, KeyError) as exc:
        logger.info("Invalid or expired administrator callback", extra={"error_type": type(exc).__name__})
        await _present(update, "This menu action expired or is invalid. Reopen /admin.", _main_keyboard())
    except Exception as exc:
        logger.exception("Administrator callback failed", extra={"callback_prefix": data.split(":", 2)[0:2]})
        await _present(update, "That action could not be completed. Check System Status and try again.", InlineKeyboardMarkup([_back()]))


def register_handlers(application: Application) -> None:
    application.add_handler(TypeHandler(Update, load_user_language), group=-2)
    application.add_handler(TypeHandler(Update, required_channel_gate), group=-1)
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("admin", admin_command))
    application.add_handler(CommandHandler("health", health_command))
    application.add_handler(CallbackQueryHandler(channel_admin_callback, pattern=r"^channel:"))
    application.add_handler(CallbackQueryHandler(user_dashboard_callback, pattern=r"^user:"))
    application.add_handler(CallbackQueryHandler(callback_handler, pattern=r"^mkt:"))
    from app.telegram.referral_handlers import register_referral_handlers
    from app.crm.telegram import register_crm_handlers
    from app.wallet.telegram import register_wallet_handlers
    from app.academic_projects.telegram import register_academic_project_handlers

    register_referral_handlers(application)
    register_crm_handlers(application)
    register_wallet_handlers(application)
    register_academic_project_handlers(application)
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, _collect_input))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, channel_admin_text), group=1)

