from __future__ import annotations

import json
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Any
from urllib.parse import urlencode
from uuid import UUID, uuid4

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from app.i18n import get_cached_language, reply_localized, translate, translate_markup
from app.referrals.models import ReferralCampaignDraft
from app.referrals.payout_crypto import encrypt_payout_details, mask_payout_details
from app.security import require_admin

logger = logging.getLogger(__name__)

_CAMPAIGN_STEPS = [
    "name", "description", "objective", "reward_type", "reward_value", "currency", "currency_minor_units",
    "minimum_qualifying_amount", "maximum_reward_per_order", "maximum_reward_per_customer", "maximum_reward_per_referrer",
    "minimum_withdrawal_amount", "budget_limit", "campaign_start_at", "campaign_end_at", "eligible_services",
    "target_audience", "landing_message", "attribution_window_days", "new_customer_only", "reward_requires_manual_approval",
    "budget_reserves_pending", "maximum_referrals_per_participant", "maximum_referral_posts_per_week",
    "minimum_promotion_spacing_hours", "terms",
]
_STEP_PROMPTS = {
    "name": "Send a campaign name (3 to 120 characters).",
    "description": "Send a short campaign description (10 to 2,000 characters).",
    "objective": "What is this campaign intended to achieve?",
    "reward_type": "Choose how the referrer earns a reward.",
    "reward_value": "Send the fixed reward amount or percentage rate as a decimal number.",
    "currency": "Send the explicit three-letter currency code, such as ETB or USD, or blank for the configured default.",
    "currency_minor_units": "Send this currency's number of decimal places (0 to 4; ETB uses 2).",
    "minimum_qualifying_amount": "Send the minimum verified purchase amount (0 is allowed).",
    "maximum_reward_per_order": "Send the maximum reward per qualifying order, or `none` for no separate cap.",
    "maximum_reward_per_customer": "Send the maximum total reward for one referred customer, or `none` for no separate cap.",
    "maximum_reward_per_referrer": "Send the maximum lifetime reward for this referrer during this campaign, or `none` for no separate cap.",
    "minimum_withdrawal_amount": "Send the minimum withdrawal amount.",
    "budget_limit": "Send the total campaign reward budget, or `none` for no budget cap.",
    "campaign_start_at": "Send the start time in ISO 8601 with timezone, for example 2026-11-01T09:00:00+03:00.",
    "campaign_end_at": "Send the end time in ISO 8601 with timezone, for example 2026-11-30T23:59:00+03:00.",
    "eligible_services": "Send eligible service keys separated by semicolons, or `*` to allow all services.",
    "target_audience": "Describe the campaign audience, or send `default` for university and college students.",
    "landing_message": "Optional welcome message for a new referral, or `none`.",
    "new_customer_only": "Should rewards be limited to first-time customers? Send yes or no.",
    "reward_requires_manual_approval": "Should every reward require administrator approval? Send yes or no.",
    "maximum_referrals_per_participant": "Send the maximum referred customers per participant, or `none` for no cap.",
    "attribution_window_days": "Send the attribution window in days (1 to 365).",
    "budget_reserves_pending": "Should pending rewards reserve campaign budget? Send yes or no. The default is yes.",
    "maximum_referral_posts_per_week": "Send the maximum referral promotion posts per week (0 to disable promotions, 1 to 20).",
    "minimum_promotion_spacing_hours": "Send the minimum hours between referral promotions (0 to 8,760).",
    "terms": "Send the full participant-facing reward and eligibility terms (20 to 4,000 characters).",
}


def _services(context: ContextTypes.DEFAULT_TYPE) -> dict[str, Any]:
    return context.application.bot_data["services"]


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _back() -> list[InlineKeyboardButton]:
    return [_button("Back to referral management", "refadmin:home")]


async def _show(update: Update, text: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
    user_id = update.effective_user.id if update.effective_user else None
    text = translate(text, user_id)
    keyboard = translate_markup(keyboard, user_id)
    query = update.callback_query
    if query:
        await query.edit_message_text(text, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True)
    elif update.effective_message:
        await update.effective_message.reply_text(text, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True)


async def _send_full_terms(update: Update, label: str, terms: str) -> None:
    message = update.callback_query.message if update.callback_query else update.effective_message
    if message:
        user_id = update.effective_user.id if update.effective_user else None
        await message.reply_text(translate(f"{label}\n{terms}", user_id), parse_mode=None, disable_web_page_preview=True)


def _display_campaign_reward(campaign: dict[str, Any]) -> str:
    if campaign.get("system_campaign_key") == "service_commission_1y":
        return f"{escape(str(campaign.get('reward_percentage')))}% of each verified service payment for 1 year after referral"
    if campaign.get("reward_type") == "PERCENTAGE":
        return f"{escape(str(campaign.get('reward_percentage')))}% of verified qualifying payment"
    return f"{escape(str(campaign.get('reward_amount')))} {escape(str(campaign.get('currency')))} per qualifying customer"


def _admin_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [_button("Create Campaign", "refadmin:create"), _button("Active Campaigns", "refadmin:list:ACTIVE:0")],
        [_button("Draft Campaigns", "refadmin:list:DRAFT:0"), _button("Campaign Performance", "refadmin:analytics:week")],
        [_button("Referral Participants", "refadmin:participants:0"), _button("Reward Transactions", "refadmin:ledger:0")],
        [_button("Withdrawal Requests", "refadmin:withdrawals:0"), _button("Suspicious Activity", "refadmin:risks:0")],
        [_button("Referral Settings", "refadmin:settings")],
        [_button("Back to Main Menu", "mkt:main")],
    ])


async def referral_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, _services(context)["config"].admin_ids):
        return
    if update.effective_chat.type != "private":
        await reply_localized(update.effective_message, "For privacy, open the bot in a private chat to manage referral campaigns.", update.effective_user.id if update.effective_user else None)
        return
    await _show(update, "<b>Referral Management</b>\nCampaigns use verified payment events. A bot start alone never issues a reward.", _admin_home_keyboard())


async def start_referrals_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    if update.effective_chat.type != "private":
        try:
            bot = await context.bot.get_me()
            if bot.username:
                await update.effective_message.reply_text(
                    "Open a private chat to view your referral link, balances, or withdrawal details.",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Open referral dashboard", url=f"https://t.me/{bot.username}?start=ref_dashboard")]]),
                )
                return
        except TelegramError:
            pass
        await reply_localized(update.effective_message, "Open a private chat with this bot to view or manage your referral information.", update.effective_user.id if update.effective_user else None)
        return
    await _show_customer_dashboard(update, context)


async def _show_customer_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    if _services(context)["config"].demo_mode:
        await _show(
            update,
            "<b>Referral Program · Demo</b>\nReferral tracking, earnings, and payouts are disabled in this free personal demo.",
            InlineKeyboardMarkup([[_button("Main Dashboard", "user:main")]]),
        )
        return
    rows = await _services(context)["referrals"].dashboard(user.id)
    if not rows:
        active = await _services(context)["referrals"].active_campaigns()
        keyboard_rows = [[_button(f"View {campaign['name'][:35]}", f"ref:join:{campaign['id']}")] for campaign in active[:8]]
        keyboard_rows.append([_button("Referral rules", "ref:rules"), _button("Main Dashboard", "user:main")])
        await _show(update, "<b>Referral Program</b>\nThe automatic service referral campaign is not available right now. Try again shortly or review the referral rules.", InlineKeyboardMarkup(keyboard_rows))
        return
    try:
        bot = await context.bot.get_me()
        username = bot.username
    except TelegramError:
        username = None
    keyboard_rows: list[list[InlineKeyboardButton]] = []
    blocks = [
        "<b>Referral Dashboard</b>",
        "Your service referral link is ready automatically. Share it any day; eligible verified service payments from each referred customer can earn commission for 365 days after their first valid referral.",
    ]
    for row in rows[:6]:
        campaign_name = row.get("campaign_name") or "Referral campaign"
        blocks.append(
            f"\n<b>{escape(campaign_name)}</b> · {escape(str(row.get('currency') or ''))}\n"
            f"Code: <code>{escape(row['referral_code'])}</code>\n"
            f"Referred bot starts: {row.get('total_referrals', 0)} · Qualified customers: {row.get('qualified_referrals', 0)}\n"
            f"Pending: {row.get('pending_rewards', 0)} · Approved earned: {row.get('approved_rewards', 0)}\n"
            f"Available: {row.get('available_balance', 0)} · Reserved: {row.get('reserved_balance', 0)} · Paid: {row.get('total_paid', 0)}"
        )
        if username:
            referral_link = f"https://t.me/{username}?start=ref_{row['referral_code']}"
            share_text = (
                "የአካዳሚክ አገልግሎቶችን ለማየት ይህን ቦት ይክፈቱ፦"
                if get_cached_language(user.id) == "am"
                else "Open this bot to explore academic services:"
            )
            share_url = "https://t.me/share/url?" + urlencode({"url": referral_link, "text": share_text})
            keyboard_rows.append([InlineKeyboardButton(f"Share {campaign_name[:28]}", url=share_url)])
    if not username:
        blocks.append("\nThe bot username is unavailable, so referral links cannot be assembled yet.")
    active_campaigns = await _services(context)["referrals"].active_campaigns()
    joined_campaign_ids = {str(row.get("campaign_id")) for row in rows}
    available_campaigns = [campaign for campaign in active_campaigns if str(campaign.get("id")) not in joined_campaign_ids]
    if available_campaigns:
        blocks.append("\n<b>Campaigns you can join</b>")
        for campaign in available_campaigns[:6]:
            blocks.append(f"• {escape(str(campaign['name']))} · {_display_campaign_reward(campaign)}")
            keyboard_rows.append([_button(f"Join {campaign['name'][:35]}", f"ref:join:{campaign['id']}")])
    keyboard_rows.extend([
        [_button("Referral History", "ref:history:0"), _button("Reward History", "ref:rewards:0")],
        [_button("Request Withdrawal", "ref:withdraw-menu")],
        [_button("Referral Rules", "ref:rules")],
        [_button("Main Dashboard", "user:main")],
    ])
    await _show(update, "\n".join(blocks), InlineKeyboardMarkup(keyboard_rows))


async def _show_history(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int, rewards: bool = False) -> None:
    user = update.effective_user
    if not user:
        return
    service = _services(context)["referrals"]
    rows = await (service.reward_history(user.id, page) if rewards else service.referral_history(user.id, page))
    title = "Reward History" if rewards else "Referral History"
    lines = [f"<b>{title}</b>"]
    if not rows:
        lines.append("No records on this page.")
    for row in rows:
        if rewards:
            lines.append(
                f"{escape(str(row.get('transaction_type')))} · {escape(str(row.get('amount')))} {escape(str(row.get('currency')))} · "
                f"{escape(str(row.get('balance_bucket')))} · {escape(str(row.get('created_at',''))[:16])}"
            )
        else:
            lines.append(
                f"Referral · {escape(str(row.get('qualification_status')))} · {escape(str(row.get('attributed_at',''))[:16])}"
            )
    buttons: list[list[InlineKeyboardButton]] = []
    prefix = "ref:rewards" if rewards else "ref:history"
    if page:
        buttons.append([_button("Previous", f"{prefix}:{page-1}")])
    if len(rows) == 8:
        buttons.append([_button("Next", f"{prefix}:{page+1}")])
    buttons.append([_button("Dashboard", "ref:home")])
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _withdrawal_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    rows = await _services(context)["referrals"].dashboard(user.id)
    buttons = [[_button(f"{row.get('campaign_name','Campaign')[:32]} · {row.get('available_balance',0)} {row.get('currency','')}", f"ref:withdraw:{row['participant_id']}")] for row in rows]
    buttons.append([_button("Dashboard", "ref:home")])
    await _show(update, "Choose the campaign balance for your withdrawal request.", InlineKeyboardMarkup(buttons))


async def handle_pending_referral_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    action = context.user_data.get("pending_action")
    if not isinstance(action, dict) or not str(action.get("kind", "")).startswith("referral_"):
        return False
    if not update.effective_message or not update.effective_user:
        return True
    kind = action.get("kind")
    config = _services(context)["config"]
    admin_action = str(kind).startswith("referral_admin_") or kind == "referral_campaign_wizard" or kind == "referral_campaign_edit_json"
    if admin_action and not await require_admin(update, config.admin_ids):
        return True
    if (admin_action or str(kind).startswith("referral_withdrawal_")) and update.effective_chat.type != "private":
        await update.effective_message.reply_text("For privacy, continue this referral action in a private chat with the bot.")
        return True
    raw = (update.effective_message.text or "").strip()
    if kind == "referral_campaign_wizard":
        await _campaign_wizard_input(update, context, action, raw)
        return True
    if kind == "referral_campaign_edit_json":
        await _campaign_edit_input(update, context, action, raw)
        return True
    if kind == "referral_withdrawal_amount":
        await _withdrawal_amount_input(update, context, action, raw)
        return True
    if kind == "referral_withdrawal_details":
        await _withdrawal_details_input(update, context, action, raw)
        return True
    if kind == "referral_admin_withdrawal_reason":
        await _withdrawal_admin_reason(update, context, action, raw)
        return True
    if kind == "referral_admin_payment_reference":
        await _withdrawal_payment_reference(update, context, action, raw)
        return True
    if kind == "referral_admin_risk_reason":
        await _risk_review_input(update, context, action, raw)
        return True
    context.user_data.pop("pending_action", None)
    return True


async def _begin_campaign_wizard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    action = {
        "kind": "referral_campaign_wizard", "step": "name",
        "draft": {"reward_requires_manual_approval": _services(context)["config"].referral_reward_review_required},
        "idempotency_key": str(uuid4()),
    }
    context.user_data["pending_action"] = action
    await _show(update, "<b>New Referral Campaign</b>\n" + _STEP_PROMPTS["name"], InlineKeyboardMarkup([[_button("Cancel", "refadmin:home")]]))


async def _campaign_wizard_input(update: Update, context: ContextTypes.DEFAULT_TYPE, action: dict[str, Any], raw: str) -> None:
    step = str(action.get("step"))
    draft = action.setdefault("draft", {})
    try:
        if step == "reward_type":
            await update.effective_message.reply_text("Choose Fixed or Percentage using the campaign wizard buttons.")
            return
        if step in {"name", "description", "objective", "currency", "target_audience", "terms"}:
            if step == "name" and not 3 <= len(raw) <= 120:
                raise ValueError("Campaign name must be between 3 and 120 characters.")
            if step == "description" and not 10 <= len(raw) <= 2000:
                raise ValueError("Description must be between 10 and 2,000 characters.")
            if step == "terms" and not 20 <= len(raw) <= 4000:
                raise ValueError("Terms must be between 20 and 4,000 characters.")
            if step == "objective" and not 3 <= len(raw) <= 500:
                raise ValueError("Objective must be between 3 and 500 characters.")
            if step == "currency":
                raw = raw.upper() or _services(context)["config"].default_referral_currency
                if len(raw) != 3 or not raw.isalpha():
                    raise ValueError("Use a three-letter currency code such as ETB or USD.")
            if step == "target_audience" and raw.casefold() == "default":
                raw = "University and college students"
            draft[step] = raw
        elif step == "reward_value":
            amount = Decimal(raw)
            if amount <= 0:
                raise ValueError("Reward value must be positive.")
            if draft.get("reward_type") == "FIXED":
                draft["reward_amount"], draft["reward_percentage"] = str(amount), None
            else:
                if amount > Decimal(str(_services(context)["config"].max_referral_reward_percentage)):
                    raise ValueError(f"Rate must not exceed the configured {_services(context)['config'].max_referral_reward_percentage:g}% maximum.")
                draft["reward_amount"], draft["reward_percentage"] = None, str(amount)
        elif step in {"minimum_qualifying_amount", "minimum_withdrawal_amount", "maximum_reward_per_order", "maximum_reward_per_customer", "maximum_reward_per_referrer", "budget_limit"}:
            if raw.casefold() == "none" and step in {"maximum_reward_per_order", "maximum_reward_per_customer", "maximum_reward_per_referrer", "budget_limit"}:
                draft[step] = None
            else:
                amount = Decimal(raw)
                if amount < 0 or (step != "minimum_qualifying_amount" and amount == 0):
                    raise ValueError("Enter a positive amount, or `none` where the prompt allows it.")
                draft[step] = str(amount)
        elif step == "currency_minor_units":
            places = int(raw)
            if not 0 <= places <= 4:
                raise ValueError("Currency decimal places must be between 0 and 4.")
            draft[step] = places
        elif step in {"campaign_start_at", "campaign_end_at"}:
            parsed = datetime.fromisoformat(raw)
            if parsed.tzinfo is None:
                raise ValueError("Include an explicit timezone offset such as +03:00.")
            draft[step] = parsed.isoformat()
        elif step == "eligible_services":
            draft[step] = [] if raw in {"", "*"} else [part.strip() for part in raw.split(";") if part.strip()]
        elif step == "landing_message":
            draft[step] = None if raw.casefold() == "none" else raw
        elif step == "maximum_referrals_per_participant":
            if raw.casefold() == "none":
                draft[step] = None
            else:
                value = int(raw)
                if not 1 <= value <= 10000:
                    raise ValueError("Use a maximum from 1 to 10,000 or `none`.")
                draft[step] = value
        elif step == "attribution_window_days":
            value = int(raw)
            if not 1 <= value <= 365:
                raise ValueError("Attribution window must be from 1 to 365 days.")
            draft[step] = value
        elif step == "maximum_referral_posts_per_week":
            value = int(raw)
            if not 0 <= value <= 20:
                raise ValueError("Promotion limit must be from 0 to 20 posts per week.")
            draft[step] = value
        elif step == "minimum_promotion_spacing_hours":
            value = int(raw)
            if not 0 <= value <= 8760:
                raise ValueError("Promotion spacing must be from 0 to 8,760 hours.")
            draft[step] = value
        elif step in {"new_customer_only", "reward_requires_manual_approval", "budget_reserves_pending"}:
            normalized = raw.casefold()
            if normalized not in {"yes", "no", "y", "n"}:
                raise ValueError("Send yes or no.")
            draft[step] = normalized in {"yes", "y"}
        else:
            raise ValueError("Unexpected campaign wizard step.")
        current_index = _CAMPAIGN_STEPS.index(step)
        next_step = _CAMPAIGN_STEPS[current_index + 1] if current_index + 1 < len(_CAMPAIGN_STEPS) else None
        if next_step:
            action["step"] = next_step
            context.user_data["pending_action"] = action
            if next_step == "reward_type":
                keyboard = InlineKeyboardMarkup([
                    [_button("Fixed reward", "refadmin:wizard_type:FIXED"), _button("Percentage commission", "refadmin:wizard_type:PERCENTAGE")],
                    [_button("Cancel", "refadmin:home")],
                ])
                await update.effective_message.reply_text(_STEP_PROMPTS[next_step], reply_markup=keyboard)
            else:
                await update.effective_message.reply_text(_STEP_PROMPTS[next_step])
        else:
            model = ReferralCampaignDraft.model_validate(draft)
            context.user_data["pending_action"] = action
            action["step"] = "preview"
            await _show_campaign_preview(update, context, action, model)
    except (InvalidOperation, ValueError) as exc:
        await update.effective_message.reply_text(str(exc) if isinstance(exc, ValueError) else "Enter a valid decimal amount.")


def _campaign_summary(campaign: ReferralCampaignDraft) -> str:
    reward = f"{campaign.reward_amount} {campaign.currency}" if campaign.reward_type == "FIXED" else f"{campaign.reward_percentage}% of verified qualifying payment"
    start = campaign.campaign_start_at.strftime("%Y-%m-%d %H:%M %Z")
    end = campaign.campaign_end_at.strftime("%Y-%m-%d %H:%M %Z")
    budget = f"{campaign.budget_limit} {campaign.currency}" if campaign.budget_limit is not None else "No budget cap"
    services = ", ".join(campaign.eligible_services) if campaign.eligible_services else "All services"
    return (
        f"<b>{escape(campaign.name)}</b>\n{escape(campaign.description)}\nObjective: {escape(campaign.objective)}\n\n"
        f"Reward: {escape(reward)}\nMinimum verified order: {campaign.minimum_qualifying_amount} {escape(campaign.currency)}\n"
        f"Maximum reward per order: {escape(str(campaign.maximum_reward_per_order or 'No separate cap'))}\n"
        f"Maximum per referred customer: {escape(str(campaign.maximum_reward_per_customer or 'No separate cap'))}\n"
        f"Maximum lifetime per referrer: {escape(str(campaign.maximum_reward_per_referrer or 'No separate cap'))}\n"
        f"Minimum withdrawal: {campaign.minimum_withdrawal_amount} {escape(campaign.currency)}\n"
        f"Budget: {escape(budget)} (pending rewards reserve budget: {'yes' if campaign.budget_reserves_pending else 'no'})\n"
        f"Period: {escape(start)} to {escape(end)}\nServices: {escape(services)}\n"
        f"First-time customers only: {'yes' if campaign.new_customer_only else 'no'}\n"
        f"Manual reward approval: {'yes' if campaign.reward_requires_manual_approval else 'no'}\n"
        f"Attribution window: {campaign.attribution_window_days} days · First valid referral retained\n"
        f"Maximum referred customers per participant: {campaign.maximum_referrals_per_participant or 'No cap'}\n"
        f"Reward expiration: none in this release\n"
        f"Refunds: unpaid percentage rewards reverse proportionally; fixed rewards reverse after a full order refund; paid rewards require manual review\n"
        f"Promotions: at most {campaign.maximum_referral_posts_per_week}/week, spaced by at least {campaign.minimum_promotion_spacing_hours} hours\n"
        f"Landing message: {escape(campaign.landing_message or 'None')}\n"
        f"Target audience: {escape(campaign.target_audience)}\nFull terms are displayed in the next message."
    )


async def _show_campaign_preview(update: Update, context: ContextTypes.DEFAULT_TYPE, action: dict[str, Any], model: ReferralCampaignDraft) -> None:
    await _show(update, "<b>Campaign preview</b>\n" + _campaign_summary(model), InlineKeyboardMarkup([
        [_button("Edit", "refadmin:wizard_edit")],
        [_button("Save Draft", "refadmin:wizard_save"), _button("Activate Campaign", "refadmin:wizard_activate")],
        [_button("Cancel", "refadmin:wizard_cancel")],
    ]))
    await _send_full_terms(update, "Full campaign participant terms:", model.terms)


async def _campaign_edit_input(update: Update, context: ContextTypes.DEFAULT_TYPE, action: dict[str, Any], raw: str) -> None:
    try:
        patch = json.loads(raw)
        if not isinstance(patch, dict) or not patch:
            raise ValueError("Send a JSON object with at least one campaign field.")
        unknown = set(patch) - set(ReferralCampaignDraft.model_fields)
        if unknown:
            raise ValueError("Unsupported campaign fields: " + ", ".join(sorted(unknown)))
        current = await _services(context)["referrals"].campaign(UUID(action["campaign_id"]))
        if not current or current.get("status") != "DRAFT":
            raise ValueError("Only draft campaigns can be edited.")
        data = {key: current.get(key) for key in ReferralCampaignDraft.model_fields}
        data.update(patch)
        model = ReferralCampaignDraft.model_validate(data)
        updated = await _services(context)["referrals"].update_campaign_draft(UUID(action["campaign_id"]), model, update.effective_user.id)
        context.user_data.pop("pending_action", None)
        await update.effective_message.reply_text(f"Draft updated: {escape(updated['name'])}", parse_mode="HTML")
    except (json.JSONDecodeError, ValueError) as exc:
        await update.effective_message.reply_text(str(exc))


async def _campaigns(update: Update, context: ContextTypes.DEFAULT_TYPE, status: str, page: int) -> None:
    if status not in {"ACTIVE", "DRAFT", "SCHEDULED", "PAUSED", "COMPLETED", "EXHAUSTED", "CANCELLED"}:
        raise ValueError("Invalid campaign list.")
    rows = await _services(context)["referrals"].list_campaigns(status, page)
    buttons = [[_button(f"{row['name'][:35]} · {row['status']}", f"refadmin:campaign:{row['id']}")] for row in rows]
    if page:
        buttons.append([_button("Previous", f"refadmin:list:{status}:{page-1}")])
    if len(rows) == 6:
        buttons.append([_button("Next", f"refadmin:list:{status}:{page+1}")])
    buttons.extend([[_button("Create Campaign", "refadmin:create")], _back()])
    if not rows:
        label = status.replace("_", " ").title()
        await _show(update, f"No {escape(label.lower())} campaigns.", InlineKeyboardMarkup(buttons))
    else:
        await _show(update, f"<b>{escape(status.title())} Campaigns</b>", InlineKeyboardMarkup(buttons))


async def _campaign_details(update: Update, context: ContextTypes.DEFAULT_TYPE, campaign_id: UUID) -> None:
    service = _services(context)["referrals"]
    row = await service.campaign(campaign_id)
    if not row:
        await _show(update, "Campaign not found.", InlineKeyboardMarkup([_back()]))
        return
    budget = "No cap" if row.get("budget_limit") is None else f"{row.get('budget_reserved')} reserved + {row.get('budget_spent')} paid / {row.get('budget_limit')} {row.get('currency')}"
    text = (
        f"<b>{escape(row['name'])}</b> · {escape(row['status'])}\n"
        f"Reward: {_display_campaign_reward(row)}\nBudget: {escape(budget)}\n"
        f"Period: {escape(str(row['campaign_start_at'])[:16])} – {escape(str(row['campaign_end_at'])[:16])}\n"
        f"Minimum purchase: {escape(str(row['minimum_qualifying_amount']))} {escape(row['currency'])}\n"
        "Full participant terms are displayed in the next message."
    )
    buttons: list[list[InlineKeyboardButton]] = [[_button("Performance", f"refadmin:report:{campaign_id}")]]
    if row["status"] == "DRAFT":
        buttons.extend([
            [_button("Activate", f"refadmin:activate:{campaign_id}"), _button("Edit Draft", f"refadmin:edit:{campaign_id}")],
        ])
    elif row["status"] in {"ACTIVE", "SCHEDULED"}:
        buttons.extend([
            [_button("Pause Campaign", f"refadmin:status:{campaign_id}:PAUSED"), _button("Generate Promotion", f"refadmin:promo:{campaign_id}:announcement")],
            [_button("Generate FAQ", f"refadmin:promo:{campaign_id}:faq"), _button("Generate Reminder", f"refadmin:promo:{campaign_id}:reminder")],
        ])
    elif row["status"] == "PAUSED":
        buttons.append([_button("Resume Campaign", f"refadmin:status:{campaign_id}:ACTIVE")])
    buttons.append(_back())
    await _show(update, text, InlineKeyboardMarkup(buttons))
    await _send_full_terms(update, "Full campaign participant terms:", row["terms"])


async def _campaign_report(update: Update, context: ContextTypes.DEFAULT_TYPE, campaign_id: UUID) -> None:
    result = await _services(context)["referrals"].campaign_report(campaign_id)
    if not result:
        await _show(update, "Campaign report is unavailable.", InlineKeyboardMarkup([_back()]))
        return
    text = (
        f"<b>{escape(str(result.get('campaign_name')))} Performance</b>\n"
        f"Status: {escape(str(result.get('status')))} · Currency: {escape(str(result.get('currency')))}\n"
        f"Attributed bot starts: {result.get('attributed_bot_starts', 0)}\nQualified referrals: {result.get('qualified_referrals', 0)}\n"
        f"Qualifying paying customers: {result.get('paying_customers', 0)} · First-time: {result.get('first_time_paying_customers', 0)}\nQualifying revenue: {result.get('qualifying_revenue', 0)} {escape(str(result.get('currency')))}\n"
        f"Qualification rate: {result.get('qualification_rate') if result.get('qualification_rate') is not None else 'unavailable'}% · Purchase conversion: {result.get('purchase_conversion_rate') if result.get('purchase_conversion_rate') is not None else 'unavailable'}%\n"
        f"Rewards earned: {result.get('reward_earned', 0)} · Liability: {result.get('reward_liability', 0)} · Paid: {result.get('reward_paid', 0)}\n"
        f"Budget usage: {result.get('budget_consumption_percent') if result.get('budget_consumption_percent') is not None else 'unavailable'}%\n"
        "Contribution margin: unavailable; direct service costs and payment fees are not connected."
    )
    await _show(update, text, InlineKeyboardMarkup([[_button("Campaign", f"refadmin:campaign:{campaign_id}")], _back()]))


async def _show_analytics(update: Update, context: ContextTypes.DEFAULT_TYPE, period: str) -> None:
    report = await _services(context)["referrals"].analytics(period)
    revenue = ", ".join(f"{item['amount']} {item['currency']}" for item in report.get("revenue_by_currency", [])) or "unavailable"
    liabilities = ", ".join(f"{item['amount']} {item['currency']}" for item in report.get("approved_liabilities_by_currency", [])) or "none"
    paid = ", ".join(f"{item['amount']} {item['currency']}" for item in report.get("paid_rewards_by_currency", [])) or "none"
    text = (
        f"<b>Referral Analytics · {escape(period.title())}</b>\n"
        f"Active campaigns: {report.get('active_campaigns',0)} · Participants: {report.get('participants',0)}\n"
        f"Referred bot starts: {report.get('attributed_bot_starts',0)} · Qualified customers: {report.get('qualified_referrals',0)}\n"
        f"Qualifying paying customers: {report.get('paying_customers',0)} · First-time: {report.get('first_time_paying_customers',0)} · Qualification rate: {report.get('qualification_rate') if report.get('qualification_rate') is not None else 'unavailable'}%\n"
        f"Purchase conversion: {report.get('purchase_conversion_rate') if report.get('purchase_conversion_rate') is not None else 'unavailable'}%\n"
        f"Qualifying revenue: {escape(revenue)}\nPending validation: {report.get('pending_validation',0)} · Pending approval: {report.get('pending_approval',0)}\n"
        f"Approved liabilities: {escape(liabilities)} · Rewards paid: {escape(paid)}\n"
        f"Withdrawals awaiting review: {report.get('withdrawals_awaiting_review',0)}\nContribution margin: unavailable; no service-cost or payment-fee data is integrated."
    )
    buttons = [[_button("Daily", "refadmin:analytics:day"), _button("Weekly", "refadmin:analytics:week"), _button("Monthly", "refadmin:analytics:month")],
               [_button("Compare Campaigns", "refadmin:compare:0")], _back()]
    await _show(update, text, InlineKeyboardMarkup(buttons))


async def _compare_campaigns(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int) -> None:
    reports = await _services(context)["referrals"].compare_campaigns(page)
    lines = ["<b>Campaign Comparison</b>", "Revenue stays grouped by each campaign currency. Contribution margin is unavailable without delivery-cost and payment-fee data."]
    for row in reports:
        lines.append(
            f"\n<b>{escape(str(row.get('campaign_name')))}</b> · {escape(str(row.get('status')))}\n"
            f"Starts {row.get('attributed_bot_starts',0)} · Qualified {row.get('qualified_referrals',0)} · Paying {row.get('paying_customers',0)}\n"
            f"Purchase conversion {row.get('purchase_conversion_rate') if row.get('purchase_conversion_rate') is not None else 'unavailable'}% · Revenue {row.get('qualifying_revenue',0)} {escape(str(row.get('currency')))}\n"
            f"Earned {row.get('reward_earned',0)} · Liability {row.get('reward_liability',0)} · Paid {row.get('reward_paid',0)} · Budget use {row.get('budget_consumption_percent') if row.get('budget_consumption_percent') is not None else 'unavailable'}%\n"
            f"Period {escape(str(row.get('campaign_start_at',''))[:10])} to {escape(str(row.get('campaign_end_at',''))[:10])}"
        )
    if not reports:
        lines.append("No campaigns to compare.")
    buttons: list[list[InlineKeyboardButton]] = []
    if page:
        buttons.append([_button("Previous", f"refadmin:compare:{page-1}")])
    if len(reports) == 6:
        buttons.append([_button("Next", f"refadmin:compare:{page+1}")])
    buttons.append(_back())
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _show_participants(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int) -> None:
    service = _services(context)["referrals"]
    rows = await service.participants(page)
    buttons: list[list[InlineKeyboardButton]] = []
    lines = ["<b>Referral Participants</b>"]
    for row in rows:
        lines.append(f"Telegram user <code>{row['telegram_user_id']}</code> · {escape(row['status'])} · code <code>{escape(row['referral_code'])}</code>")
    if not rows:
        lines.append("No participants yet.")
    if page:
        buttons.append([_button("Previous", f"refadmin:participants:{page-1}")])
    if len(rows) == 8:
        buttons.append([_button("Next", f"refadmin:participants:{page+1}")])
    buttons.append(_back())
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _show_ledger(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int) -> None:
    rows = await _services(context)["referrals"].ledger_events(page)
    lines = ["<b>Reward Ledger · Append-only history</b>"]
    for row in rows:
        lines.append(f"{escape(row['transaction_type'])} · {escape(str(row['amount']))} {escape(row['currency'])} · {escape(row['balance_bucket'])} · participant <code>{str(row['participant_id'])[:8]}</code>")
    if not rows:
        lines.append("No ledger transactions yet.")
    buttons: list[list[InlineKeyboardButton]] = [[_button("Pending Reward Approvals", "refadmin:rewards:0")]]
    if page:
        buttons.append([_button("Previous", f"refadmin:ledger:{page-1}")])
    if len(rows) == 8:
        buttons.append([_button("Next", f"refadmin:ledger:{page+1}")])
    buttons.append(_back())
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _show_reward_queue(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int) -> None:
    rows = await _services(context)["referrals"].list_rewards("PENDING_APPROVAL", page)
    lines = ["<b>Rewards Awaiting Approval</b>"]
    buttons: list[list[InlineKeyboardButton]] = []
    for row in rows:
        lines.append(f"{escape(str(row['reward_amount']))} {escape(row['currency'])} · <code>{str(row['id'])[:8]}</code> · risk {escape(row['risk_status'])}")
        buttons.append([_button(f"Review {row['reward_amount']} {row['currency']}", f"refadmin:reward:{row['id']}")])
    if not rows:
        lines.append("No reward approvals are waiting.")
    if page:
        buttons.append([_button("Previous", f"refadmin:rewards:{page-1}")])
    if len(rows) == 8:
        buttons.append([_button("Next", f"refadmin:rewards:{page+1}")])
    buttons.append(_back())
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _show_withdrawals(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int) -> None:
    rows = await _services(context)["referrals"].withdrawals(page=page)
    lines = ["<b>Withdrawal Requests</b>"]
    buttons: list[list[InlineKeyboardButton]] = []
    for row in rows:
        lines.append(f"{escape(str(row['requested_amount']))} {escape(row['currency'])} · {escape(row['status'])} · user <code>{row.get('telegram_user_id','')}</code> · {escape(row.get('payout_details_masked',''))}")
        buttons.append([_button(f"Review {str(row['id'])[:8]}", f"refadmin:withdrawal:{row['id']}")])
    if not rows:
        lines.append("No withdrawal requests.")
    if page:
        buttons.append([_button("Previous", f"refadmin:withdrawals:{page-1}")])
    if len(rows) == 6:
        buttons.append([_button("Next", f"refadmin:withdrawals:{page+1}")])
    buttons.append(_back())
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _withdrawal_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, withdrawal_id: UUID) -> None:
    row = await _services(context)["referrals"].withdrawal(withdrawal_id)
    if not row:
        raise ValueError("Withdrawal request not found.")
    text = (
        f"<b>Withdrawal Request</b> <code>{withdrawal_id}</code>\n"
        f"Amount: {escape(str(row['requested_amount']))} {escape(row['currency'])}\nStatus: {escape(row['status'])}\n"
        f"Available balance at request: {escape(str(row.get('available_balance_at_request', 'unknown')))} {escape(row['currency'])}\n"
        f"Method: {escape(row['payout_method'])}\nPayout details: {escape(row['payout_details_masked'])}\n"
        f"Requested: {escape(str(row['created_at'])[:16])}"
    )
    buttons: list[list[InlineKeyboardButton]] = [[_button("Send full details to my private chat", f"refadmin:details:{withdrawal_id}")]]
    if row["status"] in {"RESERVED", "UNDER_REVIEW"}:
        buttons.append([_button("Approve", f"refadmin:wconfirm:APPROVE:{withdrawal_id}"), _button("Reject", f"refadmin:wconfirm:REJECT:{withdrawal_id}")])
    if row["status"] == "APPROVED":
        buttons.append([_button("Mark Paid", f"refadmin:wconfirm:PAID:{withdrawal_id}")])
    buttons.append([_button("Withdrawal queue", "refadmin:withdrawals:0")])
    await _show(update, text, InlineKeyboardMarkup(buttons))


async def _show_risks(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int) -> None:
    rows = await _services(context)["referrals"].risk_events(page)
    lines = ["<b>Suspicious Activity · Manual Review</b>"]
    buttons: list[list[InlineKeyboardButton]] = []
    for row in rows:
        lines.append(f"{escape(row['risk_type'])} · {escape(row['severity'])} · user <code>{row.get('referred_telegram_user_id') or 'unknown'}</code> · <code>{str(row['id'])[:8]}</code>")
        buttons.extend([[
            _button("Clear", f"refadmin:riskdecision:CLEAR:{row['id']}"),
            _button("Confirm violation", f"refadmin:riskdecision:CONFIRM_VIOLATION:{row['id']}"),
        ]])
    if not rows:
        lines.append("No open risk events.")
    if page:
        buttons.append([_button("Previous", f"refadmin:risks:{page-1}")])
    if len(rows) == 8:
        buttons.append([_button("Next", f"refadmin:risks:{page+1}")])
    buttons.append(_back())
    await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _show_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config = _services(context)["config"]
    configured = bool(config.referral_payout_encryption_key.get_secret_value())
    text = (
        "<b>Referral Settings</b>\n"
        f"Default currency for new campaigns: {escape(config.default_referral_currency)}\n"
        f"Attribution policy: {escape(config.default_referral_attribution_policy)}\n"
        f"Maximum commission rate: {config.max_referral_reward_percentage:g}%\n"
        f"Reward review default: {'required' if config.referral_reward_review_required else 'not required'}\n"
        "Withdrawal review: administrator approval and manual payment recording are always required.\n"
        f"Suspicious activity review: {'enabled' if config.referral_risk_review_enabled else 'disabled'}\n"
        f"Payout detail encryption: {'configured' if configured else 'missing; withdrawals are disabled'}\n"
        "Campaign-specific reward and budget rules are stored in Supabase and are never changed by AI."
    )
    await _show(update, text, InlineKeyboardMarkup([_back()]))


async def _campaign_wizard_save(update: Update, context: ContextTypes.DEFAULT_TYPE, activate: bool) -> None:
    action = context.user_data.get("pending_action")
    if not isinstance(action, dict) or action.get("kind") != "referral_campaign_wizard":
        raise ValueError("This campaign preview expired. Start a new campaign.")
    draft = ReferralCampaignDraft.model_validate(action.get("draft", {}))
    service = _services(context)["referrals"]
    saved = await service.create_campaign(draft, update.effective_user.id, UUID(action["idempotency_key"]))
    context.user_data.pop("pending_action", None)
    if activate:
        saved = await service.activate_campaign(UUID(saved["id"]), update.effective_user.id)
    label = "activated" if saved["status"] == "ACTIVE" else saved["status"].lower()
    await _show(update, f"Campaign <b>{escape(saved['name'])}</b> saved as {escape(label)}.", InlineKeyboardMarkup([
        [_button("Open campaign", f"refadmin:campaign:{saved['id']}")], _back(),
    ]))


async def _campaign_promotion(update: Update, context: ContextTypes.DEFAULT_TYPE, campaign_id: UUID, purpose: str) -> None:
    service = _services(context)["referrals"]
    campaign = await service.campaign(campaign_id)
    if not campaign or campaign.get("status") != "ACTIVE" or not await service.can_promote(campaign_id):
        await _show(update, "This campaign is paused, expired, exhausted, or has reached its promotion limit. No draft was generated.", InlineKeyboardMarkup([[_button("Campaign", f"refadmin:campaign:{campaign_id}")], _back()]))
        return
    objectives = {
        "announcement": "Write the initial campaign announcement.",
        "faq": "Explain the referral program in a concise FAQ post.",
        "reminder": "Write a campaign reminder without overstating earnings.",
    }
    if purpose not in objectives:
        raise ValueError("Unknown campaign promotion type.")
    from app.ai.schemas import GenerationRequest

    context_data = service.campaign_content_context(campaign)
    await _show(update, "Generating a review draft with the active AI provider. It will not publish automatically.", InlineKeyboardMarkup([[_button("Campaign", f"refadmin:campaign:{campaign_id}")]]))
    drafts = await _services(context)["generator"].generate(GenerationRequest(
        topic=f"{objectives[purpose]} Campaign: {campaign['name']}",
        category="referral_campaigns", objective=objectives[purpose], alternatives=1,
        campaign_id=campaign_id, campaign_context=context_data,
    ), update.effective_user.id)
    saved = drafts[0]
    await _show(update, f"Campaign post created as draft <code>{saved['id']}</code>. Review and approve it in the existing Content Pipeline.", InlineKeyboardMarkup([
        [_button("Open content pipeline", "mkt:pipeline:0")], [_button("Campaign", f"refadmin:campaign:{campaign_id}")],
    ]))


async def _withdrawal_amount_input(update: Update, context: ContextTypes.DEFAULT_TYPE, action: dict[str, Any], raw: str) -> None:
    try:
        amount = Decimal(raw)
        if amount <= 0:
            raise ValueError
    except (InvalidOperation, ValueError):
        await reply_localized(update.effective_message, "Send a positive decimal amount, for example 250.00.", update.effective_user.id if update.effective_user else None)
        return
    row = action["dashboard"]
    available = Decimal(str(row.get("available_balance") or 0))
    minimum = Decimal(str(row.get("minimum_withdrawal_amount") or 0))
    if amount < minimum or amount > available:
        await reply_localized(update.effective_message, f"Enter an amount from {minimum} to {available} {row['currency']}.", update.effective_user.id if update.effective_user else None)
        return
    action.update({"amount": str(amount), "kind": "referral_withdrawal_details", "idempotency_key": str(uuid4())})
    context.user_data["pending_action"] = action
    await reply_localized(update.effective_message, "Send `payment method | account or phone details`. Do not send a PIN, password, or authorization code. Details are encrypted before they are saved.", update.effective_user.id if update.effective_user else None, parse_mode="Markdown")


async def _withdrawal_details_input(update: Update, context: ContextTypes.DEFAULT_TYPE, action: dict[str, Any], raw: str) -> None:
    if update.effective_chat.type != "private":
        await reply_localized(update.effective_message, "For privacy, submit payout details in a private chat with this bot.", update.effective_user.id if update.effective_user else None)
        return
    parts = raw.split("|", 1)
    if len(parts) != 2 or not parts[0].strip():
        await reply_localized(update.effective_message, "Use `payment method | account or phone details`.", update.effective_user.id if update.effective_user else None, parse_mode="Markdown")
        return
    try:
        ciphertext = encrypt_payout_details(parts[1], _services(context)["config"].referral_payout_encryption_key.get_secret_value() or None)
    except ValueError as exc:
        await update.effective_message.reply_text(str(exc))
        return
    try:
        await update.effective_message.delete()
    except TelegramError:
        logger.info("Could not remove the participant's plaintext payout-details message")
    action["kind"] = "referral_withdrawal_confirm"
    action["payout_method"] = parts[0].strip()[:60]
    action["payout_ciphertext"] = ciphertext
    action["payout_masked"] = mask_payout_details(parts[1])
    context.user_data["pending_action"] = action
    await reply_localized(update.effective_message,
        f"Confirm a request for {action['amount']} {action['dashboard']['currency']} via {escape(action['payout_method'])} ({escape(action['payout_masked'])})? Funds are reserved only after confirmation.",
        update.effective_user.id if update.effective_user else None,
        reply_markup=InlineKeyboardMarkup([[_button("Confirm request", "ref:withdraw-confirm"), _button("Cancel", "ref:withdraw-cancel")]]),
        parse_mode="HTML",
    )


async def _withdrawal_admin_reason(update: Update, context: ContextTypes.DEFAULT_TYPE, action: dict[str, Any], raw: str) -> None:
    if not raw or len(raw) > 500:
        await update.effective_message.reply_text("Enter a reason between 1 and 500 characters.")
        return
    row = await _services(context)["referrals"].decide_withdrawal(UUID(action["withdrawal_id"]), "REJECT", update.effective_user.id, reason=raw)
    context.user_data.pop("pending_action", None)
    try:
        await context.bot.send_message(chat_id=action["telegram_user_id"], text=f"Your withdrawal request was declined. Reason: {raw[:300]}")
    except TelegramError:
        logger.info("Could not notify a referral participant about a withdrawal decision")
    await update.effective_message.reply_text(f"Withdrawal {row['id']} rejected and reserved funds released.")


async def _withdrawal_payment_reference(update: Update, context: ContextTypes.DEFAULT_TYPE, action: dict[str, Any], raw: str) -> None:
    if not 2 <= len(raw) <= 160:
        await update.effective_message.reply_text("Send the verified manual payment reference (2 to 160 characters).")
        return
    row = await _services(context)["referrals"].decide_withdrawal(UUID(action["withdrawal_id"]), "PAID", update.effective_user.id, payment_reference=raw)
    context.user_data.pop("pending_action", None)
    try:
        await context.bot.send_message(chat_id=action["telegram_user_id"], text=f"Your withdrawal was marked paid. Amount: {row['requested_amount']} {row['currency']}.")
    except TelegramError:
        logger.info("Could not notify a referral participant about a payout")
    await update.effective_message.reply_text("Payout recorded in the reward ledger.")


async def _risk_review_input(update: Update, context: ContextTypes.DEFAULT_TYPE, action: dict[str, Any], raw: str) -> None:
    if not 2 <= len(raw) <= 500:
        await update.effective_message.reply_text("Enter a review reason from 2 to 500 characters.")
        return
    row = await _services(context)["referrals"].resolve_risk(UUID(action["event_id"]), action["outcome"], update.effective_user.id, raw)
    context.user_data.pop("pending_action", None)
    await update.effective_message.reply_text(f"Risk event marked {row['status'].lower()}. Review saved to the audit log.")


async def referral_customer_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not update.effective_user:
        return
    if update.effective_chat.type != "private":
        await query.answer(translate("Open a private chat with the bot to view referral details.", update.effective_user.id), show_alert=True)
        return
    await query.answer()
    context.user_data.pop("customer_dashboard_pending", None)
    context.user_data.pop("wallet_pending", None)
    data = query.data or ""
    if _services(context)["config"].demo_mode:
        await _show_customer_dashboard(update, context)
        return
    try:
        if data == "ref:home":
            await _show_customer_dashboard(update, context)
        elif data == "ref:rules":
            campaigns = await _services(context)["referrals"].active_campaigns()
            lines = ["<b>Referral Rules</b>", "A Telegram bot start records an attributed user, not a sale or payable reward. Rewards require a genuine, server-verified qualifying payment. Attribution follows the first valid referral and cannot be overwritten."]
            buttons: list[list[InlineKeyboardButton]] = []
            for campaign in campaigns[:6]:
                lines.append(f"\n<b>{escape(campaign['name'])}</b> · {_display_campaign_reward(campaign)}\nMinimum purchase: {campaign['minimum_qualifying_amount']} {escape(campaign['currency'])} · Minimum withdrawal: {campaign['minimum_withdrawal_amount']} {escape(campaign['currency'])}")
                buttons.append([_button(f"View terms: {campaign['name'][:30]}", f"ref:join:{campaign['id']}")])
            if not campaigns:
                lines.append("\nThere are no active campaigns right now.")
            buttons.append([_button("Dashboard", "ref:home")])
            await _show(update, "\n".join(lines), InlineKeyboardMarkup(buttons))
        elif data.startswith("ref:join:"):
            campaign_id = UUID(data.split(":", 2)[2])
            campaign = await _services(context)["referrals"].campaign(campaign_id)
            if not campaign or campaign.get("status") != "ACTIVE":
                raise ValueError("That campaign is not currently open.")
            text = (
                f"<b>{escape(campaign['name'])}</b>\n{escape(campaign['description'])}\n"
                f"Reward: {_display_campaign_reward(campaign)}\nMinimum qualifying purchase: {campaign['minimum_qualifying_amount']} {escape(campaign['currency'])}\n"
                f"Minimum withdrawal: {campaign['minimum_withdrawal_amount']} {escape(campaign['currency'])}\n"
                f"Period: {escape(str(campaign['campaign_start_at'])[:16])} to {escape(str(campaign['campaign_end_at'])[:16])}\n"
                "Full terms are displayed in the next message. Join voluntarily by accepting these terms. A referral start does not create a reward."
            )
            await _show(update, text, InlineKeyboardMarkup([[_button("I agree and join", f"ref:accept:{campaign_id}")], [_button("Back", "ref:home")]]))
            await _send_full_terms(update, "Full campaign participant terms:", campaign["terms"])
        elif data.startswith("ref:accept:"):
            campaign_id = UUID(data.split(":", 2)[2])
            person = await _services(context)["referrals"].accept_campaign_terms(update.effective_user.id, campaign_id)
            try:
                me = await context.bot.get_me()
                link = f"https://t.me/{me.username}?start=ref_{person['referral_code']}" if me.username else None
            except TelegramError:
                link = None
            text = f"You joined the campaign. Your unique code is <code>{escape(person['referral_code'])}</code>."
            buttons: list[list[InlineKeyboardButton]] = []
            if link:
                text += f"\nYour referral link:\n<code>{escape(link)}</code>"
                buttons.append([InlineKeyboardButton("Share referral link", url=link)])
            buttons.append([_button("My referral dashboard", "ref:home")])
            await _show(update, text, InlineKeyboardMarkup(buttons))
        elif data.startswith("ref:history:"):
            await _show_history(update, context, int(data.split(":", 2)[2]))
        elif data.startswith("ref:rewards:"):
            await _show_history(update, context, int(data.split(":", 2)[2]), rewards=True)
        elif data == "ref:withdraw-menu":
            await _withdrawal_menu(update, context)
        elif data.startswith("ref:withdraw:"):
            if update.effective_chat.type != "private":
                raise ValueError("Withdrawal details can only be submitted in a private bot chat.")
            if not _services(context)["config"].referral_payout_encryption_key.get_secret_value():
                raise ValueError("Withdrawals are not configured yet. Contact the administrator; payout details cannot currently be accepted securely.")
            participant_id = UUID(data.split(":", 2)[2])
            row = next((item for item in await _services(context)["referrals"].dashboard(update.effective_user.id) if item["participant_id"] == str(participant_id)), None)
            if not row:
                raise ValueError("Referral balance not found.")
            context.user_data["pending_action"] = {"kind": "referral_withdrawal_amount", "participant_id": str(participant_id), "dashboard": row}
            await _show(update, f"Available: {escape(str(row['available_balance']))} {escape(row['currency'])}. Minimum: {escape(str(row['minimum_withdrawal_amount']))} {escape(row['currency'])}. Send the amount you want to request.", InlineKeyboardMarkup([[_button("Cancel", "ref:withdraw-cancel")]]))
        elif data == "ref:withdraw-confirm":
            action = context.user_data.get("pending_action")
            if not isinstance(action, dict) or action.get("kind") != "referral_withdrawal_confirm":
                raise ValueError("Withdrawal confirmation expired. Start again.")
            saved = await _services(context)["referrals"].request_withdrawal_encrypted(
                UUID(action["participant_id"]), update.effective_user.id, Decimal(action["amount"]), action["dashboard"]["currency"],
                action["payout_method"], action["payout_ciphertext"], action["payout_masked"], UUID(action["idempotency_key"]),
            )
            context.user_data.pop("pending_action", None)
            for admin_id in _services(context)["config"].admin_ids:
                try:
                    await context.bot.send_message(chat_id=admin_id, text=f"New manual referral withdrawal: {saved['requested_amount']} {saved['currency']} · request {saved['id']} · payout details {saved['payout_details_masked']}.")
                except TelegramError:
                    logger.info("Unable to notify an administrator about a referral withdrawal")
            await _show(update, f"Withdrawal request received. Request ID: <code>{saved['id']}</code>. The balance is reserved while an administrator reviews it.", InlineKeyboardMarkup([[_button("My rewards", "ref:home")]]))
        elif data == "ref:withdraw-cancel":
            context.user_data.pop("pending_action", None)
            await _show(update, "Withdrawal request cancelled. No balance was reserved.", InlineKeyboardMarkup([[_button("Dashboard", "ref:home")]]))
        else:
            await _show(update, "That referral action expired. Reopen /referrals.", InlineKeyboardMarkup([[_button("Referral dashboard", "ref:home")]]))
    except (ValueError, InvalidOperation) as exc:
        await _show(update, escape(str(exc)), InlineKeyboardMarkup([[_button("Referral dashboard", "ref:home")]]))
    except Exception as exc:
        logger.exception("Referral participant action failed", extra={"action_prefix": data.split(":", 2)[:2]})
        await _show(update, "The referral action could not be completed. Try again later or contact support.", InlineKeyboardMarkup([[_button("Referral dashboard", "ref:home")]]))


async def referral_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, _services(context)["config"].admin_ids):
        return
    query = update.callback_query
    if not query:
        return
    if update.effective_chat.type != "private":
        await query.answer("Open a private chat to manage referral information.", show_alert=True)
        return
    await query.answer()
    data = query.data or ""
    try:
        service = _services(context)["referrals"]
        if data == "refadmin:home":
            context.user_data.pop("pending_action", None)
            await _show(update, "<b>Referral Management</b>\nOnly verified backend payment events can create rewards.", _admin_home_keyboard())
        elif data == "refadmin:create":
            await _begin_campaign_wizard(update, context)
        elif data.startswith("refadmin:list:"):
            _, _, status, page = data.split(":", 3)
            await _campaigns(update, context, status, int(page))
        elif data.startswith("refadmin:campaign:"):
            await _campaign_details(update, context, UUID(data.split(":", 2)[2]))
        elif data == "refadmin:wizard_type:FIXED" or data == "refadmin:wizard_type:PERCENTAGE":
            action = context.user_data.get("pending_action")
            if not isinstance(action, dict) or action.get("kind") != "referral_campaign_wizard" or action.get("step") != "reward_type":
                raise ValueError("Campaign wizard expired. Start again.")
            reward_type = data.rsplit(":", 1)[1]
            action["draft"]["reward_type"] = reward_type
            action["step"] = "reward_value"
            await _show(update, _STEP_PROMPTS["reward_value"])
        elif data == "refadmin:wizard_edit":
            action = context.user_data.get("pending_action")
            if not isinstance(action, dict) or action.get("kind") != "referral_campaign_wizard":
                raise ValueError("Campaign wizard expired.")
            buttons = [[_button("Edit " + field.replace("_", " ")[:24], f"refadmin:wedit:{field}")]
                       for field in _CAMPAIGN_STEPS]
            buttons.append([_button("Back to preview", "refadmin:wizard_preview")])
            await _show(update, "Choose a field to edit, or return to the preview.", InlineKeyboardMarkup(buttons))
        elif data.startswith("refadmin:wedit:"):
            field = data.split(":", 2)[2]
            action = context.user_data.get("pending_action")
            if not isinstance(action, dict) or action.get("kind") != "referral_campaign_wizard" or field not in _STEP_PROMPTS:
                raise ValueError("Campaign wizard expired or field is invalid.")
            action["step"] = field
            if field == "reward_type":
                await _show(update, _STEP_PROMPTS[field], InlineKeyboardMarkup([
                    [_button("Fixed reward", "refadmin:wizard_type:FIXED"), _button("Percentage commission", "refadmin:wizard_type:PERCENTAGE")],
                    [_button("Back to preview", "refadmin:wizard_preview")],
                ]))
            else:
                await _show(update, _STEP_PROMPTS[field], InlineKeyboardMarkup([[_button("Back to preview", "refadmin:wizard_preview")]]))
        elif data == "refadmin:wizard_preview":
            action = context.user_data.get("pending_action")
            if not isinstance(action, dict) or action.get("kind") != "referral_campaign_wizard":
                raise ValueError("Campaign wizard expired.")
            model = ReferralCampaignDraft.model_validate(action["draft"])
            action["step"] = "preview"
            await _show_campaign_preview(update, context, action, model)
        elif data == "refadmin:wizard_save":
            await _campaign_wizard_save(update, context, False)
        elif data == "refadmin:wizard_activate":
            await _campaign_wizard_save(update, context, True)
        elif data == "refadmin:wizard_cancel":
            context.user_data.pop("pending_action", None)
            await _show(update, "Campaign creation cancelled; no campaign was saved.", _admin_home_keyboard())
        elif data.startswith("refadmin:activate:"):
            campaign_id = UUID(data.split(":", 2)[2])
            row = await service.campaign(campaign_id)
            if not row or row.get("status") != "DRAFT":
                raise ValueError("Only a draft campaign can be activated.")
            await _show(update, f"Activate <b>{escape(row['name'])}</b> using the terms in its preview? This only activates referrals. It does not publish promotional content.", InlineKeyboardMarkup([
                [_button("Confirm activation", f"refadmin:activate_confirm:{campaign_id}")], [_button("Cancel", f"refadmin:campaign:{campaign_id}")],
            ]))
        elif data.startswith("refadmin:activate_confirm:"):
            campaign_id = UUID(data.split(":", 2)[2])
            row = await service.activate_campaign(campaign_id, update.effective_user.id)
            await _show(update, f"Campaign <b>{escape(row['name'])}</b> status: {escape(row['status'])}. Promotional posts still require content approval.", InlineKeyboardMarkup([[_button("Open campaign", f"refadmin:campaign:{campaign_id}")], _back()]))
        elif data.startswith("refadmin:status:"):
            _, _, raw_id, status = data.split(":", 3)
            row = await service.set_campaign_status(UUID(raw_id), status, update.effective_user.id)
            await _show(update, f"Campaign status updated to {escape(row['status'])}.", InlineKeyboardMarkup([[_button("Open campaign", f"refadmin:campaign:{raw_id}")], _back()]))
        elif data.startswith("refadmin:edit:"):
            campaign_id = UUID(data.split(":", 2)[2])
            context.user_data["pending_action"] = {"kind": "referral_campaign_edit_json", "campaign_id": str(campaign_id)}
            await _show(update, "Send a JSON object containing the fields to update on this DRAFT campaign. Example: <code>{\"name\":\"New title\",\"minimum_withdrawal_amount\":\"200.00\"}</code>", InlineKeyboardMarkup([[_button("Cancel", f"refadmin:campaign:{campaign_id}")]]))
        elif data.startswith("refadmin:promo:"):
            _, _, raw_id, purpose = data.split(":", 3)
            await _campaign_promotion(update, context, UUID(raw_id), purpose)
        elif data.startswith("refadmin:report:"):
            await _campaign_report(update, context, UUID(data.split(":", 2)[2]))
        elif data.startswith("refadmin:analytics:"):
            await _show_analytics(update, context, data.split(":", 2)[2])
        elif data.startswith("refadmin:compare:"):
            await _compare_campaigns(update, context, int(data.split(":", 2)[2]))
        elif data.startswith("refadmin:participants:"):
            await _show_participants(update, context, int(data.split(":", 2)[2]))
        elif data.startswith("refadmin:ledger:"):
            await _show_ledger(update, context, int(data.split(":", 2)[2]))
        elif data.startswith("refadmin:rewards:"):
            await _show_reward_queue(update, context, int(data.split(":", 2)[2]))
        elif data.startswith("refadmin:reward:"):
            reward_id = UUID(data.split(":", 2)[2])
            row = next((item for item in await service.list_rewards("PENDING_APPROVAL", 0, 100) if item["id"] == str(reward_id)), None)
            if not row:
                raise ValueError("Pending reward was not found.")
            await _show(update, f"Approve {escape(str(row['reward_amount']))} {escape(row['currency'])}? Risk status: {escape(row['risk_status'])}. Approval adds it to the participant's available ledger balance.", InlineKeyboardMarkup([[_button("Confirm reward approval", f"refadmin:reward_confirm:{reward_id}")], [_button("Reward queue", "refadmin:rewards:0")]]))
        elif data.startswith("refadmin:reward_confirm:"):
            reward_id = UUID(data.split(":", 2)[2])
            row = await service.approve_reward(reward_id, update.effective_user.id)
            participant = await service.participant_by_id(UUID(row["participant_id"]))
            if participant:
                try:
                    await context.bot.send_message(chat_id=participant["telegram_user_id"], text=f"Your referral reward was approved: {row['reward_amount']} {row['currency']}.")
                except TelegramError:
                    logger.info("Could not notify a referral participant about an approved reward")
            await _show(update, f"Reward approved and credited: {row['reward_amount']} {row['currency']}.", InlineKeyboardMarkup([[_button("Reward queue", "refadmin:rewards:0")], _back()]))
        elif data.startswith("refadmin:withdrawals:"):
            await _show_withdrawals(update, context, int(data.split(":", 2)[2]))
        elif data.startswith("refadmin:withdrawal:"):
            await _withdrawal_detail(update, context, UUID(data.split(":", 2)[2]))
        elif data.startswith("refadmin:details:"):
            if update.effective_chat.type != "private":
                await query.answer("Use the bot in a private chat to receive sensitive payout details.", show_alert=True)
                return
            details = await service.private_payout_details(UUID(data.split(":", 2)[2]), update.effective_user.id)
            await context.bot.send_message(chat_id=update.effective_user.id, text=f"Payout details (restricted):\n<code>{escape(details)}</code>", parse_mode="HTML")
            await query.answer("Sent to this private chat.")
        elif data.startswith("refadmin:wconfirm:"):
            _, _, decision, raw_id = data.split(":", 3)
            withdrawal_id = UUID(raw_id)
            row = await service.withdrawal(withdrawal_id)
            if not row:
                raise ValueError("Withdrawal request not found.")
            if decision == "REJECT":
                context.user_data["pending_action"] = {"kind": "referral_admin_withdrawal_reason", "withdrawal_id": raw_id, "telegram_user_id": row.get("telegram_user_id")}
                await _show(update, "Send the rejection reason. The reserved funds will be released transactionally.", InlineKeyboardMarkup([[_button("Cancel", f"refadmin:withdrawal:{raw_id}")]]))
            elif decision == "APPROVE":
                await _show(update, f"Approve the reserved withdrawal of {escape(str(row['requested_amount']))} {escape(row['currency'])}?", InlineKeyboardMarkup([[_button("Confirm approval", f"refadmin:wapprove:{raw_id}")], [_button("Cancel", f"refadmin:withdrawal:{raw_id}")]]))
            elif decision == "PAID":
                await _show(update, f"Confirm that {escape(str(row['requested_amount']))} {escape(row['currency'])} has been paid manually. You will enter the payment reference next.", InlineKeyboardMarkup([[_button("Continue to payment reference", f"refadmin:wpay:{raw_id}")], [_button("Cancel", f"refadmin:withdrawal:{raw_id}")]]))
        elif data.startswith("refadmin:wapprove:"):
            withdrawal_id = UUID(data.split(":", 2)[2])
            await service.decide_withdrawal(withdrawal_id, "APPROVE", update.effective_user.id)
            row = await service.withdrawal(withdrawal_id)
            user_id = row.get("telegram_user_id") if row else None
            if user_id:
                try:
                    await context.bot.send_message(chat_id=user_id, text="Your referral withdrawal was approved. The manual payout is still pending.")
                except TelegramError:
                    pass
            await _show(update, "Withdrawal approved. Record the manual payment only after it is verified.", InlineKeyboardMarkup([[_button("Withdrawal queue", "refadmin:withdrawals:0")], _back()]))
        elif data.startswith("refadmin:wpay:"):
            withdrawal_id = UUID(data.split(":", 2)[2])
            row = await service.withdrawal(withdrawal_id)
            if not row:
                raise ValueError("Withdrawal request not found.")
            user_id = row.get("telegram_user_id")
            context.user_data["pending_action"] = {"kind": "referral_admin_payment_reference", "withdrawal_id": str(withdrawal_id), "telegram_user_id": user_id}
            await _show(update, "Send the confirmed manual payment reference. This action records the payout in the ledger.", InlineKeyboardMarkup([[_button("Cancel", f"refadmin:withdrawal:{withdrawal_id}")]]))
        elif data.startswith("refadmin:risks:"):
            await _show_risks(update, context, int(data.split(":", 2)[2]))
        elif data.startswith("refadmin:riskdecision:"):
            _, _, outcome, raw_id = data.split(":", 3)
            if outcome not in {"CLEAR", "CONFIRM_VIOLATION"}:
                raise ValueError("Invalid risk decision.")
            context.user_data["pending_action"] = {"kind": "referral_admin_risk_reason", "event_id": raw_id, "outcome": outcome}
            await _show(update, f"Send a reason for marking this risk event {outcome.replace('_',' ').lower()}.", InlineKeyboardMarkup([[_button("Cancel", "refadmin:risks:0")]]))
        elif data == "refadmin:settings":
            await _show_settings(update, context)
        else:
            await _show(update, "This referral menu action expired. Reopen referral management.", _admin_home_keyboard())
    except (ValueError, KeyError, InvalidOperation) as exc:
        await _show(update, escape(str(exc)), InlineKeyboardMarkup([_back()]))
    except Exception as exc:
        logger.exception("Referral administrator action failed", extra={"callback_prefix": data.split(":",2)[:2]})
        await _show(update, "Referral action failed. Check the database migration and try again.", InlineKeyboardMarkup([_back()]))


def register_referral_handlers(application: Application) -> None:
    application.add_handler(CommandHandler("referrals", start_referrals_command))
    application.add_handler(CommandHandler("referraladmin", referral_admin_command))
    application.add_handler(CallbackQueryHandler(referral_admin_callback, pattern=r"^refadmin:"))
    application.add_handler(CallbackQueryHandler(referral_customer_callback, pattern=r"^ref:"))
