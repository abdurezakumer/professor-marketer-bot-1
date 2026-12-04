from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from app.i18n import reply_localized, set_cached_language, translate, translate_markup
from app.crm.repository import CRMRepository
from app.crm.recommendations import generate_crm_recommendations
from app.security import require_admin

logger = logging.getLogger(__name__)


def _services(context: ContextTypes.DEFAULT_TYPE) -> dict[str, Any]:
    return context.application.bot_data["services"]


def _crm(context: ContextTypes.DEFAULT_TYPE) -> CRMRepository:
    return _services(context)["crm"]


def _button(label: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=data)


def _local_time(value: Any, timezone_name: str) -> str:
    if not value:
        return "n/a"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        zone = ZoneInfo(timezone_name)
        return parsed.astimezone(zone).strftime("%Y-%m-%d %H:%M %Z")
    except (ValueError, TypeError):
        return str(value)[:16]


async def _business_timezone(context: ContextTypes.DEFAULT_TYPE) -> str:
    controls = await _crm(context).followup_controls() or {}
    return str(controls.get("timezone") or _services(context)["config"].default_timezone)


async def _show(update: Update, text: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
    user_id = update.effective_user.id if update.effective_user else None
    text = translate(text, user_id)
    keyboard = translate_markup(keyboard, user_id)
    query = update.callback_query
    if query:
        await query.edit_message_text(text, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True)
    elif update.effective_message:
        await update.effective_message.reply_text(text, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True)


def _prefs_keyboard(preferences: dict[str, Any], language_code: str = "en") -> InlineKeyboardMarkup:
    marketing = bool(preferences.get("marketing_messages_enabled", False))
    feedback = bool(preferences.get("feedback_requests_enabled", True))
    return InlineKeyboardMarkup([
        [_button(f"Promotional messages: {'On' if marketing else 'Off'}", f"crm:setpref:MARKETING:{int(not marketing)}")],
        [_button(f"Feedback requests: {'On' if feedback else 'Off'}", f"crm:setpref:FEEDBACK:{int(not feedback)}")],
        [_button(f"Language: {'Amharic' if language_code == 'am' else 'English'}", "crm:language")],
        [_button("Main Dashboard", "user:main")],
    ])


async def customer_preferences_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or not update.effective_message:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_localized(update.effective_message, "For privacy, manage message preferences in a private chat with this bot.", user.id)
        return
    prefs = await _crm(context).preferences(user.id)
    language_code = await _crm(context).language(user.id)
    message = "<b>Message preferences</b>\nOrder and delivery updates are transactional. Promotional messages are optional and off by default. You can also stop feedback requests."
    await update.effective_message.reply_text(
        translate(message, user.id),
        reply_markup=translate_markup(_prefs_keyboard(prefs, language_code), user.id), parse_mode="HTML",
    )


def _admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [_button("Customer overview", "crma:analytics"), _button("Search customers", "crma:search")],
        [_button("New leads", "crma:customers:NEW_LEAD:0"), _button("Active customers", "crma:customers:ACTIVE_CUSTOMER:0")],
        [_button("Repeat customers", "crma:customers:REPEAT_CUSTOMER:0"), _button("Inactive customers", "crma:customers:INACTIVE_CUSTOMER:0")],
        [_button("Register order", "crma:create_order"), _button("Open complaints", "crma:complaints:OPEN:0")],
        [_button("Feedback", "crma:feedback:0"), _button("Academic outcomes", "crma:outcomes:0")],
        [_button("Follow-up queue", "crma:queue:ALL:0"), _button("Follow-up settings", "crma:settings")],
        [_button("Back to /admin", "mkt:main")],
    ])


async def crm_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, _services(context)["config"].admin_ids):
        return
    context.user_data.pop("crm_pending", None)
    context.user_data.pop("pending_action", None)
    await _show(update, "<b>CRM &amp; Customers</b>\nCustomer and order records are private to administrators.", _admin_keyboard())


async def _customers(update: Update, context: ContextTypes.DEFAULT_TYPE, lifecycle: str | None, page: int, query: str | None = None) -> None:
    rows, count = await _crm(context).search_customers(query=query, lifecycle=lifecycle, page=page, page_size=8)
    buttons = []
    for row in rows:
        name = str(row.get("display_name") or "Customer")[:28]
        buttons.append([_button(f"{name} · {row.get('lifecycle_status', 'NEW_LEAD')}", f"crma:customer:{row['id']}")])
    if page:
        buttons.append([_button("Previous", f"crma:customers:{lifecycle or 'ALL'}:{page-1}")])
    if (page + 1) * 8 < count:
        buttons.append([_button("Next", f"crma:customers:{lifecycle or 'ALL'}:{page+1}")])
    buttons.append([_button("CRM menu", "crma:home")])
    text = f"<b>Customers</b> · {count} matching\nPage {page + 1}"
    if not rows:
        text += "\nNo customer records match. Customers are added when they use /start."
    await _show(update, text, InlineKeyboardMarkup(buttons))


async def _customer(update: Update, context: ContextTypes.DEFAULT_TYPE, customer_id: str) -> None:
    row = await _crm(context).customer_details(customer_id)
    if not row:
        await _show(update, "Customer record not found.", InlineKeyboardMarkup([[_button("CRM menu", "crma:home")]]))
        return
    name = escape(str(row.get("display_name") or "Customer"))
    timezone_name = await _business_timezone(context)
    username = row.get("telegram_username")
    orders = row.get("orders") or []
    lines = [
        f"<b>{name}</b> · <code>{row.get('telegram_user_id')}</code>",
        f"@{escape(str(username))}" if username else "No Telegram username",
        f"Lifecycle: {escape(str(row.get('lifecycle_status')))} · Orders: {row.get('submitted_order_count', 0)} submitted / {row.get('completed_order_count', 0)} delivered",
        f"Source: {escape(str(row.get('acquisition_source')))} · Last interaction: {escape(_local_time(row.get('last_interaction_at'), timezone_name))}",
        f"Feedback: {escape(str(row.get('feedback_status')))} · Referral campaign: {escape(str(row.get('referral_campaign_id') or 'none'))}",
        "", "<b>Order history</b>",
    ]
    buttons: list[list[InlineKeyboardButton]] = []
    for order in orders[:8]:
        buttons.append([_button(f"{str(order.get('service_category'))[:16]} · {order.get('status')}", f"crma:order:{order['id']}")])
    if not orders:
        lines.append("No orders are registered.")
    for feedback in row.get("feedback", [])[:3]:
        lines.append(f"Feedback: {escape(str(feedback.get('feedback_type')))} · rating {feedback.get('rating') or 'n/a'}")
    for outcome in row.get("outcomes", [])[:3]:
        value = f"{outcome.get('grade_value')} ({outcome.get('grade_format')})" if outcome.get("grade_value") else outcome.get("outcome_status")
        lines.append(f"Reported academic outcome: {escape(str(value))}")
    for complaint in row.get("complaints", [])[:3]:
        lines.append(f"Complaint {escape(str(complaint.get('status')))}: {escape(str(complaint.get('description', ''))[:180])}")
    prefs = row.get("preferences") or {}
    lines.append(f"Preferences · promo: {'on' if prefs.get('marketing_messages_enabled') else 'off'} · feedback: {'on' if prefs.get('feedback_requests_enabled', True) else 'off'}")
    if row.get("admin_notes"):
        lines.append(f"Internal note: {escape(str(row['admin_notes'])[:300])}")
    buttons.append([_button("Register order", "crma:create_order")])
    excluded = row.get("lifecycle_status") == "DO_NOT_CONTACT"
    buttons.append([_button("Remove contact exclusion" if excluded else "Exclude optional messages", f"crma:exclude:{customer_id}:{int(not excluded)}")])
    buttons.append([_button("Customer list", "crma:customers:ALL:0"), _button("CRM menu", "crma:home")])
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _order(update: Update, context: ContextTypes.DEFAULT_TYPE, order_id: str) -> None:
    from app.database.client import result_one
    order = result_one(await _services(context)["db"].execute(
        _services(context)["db"].client.table("crm_orders").select("*").eq("id", order_id).limit(1)
    ))
    if not order:
        await _show(update, "Order not found.", InlineKeyboardMarkup([[_button("CRM menu", "crma:home")]]))
        return
    status = str(order.get("status"))
    timezone_name = await _business_timezone(context)
    choices = {
        "SUBMITTED": ["RECEIVED_BY_ADMIN", "CANCELLED"],
        "RECEIVED_BY_ADMIN": ["IN_PROGRESS", "WAITING_FOR_CUSTOMER", "CANCELLED"],
        "IN_PROGRESS": ["WAITING_FOR_CUSTOMER", "READY_FOR_DELIVERY", "CANCELLED"],
        "WAITING_FOR_CUSTOMER": ["IN_PROGRESS", "READY_FOR_DELIVERY", "CANCELLED"],
        "READY_FOR_DELIVERY": ["DELIVERED", "IN_PROGRESS", "CANCELLED"],
    }.get(status, [])
    labels = {"RECEIVED_BY_ADMIN": "Received", "IN_PROGRESS": "In progress", "WAITING_FOR_CUSTOMER": "Waiting on customer", "READY_FOR_DELIVERY": "Ready for delivery", "DELIVERED": "Confirm delivery", "CANCELLED": "Cancel"}
    codes = {"RECEIVED_BY_ADMIN": "r", "IN_PROGRESS": "p", "WAITING_FOR_CUSTOMER": "w", "READY_FOR_DELIVERY": "d", "DELIVERED": "x", "CANCELLED": "c"}
    buttons = [[_button(labels.get(value, value), f"crma:orderstatus:{order_id}:{codes[value]}")] for value in choices]
    buttons.append([_button("Customer profile", f"crma:customer:{order['customer_id']}")])
    text = (f"<b>Order</b> <code>{order_id[:8]}</code>\nService: {escape(str(order.get('service_category')))}\n"
            f"Status: {escape(status)}\nSubmitted: {escape(_local_time(order.get('submitted_at'), timezone_name))}\n"
            "Changing status to Delivered explicitly confirms delivery and schedules follow-ups. No payment status is recorded here.")
    await _show(update, text, InlineKeyboardMarkup(buttons))


async def _queue(update: Update, context: ContextTypes.DEFAULT_TYPE, status: str, page: int) -> None:
    rows = await _crm(context).followup_queue(status=None if status == "ALL" else status, page=page)
    timezone_name = await _business_timezone(context)
    buttons = []
    lines = [f"<b>Follow-up queue · {escape(status.title())}</b>"]
    for row in rows:
        lines.append(f"{escape(str(row.get('follow_up_type')))} · {escape(str(row.get('status')))} · {escape(_local_time(row.get('scheduled_at'), timezone_name))} · attempts {row.get('attempt_count')}")
        if row.get("status") == "SCHEDULED":
            buttons.append([_button(f"Cancel {str(row.get('follow_up_type'))[:24]}", f"crma:cancel:{row['id']}" )])
    if not rows:
        lines.append("No scheduled follow-ups.")
    if len(rows) == 8:
        buttons.append([_button("Next page", f"crma:queue:{status}:{page+1}")])
    buttons.append([_button("All", "crma:queue:ALL:0"), _button("Scheduled", "crma:queue:SCHEDULED:0")])
    buttons.append([_button("Failed", "crma:queue:FAILED:0"), _button("Uncertain", "crma:queue:RECONCILIATION:0")])
    buttons.append([_button("Sent", "crma:queue:SENT:0"), _button("CRM menu", "crma:home")])
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _complaints(update: Update, context: ContextTypes.DEFAULT_TYPE, status: str, page: int = 0) -> None:
    rows = await _crm(context).complaints(status=status if status != "ALL" else None, page=page)
    buttons = []
    lines = [f"<b>{escape(status.title())} complaints</b>"]
    for row in rows:
        lines.append(f"<code>{str(row['id'])[:8]}</code> · customer <code>{str(row['customer_id'])[:8]}</code> · {escape(str(row.get('description',''))[:240])}")
        if row.get("status") == "OPEN":
            buttons.append([_button(f"Review {str(row['id'])[:8]}", f"crma:complaint:{row['id']}:UNDER_REVIEW")])
        elif row.get("status") == "UNDER_REVIEW":
            buttons.append([_button(f"Resolve {str(row['id'])[:8]}", f"crma:resolve:{row['id']}")])
        elif row.get("status") == "RESOLVED":
            buttons.append([_button(f"Close {str(row['id'])[:8]}", f"crma:complaint:{row['id']}:CLOSED")])
    if not rows:
        lines.append("No complaints in this view.")
    if len(rows) == 8:
        buttons.append([_button("Next page", f"crma:complaints:{status}:{page+1}")])
    buttons.append([_button("Open", "crma:complaints:OPEN:0"), _button("Under review", "crma:complaints:UNDER_REVIEW:0")])
    buttons.append([_button("Resolved", "crma:complaints:RESOLVED:0"), _button("Closed", "crma:complaints:CLOSED:0")])
    buttons.append([_button("CRM menu", "crma:home")])
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    crm = _crm(context)
    settings = await crm.followup_settings()
    controls = await crm.followup_controls() or {}
    buttons = []
    lines = ["<b>Follow-up settings</b>", f"Scheduler: {'paused' if controls.get('paused') else 'running'} · timezone {escape(str(controls.get('timezone','Africa/Addis_Ababa')))}",
             f"Allowed hours: {controls.get('allowed_start_hour',8):02}:00–{controls.get('allowed_end_hour',21):02}:00 local · daily cap {controls.get('max_daily_messages',200)}"]
    for row in settings:
        typ = str(row.get("follow_up_type"))
        delay = int(row.get("delay_seconds", 0))
        human_delay = f"{delay // 86400}d {delay % 86400 // 3600}h"
        lines.append(f"{escape(typ)}: {'on' if row.get('enabled') else 'off'} · delay {human_delay}")
        buttons.append([_button(f"Toggle {typ}", f"crma:setting:{typ}:toggle"),
                        _button(f"Delay −1h", f"crma:setting:{typ}:minus"),
                        _button("+1h", f"crma:setting:{typ}:plus")])
    buttons.append([_button("Pause all" if not controls.get("paused") else "Resume all", f"crma:pause:{int(not controls.get('paused',False))}")])
    buttons.append([_button("CRM menu", "crma:home")])
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _analytics(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    now = datetime.now(timezone.utc)
    report = await _crm(context).analytics(now - timedelta(days=30), now)
    c = report.get("customers", {})
    o = report.get("orders", {})
    s = report.get("satisfaction", {})
    a = report.get("outcomes", {})
    f = report.get("followups", {})
    r = report.get("referrals", {})
    average = s.get("average") if s.get("average") is not None else "unavailable (no responses)"
    delivered = int(s.get("delivered_orders", 0))
    feedback_rate = s.get("feedback_rate_percent")
    feedback_rate_text = f"{feedback_rate}% ({s.get('responses',0)} responses / {delivered} delivered orders)" if feedback_rate is not None else f"unavailable (0 delivered orders; n={s.get('responses',0)} responses)"
    complaints_n = int(s.get("complaints_in_period", 0))
    resolved_n = int(s.get("resolved_complaints_in_period", 0))
    resolution_rate = f"{100 * resolved_n / complaints_n:.1f}% ({resolved_n}/{complaints_n})" if complaints_n else "unavailable (0 complaints in period)"
    lines = ["<b>CRM analytics · past 30 days</b>",
        f"Customers: {c.get('total',0)} total · {c.get('new',0)} new in period · {c.get('with_orders',0)} with orders · {c.get('repeat',0)} repeat",
        f"Acquisition sources: {escape(str(c.get('by_source',{})))} · tagged marketing posts: {escape(str(c.get('by_content_post',{})))}",
        f"Orders in period: {o.get('total',0)} · delivered {o.get('delivered',0)} · cancelled {o.get('cancelled',0)}",
        f"Workflow orders by source (not payment evidence): {escape(str(o.get('by_acquisition_source',{})))} · tagged posts {escape(str(o.get('by_content_post',{})))}",
        f"Satisfaction: {s.get('responses',0)} responses · average {average} / 5 · response rate {feedback_rate_text} · distribution {escape(str(s.get('distribution',{})))}",
        f"Complaints: {s.get('open_complaints',0)} open · resolution rate {resolution_rate} · average resolution {s.get('average_resolution_hours') if s.get('average_resolution_hours') is not None else 'unavailable'} hours",
        f"Academic reports: {a.get('responses',0)} · grade formats {escape(str(a.get('by_format',{})))}",
        f"Follow-ups in period: {f.get('scheduled',0)} scheduled · {f.get('sent',0)} sent · {f.get('failed',0)} failed/uncertain · response counts {escape(str(f.get('responses_by_type',{})))}",
        f"Referrals: {r.get('attributed',0)} attributed · {r.get('referred_customers_with_orders',0)} referred customers with workflow orders · {r.get('referred_customers_with_repeat_deliveries',0)} with repeat deliveries · {r.get('verified_qualified',0)} verified qualifying referrals · {r.get('verified_rewards',0)} issued/available rewards",
        "Counts use recorded database rows. Missing feedback is not counted as a negative rating; reported results are voluntary."]
    await _show(update, "\n".join(lines), InlineKeyboardMarkup([
        [_button("Generate AI marketing hypotheses", "crma:ai")],
        [_button("CRM menu", "crma:home")],
    ]))


async def _simple_rows(update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str, page: int) -> None:
    crm = _crm(context)
    if kind == "feedback":
        rows = await crm.list_feedback(page)
        title = "Feedback"
        format_row = lambda x: f"{x.get('feedback_type')} · rating {x.get('rating') or 'n/a'} · {escape(str(x.get('response_text') or '')[:160])}"
    else:
        rows = await crm.list_outcomes(page)
        title = "Reported academic outcomes"
        format_row = lambda x: f"{x.get('outcome_status')} · {x.get('grade_value') or 'no grade shared'} {x.get('grade_format') or ''} · {escape(str(x.get('reported_instructor_feedback') or '')[:120])}"
    lines = [f"<b>{title}</b>"]
    for row in rows:
        lines.append(f"customer <code>{str(row.get('customer_id'))[:8]}</code> · order <code>{str(row.get('order_id'))[:8]}</code> · {format_row(row)}")
    if not rows:
        lines.append("No records.")
    buttons = [[_button("Next page", f"crma:{kind}:{page+1}")]] if len(rows) == 8 else []
    buttons.append([_button("CRM menu", "crma:home")])
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, _services(context)["config"].admin_ids):
        return
    query = update.callback_query
    if not query:
        return
    await query.answer()
    context.user_data.pop("pending_action", None)
    context.user_data.pop("crm_pending", None)
    data = query.data or ""
    crm = _crm(context)
    admin_id = int(update.effective_user.id)
    try:
        if data == "crma:home":
            await _show(update, "<b>CRM &amp; Customers</b>", _admin_keyboard())
        elif data == "crma:analytics":
            await _analytics(update, context)
        elif data == "crma:ai":
            now = datetime.now(timezone.utc)
            metrics = await crm.analytics(now - timedelta(days=30), now)
            report = await generate_crm_recommendations(
                config=_services(context)["config"], settings_repository=_services(context)["settings"],
                registry=_services(context)["registry"], metrics=metrics,
                usage_logger=_services(context)["generator"]._log_usage,
            )
            lines = ["<b>AI marketing hypotheses · aggregated CRM data</b>",
                     "Recommendations are internal ideas. No promotional message was generated or sent."]
            if int((metrics.get("satisfaction") or {}).get("responses", 0)) < 10:
                lines.append("Small feedback sample; satisfaction ideas are preliminary.")
            lines.extend(["", "<b>Actions</b>"])
            lines.extend(f"• {escape(item.area.title())}: {escape(item.action)} · measure: {escape(item.measure)}" for item in report.recommendations)
            lines.extend(["", "<b>Content topics</b>"])
            lines.extend(f"• {escape(topic)}" for topic in report.content_topics)
            lines.extend(["", "<b>Experiments</b>"])
            lines.extend(f"• {escape(item)}" for item in report.experiments)
            lines.extend(["", "Any promotional post still needs to go through the existing Phase 1 draft review and approval flow."])
            await _show(update, "\n".join(lines), InlineKeyboardMarkup([[_button("CRM analytics", "crma:analytics")], [_button("CRM menu", "crma:home")]]))
        elif data == "crma:search":
            context.user_data["crm_pending"] = {"kind": "admin_search"}
            await _show(update, "Send a customer name, Telegram username, or exact Telegram user ID.")
        elif data.startswith("crma:customers:"):
            _, _, lifecycle, page = data.split(":", 3)
            await _customers(update, context, None if lifecycle == "ALL" else lifecycle, int(page))
        elif data.startswith("crma:customer:"):
            await _customer(update, context, data.split(":", 2)[2])
        elif data.startswith("crma:exclude:"):
            _, _, customer_id, value = data.split(":", 3)
            await crm.set_customer_exclusion(customer_id, value == "1", admin_id)
            await _customer(update, context, customer_id)
        elif data == "crma:create_order":
            context.user_data["crm_pending"] = {"kind": "admin_create_order"}
            await _show(update, "Send <code>Telegram user ID | service category | short description</code>. The customer must have used /start. This records workflow only; it does not record payment.")
        elif data.startswith("crma:order:"):
            await _order(update, context, data.split(":", 2)[2])
        elif data.startswith("crma:orderstatus:"):
            _, _, order_id, status_code = data.split(":", 3)
            status = {"r": "RECEIVED_BY_ADMIN", "p": "IN_PROGRESS", "w": "WAITING_FOR_CUSTOMER", "d": "READY_FOR_DELIVERY", "x": "DELIVERED", "c": "CANCELLED"}.get(status_code)
            if not status:
                raise ValueError("invalid order status action")
            await crm.update_order_status(order_id, status, admin_id)
            await _order(update, context, order_id)
        elif data.startswith("crma:queue:"):
            _, _, status, page = data.split(":", 3)
            await _queue(update, context, status, int(page))
        elif data.startswith("crma:cancel:"):
            cancelled = await crm.cancel_followup(data.split(":", 2)[2], admin_id)
            await _show(update, "Follow-up cancelled." if cancelled else "This job is no longer scheduled.", InlineKeyboardMarkup([[_button("Queue", "crma:queue:ALL:0")]]))
        elif data.startswith("crma:complaints:"):
            _, _, status, page = data.split(":", 3)
            await _complaints(update, context, status, int(page))
        elif data.startswith("crma:complaint:"):
            _, _, complaint_id, status = data.split(":", 3)
            await crm.update_complaint(complaint_id, status, admin_id)
            await _complaints(update, context, status, 0)
        elif data.startswith("crma:resolve:"):
            complaint_id = data.split(":", 2)[2]
            context.user_data["crm_pending"] = {"kind": "admin_complaint_resolution", "complaint_id": complaint_id}
            await _show(update, "Send an optional resolution note (2,000 characters maximum), or send a single dash if no note is needed.")
        elif data.startswith("crma:feedback:"):
            await _simple_rows(update, context, "feedback", int(data.split(":", 2)[2]))
        elif data.startswith("crma:outcomes:"):
            await _simple_rows(update, context, "outcomes", int(data.split(":", 2)[2]))
        elif data == "crma:settings":
            await _settings(update, context)
        elif data.startswith("crma:pause:"):
            await crm.pause_followups(data.endswith(":1"), admin_id)
            await _settings(update, context)
        elif data.startswith("crma:setting:"):
            _, _, typ, action = data.split(":", 3)
            row = next((x for x in await crm.followup_settings() if x.get("follow_up_type") == typ), None)
            if row:
                enabled = not row["enabled"] if action == "toggle" else bool(row["enabled"])
                delay = int(row["delay_seconds"]) + (3600 if action == "plus" else -3600 if action == "minus" else 0)
                await crm.update_followup_setting(typ, enabled, max(0, delay), admin_id)
            await _settings(update, context)
        else:
            await _show(update, "This CRM action has expired.", _admin_keyboard())
    except Exception as exc:
        logger.warning("CRM administrator action failed", extra={"action": data.split(":", 2)[:2], "error_type": type(exc).__name__})
        await _show(update, "That CRM action could not be completed. Check the migration and try again.", _admin_keyboard())


async def customer_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not user:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await query.answer("For privacy, open the bot in a private chat.", show_alert=True)
        return
    await query.answer()
    context.user_data.pop("customer_dashboard_pending", None)
    context.user_data.pop("wallet_pending", None)
    context.user_data.pop("crm_pending", None)
    data = query.data or ""
    crm = _crm(context)
    try:
        if data == "crm:prefs":
            prefs = await crm.preferences(user.id)
            language_code = await crm.language(user.id)
            await _show(update, "<b>Message preferences</b>\nTransactional order updates remain available. Promotional messages are optional and off by default.", _prefs_keyboard(prefs, language_code))
        elif data == "crm:language":
            language_code = await crm.language(user.id)
            text = "<b>Choose your language</b>\nThe selected language applies across user menus and messages."
            buttons = InlineKeyboardMarkup([
                [_button(("✓ " if language_code == "en" else "") + "English", "crm:language:set:en")],
                [_button(("✓ " if language_code == "am" else "") + "Amharic", "crm:language:set:am")],
                [_button("Back to Settings", "crm:prefs")],
            ])
            await _show(update, text, buttons)
        elif data.startswith("crm:language:set:"):
            language_code = data.rsplit(":", 1)[1]
            if language_code not in {"en", "am"} or not await crm.set_language(user.id, language_code):
                raise ValueError("language could not be saved")
            set_cached_language(user.id, language_code)
            prefs = await crm.preferences(user.id)
            message = "Language updated to Amharic." if language_code == "am" else "Language updated to English."
            await _show(update, message, _prefs_keyboard(prefs, language_code))
        elif data.startswith("crm:setpref:"):
            _, _, pref, value = data.split(":", 3)
            if pref not in {"MARKETING", "FEEDBACK"}:
                raise ValueError("unknown preference")
            if not await crm.set_preference(user.id, pref, value == "1"):
                raise ValueError("customer profile not found")
            prefs = await crm.preferences(user.id)
            await _show(update, "Preference saved.", _prefs_keyboard(prefs, await crm.language(user.id)))
        elif data.startswith("crm:act:"):
            _, _, job_id, action = data.split(":", 3)
            if action.startswith("rate") or action in {"share", "skip"}:
                allowed = ("SATISFACTION", "FEEDBACK_REMINDER")
            elif action == "dismiss":
                allowed = ("FEEDBACK_REMINDER",)
            elif action == "delivered":
                allowed = ("DELIVERY_CONFIRMATION",)
            elif action in {"received", "notyet", "decline"}:
                allowed = ("ACADEMIC_OUTCOME",)
            elif action == "problem":
                allowed = ("DELIVERY_CONFIRMATION", "SATISFACTION", "FEEDBACK_REMINDER", "ACADEMIC_OUTCOME")
            else:
                allowed = ()
            if not allowed or not await crm.validate_followup_action(user.id, job_id, list(allowed)):
                raise ValueError("feedback callback does not belong to this customer")
            if action.startswith("rate"):
                rating = int(action[-1])
                result = await crm.feedback_action(user.id, job_id, f"RATING_{rating}", rating=rating)
                keyboard = InlineKeyboardMarkup([
                    [_button("Everything is fine", f"crm:act:{job_id}:skip"), _button("Report a problem", f"crm:act:{job_id}:problem")],
                    [_button("Share optional feedback", f"crm:act:{job_id}:share")],
                ])
                await _show(update, "Thank you for your rating. Would you like to add anything?" if result else "This feedback request is no longer available.", keyboard if result else None)
            elif action == "received":
                keyboard = InlineKeyboardMarkup([
                    [_button("Number", f"crm:grade:{job_id}:NUMERIC"), _button("Percentage", f"crm:grade:{job_id}:PERCENTAGE")],
                    [_button("Letter", f"crm:grade:{job_id}:LETTER"), _button("GPA", f"crm:grade:{job_id}:GPA")],
                    [_button("Other format", f"crm:grade:{job_id}:OTHER"), _button("Skip", f"crm:act:{job_id}:decline")],
                ])
                await _show(update, "Sharing is optional. Choose the format, then send the result as written. We will keep its format and not convert it.", keyboard)
            elif action in {"notyet", "decline"}:
                result = await crm.feedback_action(user.id, job_id, "NOT_YET" if action == "notyet" else "DECLINE_OUTCOME")
                await _show(update, "Thanks. You can share a result later if you receive one." if action == "notyet" else "No problem. Your choice was recorded.")
            elif action == "delivered":
                await crm.feedback_action(user.id, job_id, "DELIVERED_OK")
                await _show(update, "Thanks for confirming. Contact us if anything is missing or will not open.")
            elif action == "problem":
                context.user_data["crm_pending"] = {"kind": "customer_complaint", "job_id": job_id}
                await _show(update, "Please send a short description of the problem. You can send /cancel to stop.")
            elif action == "skip":
                await crm.feedback_action(user.id, job_id, "SKIP")
                await _show(update, "No problem. Thank you.")
            elif action == "share":
                context.user_data["crm_pending"] = {"kind": "customer_feedback_text", "job_id": job_id}
                await _show(update, "Send any optional feedback in one message, or /cancel to skip.")
            elif action == "dismiss":
                await crm.set_preference(user.id, "FEEDBACK", False)
                await crm.feedback_action(user.id, job_id, "SKIP")
                await _show(update, "Feedback reminders are now off. You can change this any time with /preferences.")
        elif data.startswith("crm:grade:"):
            _, _, job_id, fmt = data.split(":", 3)
            allowed = {"NUMERIC", "PERCENTAGE", "LETTER", "GPA", "OTHER"}
            if fmt not in allowed:
                raise ValueError("invalid format")
            if not await crm.validate_followup_action(user.id, job_id, ["ACADEMIC_OUTCOME"]):
                raise ValueError("academic outcome callback does not belong to this customer")
            context.user_data["crm_pending"] = {"kind": "customer_grade", "job_id": job_id, "format": fmt}
            await _show(update, "Send the result in the selected format, or /cancel. Sharing is optional.")
        elif data.startswith("crm:instructor:"):
            job_id = data.split(":", 2)[2]
            if not await crm.validate_followup_action(user.id, job_id, ["ACADEMIC_OUTCOME"]):
                raise ValueError("academic outcome callback does not belong to this customer")
            context.user_data["crm_pending"] = {"kind": "customer_instructor_feedback", "job_id": job_id}
            await _show(update, "Send the instructor's feedback in your own words, if you wish, or /cancel.")
        else:
            await _show(update, "That message preference or feedback action has expired.")
    except Exception as exc:
        logger.info("Customer CRM action rejected", extra={"error_type": type(exc).__name__})
        await _show(update, "This request is no longer available. Use /preferences to manage optional messages.")


async def crm_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    pending = context.user_data.get("crm_pending")
    message = update.effective_message
    if not pending or not message:
        return False
    text = (message.text or "").strip()
    if text.casefold() == "/cancel":
        context.user_data.pop("crm_pending", None)
        await reply_localized(message, "Cancelled.", update.effective_user.id if update.effective_user else None)
        return True
    kind = pending.get("kind")
    try:
        if kind == "customer_complaint":
            user = update.effective_user
            if len(text) < 2 or len(text) > 2000:
                await reply_localized(message, "Please keep the description between 2 and 2,000 characters.", user.id)
                return True
            result = await _crm(context).feedback_action(user.id, pending["job_id"], "REPORT_PROBLEM", text=text)
            context.user_data.pop("crm_pending", None)
            if result and result.get("created", True):
                for admin_id in _services(context)["config"].admin_ids:
                    try:
                        await context.bot.send_message(admin_id, f"New customer complaint\nCustomer Telegram ID: {user.id}\nDetails: {escape(text)}", parse_mode="HTML")
                    except Exception:
                        logger.info("Unable to deliver private CRM complaint notification", extra={"error_type": "send_failed"})
                await reply_localized(message, "Thanks for letting us know. An administrator will review the issue.", user.id)
        elif kind == "customer_grade":
            if len(text) > 100:
                await reply_localized(message, "Please keep the result under 100 characters, or send /cancel.", update.effective_user.id)
                return True
            result = await _crm(context).feedback_action(update.effective_user.id, pending["job_id"], "SAVE_" + pending["format"], text=text)
            context.user_data.pop("crm_pending", None)
            keyboard = InlineKeyboardMarkup([[_button("Share optional instructor feedback", f"crm:instructor:{pending['job_id']}")]])
            await reply_localized(message, "Your voluntary result was saved with its grade format. Sharing instructor comments is optional." if result else "This request is no longer available.", update.effective_user.id, reply_markup=keyboard if result else None)
        elif kind == "customer_instructor_feedback":
            if len(text) > 2000:
                await reply_localized(message, "Please keep the comment under 2,000 characters, or send /cancel.", update.effective_user.id)
                return True
            result = await _crm(context).set_academic_feedback(update.effective_user.id, pending["job_id"], text)
            context.user_data.pop("crm_pending", None)
            await reply_localized(message, "Your optional instructor comment was saved." if result else "This request is no longer available.", update.effective_user.id)
        elif kind == "customer_feedback_text":
            if len(text) < 2 or len(text) > 2000:
                await reply_localized(message, "Please keep feedback between 2 and 2,000 characters, or send /cancel.", update.effective_user.id)
                return True
            result = await _crm(context).feedback_action(update.effective_user.id, pending["job_id"], "SAVE_FEEDBACK_TEXT", text=text)
            context.user_data.pop("crm_pending", None)
            await reply_localized(message, "Thank you. Your optional feedback was saved." if result else "This request is no longer available.", update.effective_user.id)
        elif kind == "admin_search":
            if not await require_admin(update, _services(context)["config"].admin_ids):
                context.user_data.pop("crm_pending", None)
                return True
            context.user_data.pop("crm_pending", None)
            await _customers(update, context, None, 0, query=text[:100])
        elif kind == "admin_create_order":
            if not await require_admin(update, _services(context)["config"].admin_ids):
                context.user_data.pop("crm_pending", None)
                return True
            parts = [part.strip() for part in text.split("|", 2)]
            if len(parts) != 3 or not parts[0].isdigit() or not parts[1] or len(parts[1]) > 100 or len(parts[2]) > 2000:
                await message.reply_text("Use exactly: Telegram user ID | service category | short description")
                return True
            order = await _crm(context).create_order(int(parts[0]), parts[1], parts[2], update.effective_user.id)
            context.user_data.pop("crm_pending", None)
            await message.reply_text(f"Order registered with status SUBMITTED. Reference: {str(order.get('id'))[:8] if order else 'not returned'}. No payment was recorded.")
        elif kind == "admin_complaint_resolution":
            if not await require_admin(update, _services(context)["config"].admin_ids):
                context.user_data.pop("crm_pending", None)
                return True
            if len(text) > 2000:
                await message.reply_text("Keep the resolution note under 2,000 characters.")
                return True
            notes = None if text == "-" else text
            await _crm(context).update_complaint(pending["complaint_id"], "RESOLVED", update.effective_user.id, notes)
            context.user_data.pop("crm_pending", None)
            await message.reply_text("Complaint marked resolved and the status change was recorded.")
        else:
            context.user_data.pop("crm_pending", None)
            return False
    except Exception as exc:
        logger.info("CRM text action rejected", extra={"action": kind, "error_type": type(exc).__name__})
        await message.reply_text("The CRM response could not be saved. Check that the request is still active and try again.")
    return True


async def customer_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.user_data.get("crm_pending", {}).get("kind", "").startswith("customer_"):
        await crm_text_input(update, context)


async def admin_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.user_data.get("crm_pending", {}).get("kind", "").startswith("admin_"):
        await crm_text_input(update, context)


def register_crm_handlers(application: Application) -> None:
    application.add_handler(CommandHandler("crm", crm_admin_command))
    application.add_handler(CommandHandler("preferences", customer_preferences_command))
    application.add_handler(CommandHandler("cancel", crm_cancel_command))
    application.add_handler(CallbackQueryHandler(customer_callback, pattern=r"^crm:"))
    application.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^crma:"))


async def crm_cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.user_data.pop("crm_pending", None) is not None and update.effective_message:
        await update.effective_message.reply_text("Cancelled.")
