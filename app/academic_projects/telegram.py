from __future__ import annotations

import logging
from calendar import month_name, monthrange
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from html import escape
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

from app.academic_projects.repository import AcademicProjectRepository
from app.i18n import reply_localized, set_cached_language, translate, translate_markup

logger = logging.getLogger(__name__)

PROJECT_TYPES = {
    "assignment": ("Assignment", "ASSIGNMENT"),
    "proposal": ("Research Proposal", "RESEARCH_PROPOSAL"),
    "paper": ("Research Paper", "RESEARCH_PAPER"),
    "lab": ("Lab Report", "LAB_REPORT"),
    "literature": ("Literature Review", "LITERATURE_REVIEW"),
    "thesis": ("Thesis / Dissertation", "THESIS_DISSERTATION"),
    "case": ("Case Study", "CASE_STUDY"),
    "report": ("Project Report", "PROJECT_REPORT"),
    "other": ("Other", "OTHER"),
}
SERVICE_LABELS = {value[1]: value[0] for value in PROJECT_TYPES.values()}
FIXED_ETB_PRICES = {
    "RESEARCH_PROPOSAL": Decimal("2000.00"),
    "RESEARCH_PAPER": Decimal("3000.00"),
}
FIELDS = {
    "project_title": ("Project title", 200, True),
    "course_subject": ("Course / subject", 160, False),
    "university": ("University", 160, False),
    "department": ("Department", 160, False),
    "academic_level": ("Academic level", 100, False),
    "instructions": ("Project instructions", 4000, True),
    "pages_word_count": ("Pages / word count", 80, False),
    "referencing_style": ("Referencing style", 80, False),
    "deadline": ("Deadline", 10, False),
    "additional_notes": ("Additional notes", 2000, False),
}
FIELD_CODES = {
    "project_title": "t",
    "course_subject": "c",
    "university": "u",
    "department": "d",
    "academic_level": "l",
    "instructions": "i",
    "pages_word_count": "w",
    "referencing_style": "r",
    "deadline": "e",
    "additional_notes": "n",
}
FIELD_KEYS_BY_CODE = {value: key for key, value in FIELD_CODES.items()}
ACADEMIC_LEVELS = {
    "diploma": "Diploma / Certificate",
    "degree": "Bachelor's Degree",
    "master": "Master's Degree",
    "phd": "PhD / Doctorate",
}
FILE_CATEGORIES = {
    "instructions": ("CUSTOMER_INSTRUCTIONS", "Customer instructions"),
    "supporting": ("SUPPORTING_MATERIALS", "Supporting materials"),
    "research": ("RESEARCH_DATA", "Research data"),
    "working": ("WORKING_DOCUMENTS", "Working documents"),
    "final": ("FINAL_DELIVERABLES", "Final deliverables"),
    "revision": ("REVISION_DOCUMENTS", "Revision documents"),
}
STATUS_LABELS = {
    "DRAFT": "Draft",
    "SUBMITTED": "Submitted",
    "UNDER_REVIEW": "Under review",
    "QUOTED": "Quotation sent",
    "AWAITING_PAYMENT": "Awaiting payment",
    "PAID": "Payment confirmed",
    "ASSIGNED": "Assigned to a writer",
    "IN_PROGRESS": "In progress",
    "QUALITY_CONTROL": "Quality check",
    "READY_FOR_DELIVERY": "Ready for delivery",
    "DELIVERY_RECONCILIATION": "Delivery needs confirmation",
    "DELIVERED": "Delivered",
    "REVISION_REQUESTED": "Revision requested",
    "COMPLETED": "Completed",
    "CANCELLED": "Cancelled",
}


def _customer_file_keys(project: dict[str, Any]) -> set[str]:
    service_type = str(project.get("service_type") or "").upper()
    if service_type == "RESEARCH_PAPER":
        return {"instructions", "supporting", "research"}
    if service_type == "RESEARCH_PROPOSAL":
        return {"instructions"}
    return {"instructions", "supporting"}


def _file_prompt_label(project: dict[str, Any], key: str) -> str:
    service_type = str(project.get("service_type") or "").upper()
    if key == "supporting":
        return "Proposal document" if service_type == "RESEARCH_PAPER" else "Project file"
    if key == "research":
        return "Recorded research data"
    if key == "instructions":
        return "Upload Instructions"
    return FILE_CATEGORIES.get(key, ("", "Project file"))[1]


def _file_category_label(project: dict[str, Any] | None, category: str) -> str:
    service_type = str((project or {}).get("service_type") or "").upper()
    if category == "SUPPORTING_MATERIALS":
        return "Proposal document" if service_type == "RESEARCH_PAPER" else "Project file"
    if category == "RESEARCH_DATA":
        return "Recorded research data"
    return category.replace("_", " ").title()


def _fixed_coin_cost(service_type: str, etb_per_coin: Decimal | None) -> Decimal | None:
    fixed_etb = FIXED_ETB_PRICES.get(service_type.upper())
    if not fixed_etb or not etb_per_coin or etb_per_coin <= 0:
        return None
    # Wallet balances have two decimal places; round up so the ETB price is covered.
    return (fixed_etb / etb_per_coin * 100).to_integral_value(rounding=ROUND_CEILING) / Decimal("100")


def _has_customer_instructions(project: dict[str, Any], files: list[dict[str, Any]]) -> bool:
    return bool(str(project.get("instructions") or "").strip()) or any(
        file.get("category") == "CUSTOMER_INSTRUCTIONS" for file in files
    )


def _skipped_items(project: dict[str, Any]) -> set[str]:
    values = project.get("skipped_fields") or []
    return {str(value) for value in values} if isinstance(values, (list, tuple, set)) else set()


def _skipped_labels(project: dict[str, Any]) -> list[str]:
    labels = [FIELDS[key][0] for key in FIELDS if key in _skipped_items(project)]
    if "file:supporting" in _skipped_items(project):
        service_type = str(project.get("service_type") or "").upper()
        labels.append("Proposal document" if service_type == "RESEARCH_PAPER" else "Project file")
    if "file:research" in _skipped_items(project):
        labels.append("Recorded research data")
    return labels


def _missing_required_items(project: dict[str, Any], files: list[dict[str, Any]]) -> list[str]:
    service_type = str(project.get("service_type") or "").upper()
    skipped = _skipped_items(project)
    missing: list[str] = []
    has_supporting_file = any(file.get("category") == "SUPPORTING_MATERIALS" for file in files)
    has_research_data = any(file.get("category") == "RESEARCH_DATA" for file in files)

    if service_type == "RESEARCH_PROPOSAL":
        if not str(project.get("project_title") or "").strip() and "project_title" not in skipped:
            missing.append("Project title")
        if not str(project.get("academic_level") or "").strip() and "academic_level" not in skipped:
            missing.append("Academic level")
        if not project.get("deadline") and "deadline" not in skipped:
            missing.append("Deadline")
    elif service_type == "RESEARCH_PAPER":
        if not has_supporting_file and "file:supporting" not in skipped:
            missing.append("Proposal document")
        if not has_research_data and "file:research" not in skipped:
            missing.append("Recorded data")
        if not project.get("deadline") and "deadline" not in skipped:
            missing.append("Deadline")
        if not str(project.get("academic_level") or "").strip() and "academic_level" not in skipped:
            missing.append("Academic level")
    elif not has_supporting_file and "file:supporting" not in skipped:
        missing.append("Project file")

    if not _has_customer_instructions(project, files) and "instructions" not in skipped:
        missing.append("Project instructions")
    return missing


def _draft_field_keys(project: dict[str, Any]) -> tuple[str, ...]:
    service_type = str(project.get("service_type") or "").upper()
    if service_type == "RESEARCH_PROPOSAL":
        return ("project_title", "deadline", "academic_level", "instructions")
    if service_type == "RESEARCH_PAPER":
        return ("deadline", "academic_level", "instructions")
    return ("instructions",)


def _local_today(context: ContextTypes.DEFAULT_TYPE) -> date:
    timezone_name = _services(context)["config"].default_timezone
    try:
        zone = ZoneInfo(timezone_name)
    except Exception:
        zone = timezone.utc
    return datetime.now(zone).date()


def _shift_month(year: int, month: int, offset: int) -> tuple[int, int]:
    index = year * 12 + month - 1 + offset
    return index // 12, index % 12 + 1


def _deadline_calendar(project_id: str, year: int, month: int, today: date) -> InlineKeyboardMarkup:
    first_weekday, days_in_month = monthrange(year, month)
    current_month = date(today.year, today.month, 1)
    selected_month = date(year, month, 1)
    navigation: list[InlineKeyboardButton] = []
    if selected_month > current_month:
        previous_year, previous_month = _shift_month(year, month, -1)
        navigation.append(_button("‹", f"project:month:{project_id}:{previous_year:04d}-{previous_month:02d}"))
    navigation.append(_button(f"{month_name[month]} {year}", f"project:month:{project_id}:{year:04d}-{month:02d}"))
    next_year, next_month = _shift_month(year, month, 1)
    navigation.append(_button("›", f"project:month:{project_id}:{next_year:04d}-{next_month:02d}"))

    rows: list[list[InlineKeyboardButton]] = [navigation]
    rows.append([_button(label, "project:noop") for label in ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")])
    week: list[InlineKeyboardButton] = [_button("·", "project:noop") for _ in range(first_weekday)]
    for day in range(1, days_in_month + 1):
        selected = date(year, month, day)
        label = str(day) if selected >= today else "·"
        callback = f"project:date:{project_id}:{selected.isoformat()}" if selected >= today else "project:noop"
        week.append(_button(label, callback))
        if len(week) == 7:
            rows.append(week)
            week = []
    if week:
        week.extend(_button("·", "project:noop") for _ in range(7 - len(week)))
        rows.append(week)
    rows.append([_button("🟨 Skip deadline", f"project:skip:{project_id}:{FIELD_CODES['deadline']}")])
    rows.append([_button("Cancel", f"project:open:{project_id}")])
    return InlineKeyboardMarkup(rows)


def _services(context: ContextTypes.DEFAULT_TYPE) -> dict[str, Any]:
    return context.application.bot_data["services"]


def _repo(context: ContextTypes.DEFAULT_TYPE) -> AcademicProjectRepository:
    return _services(context)["academic_projects"]


def _button(label: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=data)


async def _show(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    keyboard: InlineKeyboardMarkup | None = None,
    *,
    parse_mode: str | None = "HTML",
) -> None:
    user_id = update.effective_user.id if update.effective_user else None
    text = translate(text, user_id)
    keyboard = translate_markup(keyboard, user_id)
    query = update.callback_query
    if query and query.message:
        try:
            await query.edit_message_text(text, reply_markup=keyboard, parse_mode=parse_mode, disable_web_page_preview=True)
            return
        except BadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
    message = update.effective_message
    if message:
        await message.reply_text(text, reply_markup=keyboard, parse_mode=parse_mode, disable_web_page_preview=True)


def _project_type_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [_button("Assignment", "project:type:assignment"), _button("Research Proposal", "project:type:proposal")],
        [_button("Research Paper", "project:type:paper"), _button("Lab Report", "project:type:lab")],
        [_button("Literature Review", "project:type:literature"), _button("Thesis / Dissertation", "project:type:thesis")],
        [_button("Case Study", "project:type:case"), _button("Project Report", "project:type:report")],
        [_button("Other", "project:type:other")],
        [_button("My Projects", "project:list"), _button("Main Dashboard", "user:main")],
    ]
    return InlineKeyboardMarkup(rows)


async def start_project_types(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("customer_dashboard_pending", None)
    context.user_data.pop("academic_project_pending", None)
    await _show(
        update, context,
        "<b>📝 Writing Services</b>\nChoose the type of academic project you want to create.",
        _project_type_keyboard(),
    )


def _intake_summary_lines(
    project: dict[str, Any],
    files: list[dict[str, Any]],
    *,
    include_instruction_text: bool = False,
) -> list[str]:
    service_type = str(project.get("service_type") or "").upper()
    lines: list[str] = []

    if service_type == "RESEARCH_PROPOSAL":
        title = str(project.get("project_title") or "").strip()
        level = str(project.get("academic_level") or "").strip()
        deadline = str(project.get("deadline") or "").strip()
        if title:
            lines.append(f"Project title: {escape(title)}")
        elif "project_title" in _skipped_items(project):
            lines.append("Project title: 🟨 Skipped")
        if level:
            lines.append(f"Academic level: {escape(level)}")
        elif "academic_level" in _skipped_items(project):
            lines.append("Academic level: 🟨 Skipped")
        if deadline:
            lines.append(f"Deadline: {escape(deadline[:10])}")
        elif "deadline" in _skipped_items(project):
            lines.append("Deadline: 🟨 Skipped")
    elif service_type == "RESEARCH_PAPER":
        level = str(project.get("academic_level") or "").strip()
        deadline = str(project.get("deadline") or "").strip()
        if level:
            lines.append(f"Academic level: {escape(level)}")
        elif "academic_level" in _skipped_items(project):
            lines.append("Academic level: 🟨 Skipped")
        if deadline:
            lines.append(f"Deadline: {escape(deadline[:10])}")
        elif "deadline" in _skipped_items(project):
            lines.append("Deadline: 🟨 Skipped")
        proposal_count = sum(file.get("category") == "SUPPORTING_MATERIALS" for file in files)
        data_count = sum(file.get("category") == "RESEARCH_DATA" for file in files)
        if proposal_count:
            lines.append(f"Proposal document: {proposal_count}")
        elif "file:supporting" in _skipped_items(project):
            lines.append("Proposal document: 🟨 Skipped")
        if data_count:
            lines.append(f"Recorded data files: {data_count}")
        elif "file:research" in _skipped_items(project):
            lines.append("Recorded data: 🟨 Skipped")
    else:
        project_file_count = sum(file.get("category") == "SUPPORTING_MATERIALS" for file in files)
        if project_file_count:
            lines.append(f"Project files: {project_file_count}")
        elif "file:supporting" in _skipped_items(project):
            lines.append("Project file: 🟨 Skipped")

    instructions = str(project.get("instructions") or "").strip()
    instruction_file = any(file.get("category") == "CUSTOMER_INSTRUCTIONS" for file in files)
    if "instructions" in _skipped_items(project):
        lines.append("Project instructions: 🟨 Skipped")
    elif instructions and include_instruction_text:
        lines.append(f"<b>Project instructions</b>:\n{escape(instructions[:1200])}")
    elif instructions:
        lines.append("Instructions received")
    elif instruction_file:
        lines.append("Instructions uploaded as a file")
    return lines


def _progress_bar(percent: int) -> str:
    blocks = round(percent / 10)
    return "🟩" * blocks + "⬜" * (10 - blocks)


def _customer_progress_notice(project: dict[str, Any], percent: int, note: str) -> str:
    service = SERVICE_LABELS.get(str(project.get("service_type") or ""), "Academic project")
    title = str(project.get("project_title") or "").strip()
    status = STATUS_LABELS.get(str(project.get("status") or ""), str(project.get("status") or ""))
    lines = [
        "📊 <b>Detailed project progress update</b>",
        f"Project: <code>{escape(str(project.get('project_code') or ''))}</code>",
        f"Type: {escape(service)}",
    ]
    if title:
        lines.append(f"Title: {escape(title[:180])}")
    lines.extend([
        f"Status: <b>{escape(status)}</b>",
        "<b>Work completed</b>",
        escape(note),
        "",
        f"Completion: <b>{percent}%</b>",
        _progress_bar(percent),
    ])
    if percent == 100:
        lines.append("The work has moved to quality review before delivery.")
    return "\n".join(lines)


def _project_dashboard_keyboard(
    project: dict[str, Any],
    files: list[dict[str, Any]],
    demo_mode: bool = False,
    etb_per_coin: Decimal | None = None,
) -> InlineKeyboardMarkup:
    project_id = str(project["id"])
    rows: list[list[InlineKeyboardButton]] = []
    keys = list(_draft_field_keys(project)) if project.get("status") == "DRAFT" else []
    skipped = _skipped_items(project)
    field_rows: list[list[InlineKeyboardButton]] = []
    for index in range(0, len(keys), 2):
        row = []
        for key in keys[index:index + 2]:
            label = "🗓 Deadline" if key == "deadline" else FIELDS[key][0]
            value = _has_customer_instructions(project, files) if key == "instructions" else bool(project.get(key))
            if key in skipped:
                label = f"🟨 Skipped: {label}"
            elif value:
                label = f"✅ {label}"
            row.append(_button(label, f"project:field:{project_id}:{FIELD_CODES[key]}"))
        field_rows.append(row)
    if project.get("status") == "DRAFT":
        file_keys = _customer_file_keys(project)
        file_buttons: list[InlineKeyboardButton] = []
        for key in ("supporting", "research", "instructions"):
            if key not in file_keys:
                continue
            category = FILE_CATEGORIES[key][0]
            uploaded = any(file.get("category") == category for file in files)
            label = _file_prompt_label(project, key)
            skip_key = "instructions" if key == "instructions" else f"file:{key}"
            if skip_key in skipped:
                icon = "🟨 Skipped: "
            else:
                icon = "✅ " if uploaded else "📎 "
            file_buttons.append(_button(f"{icon}{label}", f"project:file:{project_id}:{key}"))
        file_rows = [file_buttons[index:index + 2] for index in range(0, len(file_buttons), 2)]
        service_type = str(project.get("service_type") or "").upper()
        if service_type == "RESEARCH_PAPER":
            rows.extend(file_rows)
            rows.extend(field_rows)
        elif service_type == "RESEARCH_PROPOSAL":
            rows.extend(field_rows)
            rows.extend(file_rows)
        else:
            if file_rows:
                rows.extend(file_rows[:1])
            rows.extend(field_rows)
            rows.extend(file_rows[1:])
        ready = not _missing_required_items(project, files)
        service_type = str(project.get("service_type") or "").upper()
        if service_type in FIXED_ETB_PRICES:
            coin_cost = _fixed_coin_cost(service_type, etb_per_coin)
            if demo_mode:
                submit_label = "🔒 Payments disabled in demo"
            elif coin_cost is None:
                submit_label = "🔒 Coin rate unavailable"
            else:
                submit_label = f"🪙 Pay {coin_cost:.2f} coins & Send"
        else:
            submit_label = "📨 Review & Send to Admin"
        rows.append([_button(submit_label if ready else "➕ Add required items", f"project:submit:{project_id}")])
        rows.append([_button("❌ Cancel Project", f"project:cancel:{project_id}"), _button("Main Dashboard", "user:main")])
    else:
        rows.append([_button("Project Details", f"project:open:{project_id}"), _button("My Projects", "project:list")])
        if project.get("status") not in {"CANCELLED", "COMPLETED", "DELIVERED"}:
            rows.append([_button("📎 Upload Supporting Files", f"project:file:{project_id}:supporting"),
                         _button("📊 Upload Research Data", f"project:file:{project_id}:research")])
        if project.get("status") == "QUOTED" and not demo_mode:
            rows.append([_button("✅ Accept quotation", f"project:quote:accept:{project_id}"), _button("Decline", f"project:quote:decline:{project_id}")])
        if project.get("status") == "DELIVERED":
            rows.append([_button("✅ Accept delivery", f"project:delivery:accept:{project_id}"), _button("🔄 Request revision", f"project:delivery:revision:{project_id}")])
    return InlineKeyboardMarkup(rows)


async def _show_project_dashboard(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    project: dict[str, Any],
    *,
    notice: str | None = None,
) -> None:
    files = await _repo(context).files(str(project["id"]))
    config = _services(context)["config"]
    project_id = str(project["id"])
    service = escape(SERVICE_LABELS.get(str(project.get("service_type")), str(project.get("service_type"))))
    status = STATUS_LABELS.get(str(project.get("status")), str(project.get("status")))
    if project.get("status") == "DRAFT":
        missing = _missing_required_items(project, files)
        supporting_count = sum(f.get("category") == "SUPPORTING_MATERIALS" for f in files)
        research_count = sum(f.get("category") == "RESEARCH_DATA" for f in files)
        materials = []
        if supporting_count:
            materials.append(f"{supporting_count} {_file_prompt_label(project, 'supporting').lower()}(s)")
        if research_count:
            materials.append(f"{research_count} recorded data file(s)")
        lines = [
            f"<b>📋 {service} · {escape(str(project.get('project_code') or ''))}</b>",
            "<b>What do you already have ready to send?</b>",
            "Use the buttons to add the details and files needed for this project type.",
        ]
        if project.get("deadline"):
            lines.append(f"Deadline: {escape(str(project['deadline'])[:10])}")
        fixed_etb = FIXED_ETB_PRICES.get(str(project.get("service_type") or "").upper())
        if fixed_etb:
            coin_cost = _fixed_coin_cost(str(project.get("service_type") or ""), config.system_coin_topup_rate)
            if coin_cost is None:
                lines.append(f"Fixed price: <b>{fixed_etb:,.0f} ETB</b>. Coin conversion is not configured, so submission is unavailable.")
            else:
                try:
                    balance = await _services(context)["wallet"].balance(int(project["telegram_user_id"]))
                    balance_text = f" · available balance: {balance:.2f} coins"
                except Exception as exc:
                    logger.info("Project dashboard could not load system coin balance", extra={"error_type": type(exc).__name__})
                    balance_text = ""
                lines.append(
                    f"Fixed price: <b>{fixed_etb:,.0f} ETB</b> · charge: <b>{coin_cost:.2f} coins</b>{balance_text}."
                )
                lines.append("Coins are deducted only when you submit this project to the admin.")
            if config.demo_mode:
                lines.append("Payments are disabled in this demo.")
        if materials:
            lines.append(f"Files: {escape(' · '.join(materials))}")
        skipped_labels = _skipped_labels(project)
        if skipped_labels:
            lines.append("🟨 Skipped: " + escape(", ".join(skipped_labels)))
        if missing:
            lines.append(f"Still needed: {escape(', '.join(missing))}")
        else:
            lines.append("Everything needed is ready. Send the project to the admin when you are ready.")
    else:
        lines = [
            f"<b>📋 Project {escape(str(project.get('project_code') or ''))}</b>",
            f"Type: {service} · Status: <b>{escape(status)}</b>",
            "",
            "<b>REQUEST SUMMARY</b>",
        ]
        lines.extend(_intake_summary_lines(project, files))
        lines.extend([
            "", f"Progress: {int(project.get('progress_percent') or 0)}% · {_progress_bar(int(project.get('progress_percent') or 0))}",
        ])
        if project.get("quoted_amount") is not None:
            paid_coins = project.get("paid_system_coins")
            if paid_coins is not None:
                lines.append(
                    f"Fixed price paid: {Decimal(str(project['quoted_amount'])):,.0f} ETB · "
                    f"{Decimal(str(paid_coins)):.2f} system coins deducted"
                )
                try:
                    balance = await _services(context)["wallet"].balance(int(project["telegram_user_id"]))
                    lines.append(f"Remaining wallet balance: {balance:.2f} system coins")
                except Exception as exc:
                    logger.info("Project dashboard could not load remaining coin balance", extra={"error_type": type(exc).__name__})
            else:
                lines.append(f"Quotation: {Decimal(str(project['quoted_amount'])):.2f} {escape(str(project.get('quote_currency') or 'ETB'))}")
    if notice:
        lines.insert(0, f"✅ {escape(notice)}")
    await _show(update, context, "\n".join(lines), _project_dashboard_keyboard(
        project, files, config.demo_mode, config.system_coin_topup_rate,
    ))


async def show_user_projects(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    page: int = 0,
    notice: str | None = None,
) -> None:
    user = update.effective_user
    if not user:
        return
    context.user_data.pop("customer_dashboard_pending", None)
    try:
        page = max(0, page)
        projects, total = await _repo(context).list_for_user(user.id, page=page, page_size=8)
    except Exception as exc:
        logger.warning("Academic project list unavailable", extra={"error_type": type(exc).__name__})
        await _show(update, context,
            "<b>📁 My Projects</b>\nProject records are temporarily unavailable. Confirm migration 007 is applied, then try again.",
            InlineKeyboardMarkup([[_button("Start Writing", "user:write"), _button("Main Dashboard", "user:main")]]))
        return
    page_count = max(1, (total + 7) // 8)
    clamped_page = max(0, min(page, page_count - 1))
    if clamped_page != page:
        page = clamped_page
        projects, _ = await _repo(context).list_for_user(user.id, page=page, page_size=8)
    lines = [f"<b>📁 My Academic Projects · {page + 1}/{page_count}</b>"]
    if notice:
        lines.append(f"✅ {escape(notice)}")
    lines.append("Drafts are automatically removed after 7 days without activity.")
    rows: list[list[InlineKeyboardButton]] = []
    for project in projects:
        title = str(project.get("project_title") or SERVICE_LABELS.get(str(project.get("service_type")), "New project"))
        status = STATUS_LABELS.get(str(project.get("status")), str(project.get("status")))
        lines.append(f"• <code>{escape(str(project.get('project_code') or ''))}</code> · {escape(title[:60])} · {escape(status)} · {int(project.get('progress_percent') or 0)}%")
        rows.append([_button(f"{str(project.get('project_code'))} · {title[:22]}", f"project:open:{project['id']}")])
    if not projects:
        lines.append("You don't have any active projects yet.")
    rows.extend([
        [_button("✍️ Create a Project", "user:write")],
        [_button("Main Dashboard", "user:main")],
    ])
    navigation: list[InlineKeyboardButton] = []
    if page > 0:
        navigation.append(_button("‹ Previous", f"project:list:{page - 1}"))
    if page + 1 < page_count:
        navigation.append(_button("Next ›", f"project:list:{page + 1}"))
    if navigation:
        rows.insert(-2, navigation)
    await _show(update, context, "\n".join(lines), InlineKeyboardMarkup(rows))


def _status_keyboard(project: dict[str, Any], role: str, demo_mode: bool = False) -> InlineKeyboardMarkup:
    project_id = str(project["id"])
    status = str(project.get("status"))
    rows: list[list[InlineKeyboardButton]] = []
    if role == "ADMIN":
        if status in {"SUBMITTED", "UNDER_REVIEW"}:
            rows.append([_button("Reject Project", f"project:admin:reject:{project_id}")])
        if status == "SUBMITTED":
            rows.append([_button("Mark Under Review", f"project:admin:review:{project_id}")])
        if status in {"SUBMITTED", "UNDER_REVIEW"} and not demo_mode:
            rows.append([_button("💰 Set Quotation", f"project:admin:quote:{project_id}")])
        if status == "AWAITING_PAYMENT" and not demo_mode:
            rows.append([_button("✅ Mark Payment Received", f"project:admin:paid:{project_id}")])
        if status == "PAID":
            rows.append([
                _button("👥 Offer to Staff", f"project:admin:offer:{project_id}"),
                _button("🙋 Take Project Myself", f"project:admin:selfassign:{project_id}"),
            ])
        elif status in {"ASSIGNED", "IN_PROGRESS", "REVISION_REQUESTED"}:
            rows.append([
                _button("👤 Assign Staff", f"project:admin:assign:{project_id}"),
                _button("🙋 Take Project Myself", f"project:admin:selfassign:{project_id}"),
            ])
        if status in {"ASSIGNED", "IN_PROGRESS"}:
            rows.append([_button("📊 Update Progress", f"project:progress:{project_id}")])
        if status == "QUALITY_CONTROL":
            rows.append([_button("✅ Pass Quality Check", f"project:admin:qc:{project_id}"),
                         _button("↩️ Return for corrections", f"project:admin:qc_return:{project_id}")])
        if status == "READY_FOR_DELIVERY":
            rows.append([_button("📎 Add Final Deliverables", f"project:file:{project_id}:final"),
                         _button("📨 Deliver Files", f"project:admin:deliver:{project_id}")])
        if status == "DELIVERY_RECONCILIATION":
            rows.append([_button("Confirm customer received files", f"project:admin:dconf:{project_id}")])
            rows.append([_button("Authorize retry of unsent files", f"project:admin:dretry:{project_id}")])
        rows.extend([
            [_button("📁 View Project Files", f"project:admin:files:{project_id}"), _button("📜 Activity", f"project:admin:events:{project_id}")],
            [_button("Project Queue", "project:admin:list"), _button("Admin Dashboard", "mkt:main")],
        ])
    else:
        if role == "STAFF" and status in {"ASSIGNED", "IN_PROGRESS"}:
            rows.extend([
                [_button("📁 Customer Files", f"project:staff:files:{project_id}"), _button("📂 Upload Working File", f"project:file:{project_id}:working")],
                [_button("📊 Update Progress", f"project:progress:{project_id}"), _button("Project List", "project:staff:list")],
            ])
        else:
            rows.append([_button("My Projects", "project:list"), _button("Main Dashboard", "user:main")])
        if status == "QUOTED" and not demo_mode:
            rows.append([_button("✅ Accept quotation", f"project:quote:accept:{project_id}"), _button("Decline", f"project:quote:decline:{project_id}")])
        if status == "DELIVERED":
            rows.append([_button("✅ Accept delivery", f"project:delivery:accept:{project_id}"), _button("🔄 Request revision", f"project:delivery:revision:{project_id}")])
    return InlineKeyboardMarkup(rows)


def _detail_text(project: dict[str, Any], files: list[dict[str, Any]]) -> str:
    lines = [
        f"<b>📋 {escape(str(project.get('project_code') or 'Academic project'))}</b>",
        f"Type: {escape(SERVICE_LABELS.get(str(project.get('service_type')), str(project.get('service_type'))))}",
        f"Status: <b>{escape(STATUS_LABELS.get(str(project.get('status')), str(project.get('status'))))}</b>",
        f"Progress: {int(project.get('progress_percent') or 0)}% {_progress_bar(int(project.get('progress_percent') or 0))}",
        f"Customer Telegram ID: <code>{project.get('telegram_user_id')}</code>",
        "",
        "<b>REQUEST SUMMARY</b>",
    ]
    lines.extend(_intake_summary_lines(project, files, include_instruction_text=True))
    if project.get("quoted_amount") is not None:
        paid_coins = project.get("paid_system_coins")
        if paid_coins is not None:
            lines.append(
                f"Fixed price paid: {Decimal(str(project['quoted_amount'])):,.0f} ETB · "
                f"{Decimal(str(paid_coins)):.2f} system coins deducted"
            )
        else:
            lines.append(f"Quotation: {Decimal(str(project['quoted_amount'])):.2f} {escape(str(project.get('quote_currency') or 'ETB'))}")
    if project.get("assigned_staff_telegram_user_id"):
        lines.append(f"Assigned staff: <code>{project['assigned_staff_telegram_user_id']}</code>")
    return "\n".join(lines)


async def _notify_admins(context: ContextTypes.DEFAULT_TYPE, text: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
    config = _services(context)["config"]
    for admin_id in config.admin_ids:
        try:
            await context.bot.send_message(chat_id=admin_id, text=text, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True)
        except TelegramError as exc:
            logger.info("Academic project notification could not reach an administrator", extra={"error_type": type(exc).__name__})


async def _notify_customer(context: ContextTypes.DEFAULT_TYPE, project: dict[str, Any], text: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
    user_id = int(project["telegram_user_id"])
    try:
        try:
            language_code = await _services(context)["crm"].language(user_id)
            set_cached_language(user_id, language_code)
        except Exception:
            pass
        await context.bot.send_message(
            chat_id=user_id, text=translate(text, user_id),
            reply_markup=translate_markup(keyboard, user_id), parse_mode="HTML", disable_web_page_preview=True,
        )
    except TelegramError as exc:
        logger.info("Academic project update could not reach its customer", extra={"error_type": type(exc).__name__})


async def _send_project_offer(context: ContextTypes.DEFAULT_TYPE, staff_id: int, project: dict[str, Any]) -> bool:
    project_id = str(project["id"])
    title = str(project.get("project_title") or SERVICE_LABELS.get(str(project.get("service_type")), "Project"))
    deadline = f"\nDeadline: {escape(str(project['deadline'])[:10])}" if project.get("deadline") else ""
    text = (
        f"👨‍💻 <b>New Project Offer</b>\nProject: <code>{escape(str(project.get('project_code') or ''))}</code>\n"
        f"Type: {escape(SERVICE_LABELS.get(str(project.get('service_type')), 'Academic project'))}\n"
        f"Title: {escape(title[:180])}{deadline}\n\nThe first staff member to accept gets the project."
    )
    try:
        await context.bot.send_message(
            chat_id=staff_id,
            text=text,
            reply_markup=InlineKeyboardMarkup([[
                _button("✅ Accept Project", f"project:staff:offer:accept:{project_id}"),
                _button("Decline", f"project:staff:offer:decline:{project_id}"),
            ]]),
            parse_mode="HTML",
        )
        return True
    except TelegramError as exc:
        logger.info("Project offer could not reach registered staff", extra={"error_type": type(exc).__name__})
        return False


async def _notify_staff_offer_taken(
    context: ContextTypes.DEFAULT_TYPE,
    project: dict[str, Any],
    staff_ids: list[int],
) -> list[int]:
    failed: list[int] = []
    project_code = escape(str(project.get("project_code") or "project"))
    for staff_id in staff_ids:
        try:
            await context.bot.send_message(
                chat_id=staff_id,
                text=f"Project <code>{project_code}</code> was accepted by another staff member. It is no longer available to you.",
                parse_mode="HTML",
            )
        except TelegramError:
            failed.append(staff_id)
    return failed


async def _admin_project_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, project: dict[str, Any]) -> None:
    files = await _repo(context).files(str(project["id"]))
    await _show(update, context, _detail_text(project, files), _status_keyboard(project, "ADMIN", _services(context)["config"].demo_mode))


async def _staff_project_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, project: dict[str, Any]) -> None:
    files = await _repo(context).files(str(project["id"]))
    detail = _detail_text(project, files)
    detail += f"\n\nProject files recorded: {len(files)}. Customer content stays limited to assigned staff and administrators."
    await _show(update, context, detail, _status_keyboard(project, "STAFF", _services(context)["config"].demo_mode))


def _split_telegram_text(text: str, max_utf16_units: int = 3500) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    units = 0
    for char in text:
        char_units = len(char.encode("utf-16-le")) // 2
        if current and units + char_units > max_utf16_units:
            chunks.append("".join(current))
            current = []
            units = 0
        current.append(char)
        units += char_units
    if current:
        chunks.append("".join(current))
    return chunks


async def _send_file_to_chat(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    file_row: dict[str, Any],
    *,
    project_code: str | None = None,
    project: dict[str, Any] | None = None,
) -> bool:
    file_id = str(file_row.get("telegram_file_id") or "")
    if not file_id:
        return False
    prefix = f"<b>{escape(project_code)}</b> · " if project_code else ""
    category_label = _file_category_label(project, str(file_row.get("category") or ""))
    caption = f"{prefix}{escape(str(file_row.get('file_name') or 'Project file')[:180])} · {escape(category_label)}"
    try:
        if file_row.get("telegram_media_type") == "PHOTO":
            await context.bot.send_photo(chat_id=chat_id, photo=file_id, caption=caption, parse_mode="HTML")
        else:
            await context.bot.send_document(chat_id=chat_id, document=file_id, filename=str(file_row.get("file_name") or "project-file"), caption=caption, parse_mode="HTML")
        return True
    except TelegramError as exc:
        logger.warning("Stored academic project file could not be sent", extra={"error_type": type(exc).__name__})
        return False


async def _deliver_submission_brief_to_admins(
    context: ContextTypes.DEFAULT_TYPE,
    project: dict[str, Any],
) -> None:
    config = _services(context)["config"]
    project_code = str(project.get("project_code") or "Project")
    notes = [
        ("Project instructions", str(project.get("instructions") or "").strip()),
        ("Additional notes", str(project.get("additional_notes") or "").strip()),
    ]
    for admin_id in config.admin_ids:
        for label, value in notes:
            if not value:
                continue
            text = f"{project_code} · {label}:\n{value}"
            for chunk in _split_telegram_text(text):
                try:
                    await context.bot.send_message(chat_id=admin_id, text=chunk)
                except TelegramError as exc:
                    logger.warning("Project brief could not be sent directly to an administrator", extra={"error_type": type(exc).__name__})
                    break


async def _send_files(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    project: dict[str, Any],
    *,
    category: str | None = None,
    page: int = 0,
) -> None:
    rows = await _repo(context).files(str(project["id"]), category)
    actor = update.effective_user
    is_admin = bool(actor and actor.id in _services(context)["config"].admin_ids)
    project_id = str(project["id"])
    page_size = 20
    page_count = max(1, (len(rows) + page_size - 1) // page_size)
    page = max(0, min(page, page_count - 1))
    visible_rows = rows[page * page_size:(page + 1) * page_size]
    buttons: list[list[InlineKeyboardButton]] = []
    if visible_rows:
        for row in visible_rows:
            category_label = _file_category_label(project, str(row.get("category") or ""))
            file_name = str(row.get("file_name") or "Project file")
            label = f"📄 {category_label} · {file_name}"
            buttons.append([_button(label[:60], f"project:fileview:{row['id']}")])
        lines = [f"<b>Project files · {escape(str(project.get('project_code') or ''))}</b>", f"Choose a file to copy it into this chat. ({page + 1}/{page_count})"]
        for row in visible_rows:
            lines.append(f"• {escape(str(row.get('file_name') or 'Project file')[:100])} · {escape(_file_category_label(project, str(row.get('category') or '')))}")
    else:
        lines = ["No files have been uploaded for this project yet."]
    if page > 0 or page + 1 < page_count:
        prefix = "project:admin:files" if is_admin else "project:staff:files"
        navigation: list[InlineKeyboardButton] = []
        if page > 0:
            navigation.append(_button("‹ Previous", f"{prefix}:{project_id}:{page - 1}"))
        if page + 1 < page_count:
            navigation.append(_button("Next ›", f"{prefix}:{project_id}:{page + 1}"))
        buttons.append(navigation)
    buttons.append([_button("Back to Project", f"project:{'admin' if is_admin else 'staff'}:open:{project_id}")])
    await _show(update, context, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _admin_queue(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    status: str | None = None,
    page: int = 0,
) -> None:
    page = max(0, page)
    rows, total = await _repo(context).list_for_admin(status, page=page, page_size=8)
    page_count = max(1, (total + 7) // 8)
    clamped_page = max(0, min(page, page_count - 1))
    if clamped_page != page:
        page = clamped_page
        rows, _ = await _repo(context).list_for_admin(status, page=page, page_size=8)
    lines = [f"<b>📋 Academic Projects · {page + 1}/{page_count}</b>"]
    buttons: list[list[InlineKeyboardButton]] = []
    for project in rows:
        label = str(project.get("project_title") or SERVICE_LABELS.get(str(project.get("service_type")), "New project"))[:32]
        status_label = STATUS_LABELS.get(str(project.get("status")), str(project.get("status")))
        lines.append(f"• <code>{escape(str(project.get('project_code')))}</code> · {escape(label)} · {escape(status_label)}")
        buttons.append([_button(f"{str(project.get('project_code'))} · {label[:20]}", f"project:admin:open:{project['id']}")])
    if not rows:
        lines.append("No projects are in this queue.")
    buttons.extend([
        [_button("Submitted", "project:admin:filter:SUBMITTED"), _button("In Progress", "project:admin:filter:IN_PROGRESS")],
        [_button("All projects", "project:admin:list"), _button("Admin Dashboard", "mkt:main")],
    ])
    navigation: list[InlineKeyboardButton] = []
    if page > 0:
        callback = f"project:admin:list:{page - 1}" if not status else f"project:admin:filter:{status}:{page - 1}"
        navigation.append(_button("‹ Previous", callback))
    if page + 1 < page_count:
        callback = f"project:admin:list:{page + 1}" if not status else f"project:admin:filter:{status}:{page + 1}"
        navigation.append(_button("Next ›", callback))
    if navigation:
        buttons.insert(-2, navigation)
    await _show(update, context, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _show_staff_registry(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    page: int = 0,
    notice: str | None = None,
) -> None:
    page = max(0, page)
    staff, total = await _repo(context).list_staff(active=None, page=page, page_size=20)
    page_size = 20
    page_count = max(1, (total + page_size - 1) // page_size)
    clamped_page = max(0, min(page, page_count - 1))
    if clamped_page != page:
        page = clamped_page
        staff, _ = await _repo(context).list_staff(active=None, page=page, page_size=20)
    active_count = await _repo(context).active_staff_count()
    lines = ["<b>👩‍💻 Project Staff</b>", f"Active: {active_count} · Registered: {total} · Page {page + 1}/{page_count}"]
    if notice:
        lines.insert(0, notice)
    buttons: list[list[InlineKeyboardButton]] = []
    for row in staff:
        staff_id = int(row["telegram_user_id"])
        display_name = str(row.get("display_name") or "").strip() or f"Telegram ID {staff_id}"
        state = "ACTIVE" if row.get("active") else "DISABLED"
        lines.append(f"• {escape(display_name[:100])} · <code>{staff_id}</code> · {state}")
        action = "disable" if row.get("active") else "enable"
        label = f"⏸ Disable · {display_name}" if row.get("active") else f"▶️ Enable · {display_name}"
        buttons.append([_button(label[:60], f"project:admin:staff:{action}:{staff_id}:{page}")])
    if not staff:
        lines.append("No project staff registered yet.")
    buttons.append([_button("➕ Register Staff", "project:admin:staff:add")])
    if page > 0 or page + 1 < page_count:
        navigation: list[InlineKeyboardButton] = []
        if page > 0:
            navigation.append(_button("‹ Previous", f"project:admin:staff:page:{page - 1}"))
        if page + 1 < page_count:
            navigation.append(_button("Next ›", f"project:admin:staff:page:{page + 1}"))
        buttons.append(navigation)
    buttons.extend([
        [_button("📋 Project Queue", "project:admin:list")],
        [_button("Admin Dashboard", "mkt:main")],
    ])
    lines.append("Staff must open the bot with /start before Telegram can deliver project offers.")
    await _show(update, context, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def _show_staff_offer_picker(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    project: dict[str, Any],
    page: int = 0,
) -> None:
    project_id = str(project["id"])
    page = max(0, page)
    staff, total = await _repo(context).list_staff(active=True, page=page, page_size=20)
    if total == 0:
        await _show(update, context, "No active staff are registered yet. Register staff from the admin dashboard first.", InlineKeyboardMarkup([
            [_button("👩‍💻 Project Staff", "project:admin:staff")],
            [_button("Back to Project", f"project:admin:open:{project_id}")],
        ]))
        return
    page_size = 20
    page_count = max(1, (total + page_size - 1) // page_size)
    clamped_page = max(0, min(page, page_count - 1))
    if clamped_page != page:
        page = clamped_page
        staff, _ = await _repo(context).list_staff(active=True, page=page, page_size=page_size)
    state = context.user_data.get("academic_staff_offer_selection")
    selected = set(state.get("selected_ids", [])) if isinstance(state, dict) and state.get("project_id") == project_id else set()
    context.user_data["academic_staff_offer_selection"] = {
        "project_id": project_id,
        "selected_ids": list(selected),
    }
    selected = set(context.user_data["academic_staff_offer_selection"]["selected_ids"])
    context.user_data["academic_staff_offer_page"] = page
    page_count = max(1, (total + page_size - 1) // page_size)
    visible = staff
    lines = [
        f"<b>Offer {escape(str(project.get('project_code') or 'project'))} to staff</b>",
        "Select one or more staff. The first to accept gets the project.",
        f"Selected: {len(selected)} · Page {page + 1}/{page_count}",
    ]
    buttons: list[list[InlineKeyboardButton]] = []
    for row in visible:
        staff_id = int(row["telegram_user_id"])
        name = str(row.get("display_name") or "").strip() or f"Telegram ID {staff_id}"
        mark = "✅" if staff_id in selected else "⬜"
        lines.append(f"{mark} {escape(name[:100])}")
        buttons.append([_button(f"{mark} {name}"[:60], f"project:ot:{project_id}:{page}:{len(buttons)}")])
    if page > 0 or page + 1 < page_count:
        navigation: list[InlineKeyboardButton] = []
        if page > 0:
            navigation.append(_button("‹ Previous", f"project:op:{project_id}:{page - 1}"))
        if page + 1 < page_count:
            navigation.append(_button("Next ›", f"project:op:{project_id}:{page + 1}"))
        buttons.append(navigation)
    buttons.append([_button(f"📨 Send Offer to {len(selected)} Staff", f"project:os:{project_id}")])
    buttons.append([_button("Back to Project", f"project:admin:open:{project_id}")])
    await _show(update, context, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def staff_projects_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE, page: int | None = None,
) -> None:
    user = update.effective_user
    if not user or not update.effective_message:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await reply_localized(update.effective_message, "For privacy, open your assigned project list in a private chat with this bot.", update.effective_user.id if update.effective_user else None)
        return
    page = int(context.user_data.get("academic_staff_projects_page", 0)) if page is None else max(0, page)
    rows, total = await _repo(context).list_for_staff(user.id, page=page, page_size=8)
    page_count = max(1, (total + 7) // 8)
    clamped_page = max(0, min(page, page_count - 1))
    if clamped_page != page:
        page = clamped_page
        rows, _ = await _repo(context).list_for_staff(user.id, page=page, page_size=8)
    context.user_data["academic_staff_projects_page"] = page
    lines = [f"<b>👨‍💻 My Assigned Projects · {page + 1}/{page_count}</b>"]
    buttons: list[list[InlineKeyboardButton]] = []
    for project in rows:
        label = str(project.get("project_title") or SERVICE_LABELS.get(str(project.get("service_type")), "Project"))[:30]
        lines.append(f"• <code>{escape(str(project.get('project_code')))}</code> · {escape(label)} · {escape(STATUS_LABELS.get(str(project.get('status')), str(project.get('status'))))}")
        buttons.append([_button(f"{project.get('project_code')} · {label[:20]}", f"project:staff:open:{project['id']}")])
    if not rows:
        lines.append("No active projects are assigned to your Telegram account.")
    if await _repo(context).is_active_staff(user.id):
        buttons.append([_button("📬 Project Offers", "project:staff:offers")])
    navigation: list[InlineKeyboardButton] = []
    if page > 0:
        navigation.append(_button("‹ Previous", f"project:staff:list:{page - 1}"))
    if page + 1 < page_count:
        navigation.append(_button("Next ›", f"project:staff:list:{page + 1}"))
    if navigation:
        buttons.insert(-1 if buttons else 0, navigation)
    if update.callback_query:
        await _show(update, context, "\n".join(lines), InlineKeyboardMarkup(buttons) if buttons else None)
    else:
        content = translate("\n".join(lines), user.id)
        keyboard = translate_markup(InlineKeyboardMarkup(buttons) if buttons else None, user.id)
        await update.effective_message.reply_text(content, reply_markup=keyboard, parse_mode="HTML")


async def staff_offers_command(update: Update, context: ContextTypes.DEFAULT_TYPE, page: int = 0) -> None:
    user = update.effective_user
    if not user:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        if update.effective_message:
            await reply_localized(update.effective_message, "Open staff offers in a private chat with the bot.", user.id)
        return
    if not await _repo(context).is_active_staff(user.id):
        await _show(update, context, "Your Telegram account is not registered as active project staff.", InlineKeyboardMarkup([
            [_button("My Assigned Projects", "project:staff:list")],
        ]))
        return
    page_size = 10
    page = max(0, page)
    visible_offers, total = await _repo(context).pending_offers_for_staff(user.id, page=page, page_size=page_size)
    page_count = max(1, (total + page_size - 1) // page_size)
    clamped_page = max(0, min(page, page_count - 1))
    if clamped_page != page:
        page = clamped_page
        visible_offers, _ = await _repo(context).pending_offers_for_staff(user.id, page=page, page_size=page_size)
    lines = [f"<b>📬 Project Offers · {page + 1}/{page_count}</b>"]
    buttons: list[list[InlineKeyboardButton]] = []
    for offer in visible_offers:
        project = await _repo(context).get_for_admin(str(offer["project_id"]))
        if not project or project.get("status") != "PAID" or project.get("assigned_staff_telegram_user_id") is not None:
            continue
        title = str(project.get("project_title") or SERVICE_LABELS.get(str(project.get("service_type")), "Project"))
        deadline = f" · Deadline {escape(str(project['deadline'])[:10])}" if project.get("deadline") else ""
        lines.append(
            f"• <code>{escape(str(project.get('project_code') or ''))}</code> · "
            f"{escape(SERVICE_LABELS.get(str(project.get('service_type')), 'Project'))} · {escape(title[:100])}{deadline}"
        )
        buttons.append([
            _button("✅ Accept", f"project:staff:offer:accept:{project['id']}"),
            _button("Decline", f"project:staff:offer:decline:{project['id']}"),
        ])
    if not buttons:
        lines.append("No project offers are waiting for you.")
    if page > 0 or page + 1 < page_count:
        navigation: list[InlineKeyboardButton] = []
        if page > 0:
            navigation.append(_button("‹ Previous", f"project:staff:offers:{page - 1}"))
        if page + 1 < page_count:
            navigation.append(_button("Next ›", f"project:staff:offers:{page + 1}"))
        buttons.append(navigation)
    buttons.extend([
        [_button("📋 My Assigned Projects", "project:staff:list")],
        [_button("Main Dashboard", "user:main")],
    ])
    await _show(update, context, "\n".join(lines), InlineKeyboardMarkup(buttons))


async def project_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message and update.effective_chat and update.effective_chat.type != "private":
        await reply_localized(update.effective_message, "For privacy, open your projects in a private chat with this bot.", update.effective_user.id if update.effective_user else None)
        return
    await show_user_projects(update, context)


def _parse_project_id(value: str) -> str:
    return str(UUID(value))


async def _open_project_for_actor(project_id: str, update: Update, context: ContextTypes.DEFAULT_TYPE) -> tuple[dict[str, Any] | None, str | None]:
    user = update.effective_user
    if not user:
        return None, None
    config = _services(context)["config"]
    if user.id in config.admin_ids:
        return await _repo(context).get_for_admin(project_id), "ADMIN"
    project = await _repo(context).get_for_user(project_id, user.id)
    if project:
        return project, "CUSTOMER"
    project = await _repo(context).get_for_staff(project_id, user.id)
    if project:
        return project, "STAFF"
    return None, None


async def project_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not user:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await query.answer("Use academic project menus in a private chat with the bot.", show_alert=True)
        return
    data = query.data or ""
    config = _services(context)["config"]
    if config.demo_mode and (
        data.startswith("project:admin:quote:")
        or data.startswith("project:admin:paid:")
        or data.startswith("project:quote:accept:")
        or data.startswith("project:quote:decline:")
    ):
        await query.answer("Project quotations and payment confirmation are disabled in this free demo.", show_alert=True)
        await _show(update, context, "Project quotations and payment confirmation are disabled in this free personal demo.",
                    InlineKeyboardMarkup([[_button("My Projects", "project:list"), _button("Main Dashboard", "user:main")]]))
        return
    await query.answer()
    admin = user.id in config.admin_ids
    context.user_data.pop("academic_project_pending", None)
    context.user_data.pop("customer_dashboard_pending", None)
    context.user_data.pop("wallet_pending", None)
    try:
        if data == "project:noop":
            return
        if data.startswith("project:month:"):
            parts = data.split(":")
            project_id = _parse_project_id(parts[2])
            year, month = (int(part) for part in parts[3].split("-", 1))
            project = await _repo(context).get_for_user(project_id, user.id)
            if not project or project.get("status") != "DRAFT" or not 1 <= month <= 12:
                await _show(update, context, "This project can no longer be edited.", InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
                return
            today = _local_today(context)
            if date(year, month, 1) < date(today.year, today.month, 1):
                year, month = today.year, today.month
            current_deadline = str(project.get("deadline") or "not selected")[:10]
            await _show(
                update, context,
                f"<b>Choose a deadline</b> for <code>{escape(str(project.get('project_code') or ''))}</code>\nCurrent: {escape(current_deadline)}",
                _deadline_calendar(project_id, year, month, today),
            )
            return
        if data.startswith("project:date:"):
            parts = data.split(":")
            project_id = _parse_project_id(parts[2])
            selected_date = date.fromisoformat(parts[3])
            project = await _repo(context).get_for_user(project_id, user.id)
            if not project or project.get("status") != "DRAFT":
                await _show(update, context, "This project can no longer be edited.", InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
                return
            if selected_date < _local_today(context):
                today = _local_today(context)
                await _show(
                    update, context, "Choose today or a future deadline.",
                    _deadline_calendar(project_id, today.year, today.month, today),
                )
                return
            skipped = _skipped_items(project)
            skipped.discard("deadline")
            changed = await _repo(context).update_user_fields(project_id, user.id, {
                "deadline": selected_date.isoformat(), "skipped_fields": sorted(skipped),
            })
            if changed:
                await _repo(context).record_event(project_id, user.id, "FIELD_UPDATED", {"field": "deadline"})
                await _show_project_dashboard(update, context, changed, notice="Deadline saved.")
            return
        if data == "project:list" or data.startswith("project:list:"):
            await show_user_projects(update, context, int(data.rsplit(":", 1)[1]) if data.count(":") > 1 else 0)
            return
        if data == "project:admin:list" or data.startswith("project:admin:list:"):
            if not admin:
                await _show(update, context, "This project queue is available to administrators only.", InlineKeyboardMarkup([[_button("Main Dashboard", "user:main")]]))
                return
            await _admin_queue(update, context, page=int(data.rsplit(":", 1)[1]) if data.count(":") > 2 else 0)
            return
        if data.startswith("project:admin:filter:"):
            if not admin:
                return
            parts = data.split(":")
            status = parts[3]
            page = int(parts[4]) if len(parts) > 4 else 0
            await _admin_queue(update, context, status, page)
            return
        if data == "project:admin:staff":
            if not admin:
                return
            await _show_staff_registry(update, context)
            return
        if data.startswith("project:admin:staff:page:"):
            if not admin:
                return
            await _show_staff_registry(update, context, int(data.rsplit(":", 1)[1]))
            return
        if data == "project:admin:staff:add":
            if not admin:
                return
            context.user_data["academic_project_pending"] = {"kind": "register_staff"}
            await _show(
                update, context,
                "Send the staff member's Telegram numeric ID. Optional: add a display name after a pipe, for example <code>123456789 | Hana</code>. They must open this bot with /start to receive offers.",
                InlineKeyboardMarkup([[_button("Cancel", "project:admin:staff")]]),
            )
            return
        if data.startswith("project:admin:staff:disable:") or data.startswith("project:admin:staff:enable:"):
            if not admin:
                return
            parts = data.split(":")
            active = parts[3] == "enable"
            staff_id = int(parts[4])
            page = int(parts[5]) if len(parts) > 5 else 0
            await _repo(context).set_staff_active(staff_id, active)
            await _show_staff_registry(update, context, page)
            return
        if data.startswith("project:type:"):
            key = data.rsplit(":", 1)[1]
            if key not in PROJECT_TYPES:
                return
            user_row = await _services(context)["crm"].capture_customer(
                user.id, user.username, user.full_name or user.first_name or "Telegram customer", "",
            )
            if not user_row:
                raise RuntimeError("CRM customer profile was not returned")
            code = f"ACD-{datetime.now(timezone.utc).year}-{uuid4().hex[:10].upper()}"
            project = await _repo(context).create(str(user_row["id"]), user.id, PROJECT_TYPES[key][1], code)
            if not project:
                raise RuntimeError("Project draft was not returned")
            await _repo(context).record_event(project["id"], user.id, "CREATED", {"service_type": project["service_type"]})
            await _show_project_dashboard(update, context, project)
            return

        parts = data.split(":")
        if data.startswith("project:admin:offer:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            project = await _repo(context).get_for_admin(project_id)
            if not project or project.get("status") != "PAID" or project.get("assigned_staff_telegram_user_id") is not None:
                await _show(update, context, "Only a paid, unassigned project can be offered to staff.", InlineKeyboardMarkup([[_button("Project Queue", "project:admin:list")]]))
                return
            context.user_data["academic_staff_offer_selection"] = {"project_id": project_id, "selected_ids": []}
            await _show_staff_offer_picker(update, context, project)
            return
        if data.startswith("project:ot:"):
            project_id = _parse_project_id(parts[2])
            project = await _repo(context).get_for_admin(project_id) if admin else None
            state = context.user_data.get("academic_staff_offer_selection")
            if not project or project.get("status") != "PAID" or not isinstance(state, dict) or state.get("project_id") != project_id:
                return
            if len(parts) > 4:
                page, index = int(parts[3]), int(parts[4])
            else:
                # Keep old picker buttons usable during a rolling bot restart.
                legacy_index = max(0, int(parts[3]))
                page, index = divmod(legacy_index, 20)
            staff, _ = await _repo(context).list_staff(active=True, page=page, page_size=20)
            if index < 0 or index >= len(staff):
                await _show_staff_offer_picker(update, context, project, page)
                return
            staff_id = int(staff[index]["telegram_user_id"])
            if not await _repo(context).is_active_staff(staff_id):
                await _show_staff_offer_picker(update, context, project, page)
                return
            selected = set(int(value) for value in state.get("selected_ids", []))
            if staff_id in selected:
                selected.remove(staff_id)
            else:
                selected.add(staff_id)
            state["selected_ids"] = list(selected)
            await _show_staff_offer_picker(update, context, project, page)
            return
        if data.startswith("project:op:"):
            project_id = _parse_project_id(parts[2])
            project = await _repo(context).get_for_admin(project_id) if admin else None
            state = context.user_data.get("academic_staff_offer_selection")
            if project and project.get("status") == "PAID" and isinstance(state, dict) and state.get("project_id") == project_id:
                await _show_staff_offer_picker(update, context, project, int(parts[3]))
            return
        if data.startswith("project:os:"):
            project_id = _parse_project_id(parts[2])
            state = context.user_data.get("academic_staff_offer_selection")
            project = await _repo(context).get_for_admin(project_id) if admin else None
            if not project or project.get("status") != "PAID" or not isinstance(state, dict) or state.get("project_id") != project_id:
                return
            staff_ids = [int(value) for value in state.get("selected_ids", [])]
            result = await _repo(context).offer_to_staff(project_id, user.id, staff_ids)
            if result.get("outcome") != "OFFERED":
                await _show(update, context, "No offers were sent. Check that active staff are selected and the project is still unassigned.", _status_keyboard(project, "ADMIN", config.demo_mode))
                return
            offered_ids = [int(value) for value in result.get("staff_ids", [])]
            sent_ids: list[int] = []
            failed_ids: list[int] = []
            project = await _repo(context).get_for_admin(project_id) or project
            for staff_id in offered_ids:
                if await _send_project_offer(context, staff_id, project):
                    sent_ids.append(staff_id)
                else:
                    failed_ids.append(staff_id)
            context.user_data.pop("academic_staff_offer_selection", None)
            if failed_ids:
                failed_list = ", ".join(str(value) for value in failed_ids)
                await _notify_admins(context, f"Offers were recorded but Telegram could not message staff IDs: <code>{failed_list}</code>. Ask them to start the bot, then use /staffoffers.")
            await _show(update, context, f"Project offer sent to {len(sent_ids)} staff member(s). The first to accept receives the assignment.", _status_keyboard(project, "ADMIN", config.demo_mode))
            return
        if data == "project:staff:offers" or data.startswith("project:staff:offers:"):
            await staff_offers_command(update, context, int(parts[3]) if len(parts) > 3 else 0)
            return
        if data.startswith("project:staff:offer:"):
            action = parts[3]
            project_id = _parse_project_id(parts[4])
            if action not in {"accept", "decline"} or not await _repo(context).is_active_staff(user.id):
                await _show(update, context, "This staff offer is no longer available to your account.", InlineKeyboardMarkup([[_button("Project Offers", "project:staff:offers")]]))
                return
            result = await _repo(context).respond_to_staff_offer(project_id, user.id, action == "accept")
            outcome = str(result.get("outcome") or "")
            if outcome == "ACCEPTED" and isinstance(result.get("project"), dict):
                project = result["project"]
                taken_ids = [int(value) for value in result.get("taken_staff_ids", [])]
                failed_ids = await _notify_staff_offer_taken(context, project, taken_ids)
                if failed_ids:
                    await _notify_admins(context, f"Telegram could not deliver the unavailable-offer notice for project <code>{escape(project['project_code'])}</code> to staff IDs: <code>{', '.join(str(value) for value in failed_ids)}</code>. Their old offer buttons will still resolve safely.")
                await _notify_customer(context, project, f"A staff member accepted project <b>{escape(project['project_code'])}</b>. Work will begin shortly.")
                await _notify_admins(context, f"✅ Staff member <code>{user.id}</code> accepted project <code>{escape(project['project_code'])}</code>.", InlineKeyboardMarkup([[_button("Open Project", f"project:admin:open:{project_id}")]]))
                await _staff_project_detail(update, context, project)
            elif outcome == "DECLINED":
                await _show(update, context, "You declined this project offer.", InlineKeyboardMarkup([[_button("Other Project Offers", "project:staff:offers"), _button("My Projects", "project:staff:list")]]))
            elif outcome == "TAKEN":
                await _show(update, context, "Another staff member accepted this project first. It is no longer available.", InlineKeyboardMarkup([[_button("Other Project Offers", "project:staff:offers")]]))
            else:
                await _show(update, context, "This project offer is no longer active.", InlineKeyboardMarkup([[_button("Other Project Offers", "project:staff:offers")]]))
            return
        if data.startswith("project:admin:open:"):
            if not admin:
                return
            project = await _repo(context).get_for_admin(_parse_project_id(parts[3]))
            if project:
                await _admin_project_detail(update, context, project)
            return
        if data.startswith("project:admin:review:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            current = await _repo(context).get_for_admin(project_id)
            if not current or current.get("status") != "SUBMITTED":
                return
            project = await _repo(context).update_admin(project_id, {"status": "UNDER_REVIEW"}, user.id, "REVIEW_STARTED")
            if project:
                await _notify_customer(context, project, f"Your project <b>{escape(project['project_code'])}</b> is being reviewed by our team.")
                await _admin_project_detail(update, context, project)
            return
        if data.startswith("project:admin:reject:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            project = await _repo(context).get_for_admin(project_id)
            if not project or project.get("status") not in {"SUBMITTED", "UNDER_REVIEW"}:
                return
            project = await _repo(context).update_admin(project_id, {"status": "CANCELLED"}, user.id, "PROJECT_REJECTED")
            if project:
                await _notify_customer(context, project, f"We are unable to take on project <b>{escape(project['project_code'])}</b> at this time. Contact support if you have questions.")
                await _admin_project_detail(update, context, project)
            return
        if data.startswith("project:admin:quote:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            project = await _repo(context).get_for_admin(project_id)
            if not project or project.get("status") not in {"SUBMITTED", "UNDER_REVIEW"}:
                await _show(update, context, "A quotation can only be set for a submitted project.", InlineKeyboardMarkup([[_button("Project Queue", "project:admin:list")]]))
                return
            context.user_data["academic_project_pending"] = {"kind": "quote", "project_id": project_id}
            await _show(update, context, f"Send the quotation amount in ETB for <code>{escape(str(project['project_code']))}</code> (example: <code>1250</code>).", InlineKeyboardMarkup([[_button("Cancel", f"project:admin:open:{project_id}")]]), parse_mode="HTML")
            return
        if data.startswith("project:admin:paid:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            current = await _repo(context).get_for_admin(project_id)
            if not current or current.get("status") != "AWAITING_PAYMENT":
                return
            project = await _services(context)["referrals"].confirm_academic_project_payment(project_id, user.id)
            if project:
                await _notify_customer(context, project, f"Payment for project <b>{escape(project['project_code'])}</b> was marked received by an administrator.")
                await _admin_project_detail(update, context, project)
            return
        if data.startswith("project:admin:assign:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            context.user_data["academic_project_pending"] = {"kind": "assign_staff", "project_id": project_id}
            await _show(update, context, "Send the staff member's Telegram numeric user ID. Staff access is limited to this assigned project.", InlineKeyboardMarkup([[_button("Cancel", f"project:admin:open:{project_id}")]]))
            return
        if data.startswith("project:admin:selfassign:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            current = await _repo(context).get_for_admin(project_id)
            if not current or current.get("status") not in {"PAID", "ASSIGNED", "IN_PROGRESS", "REVISION_REQUESTED"}:
                return
            result = await _repo(context).take_as_admin(project_id, user.id)
            project = result.get("project") if result.get("outcome") == "ASSIGNED" else None
            if project:
                previous_staff = result.get("previous_staff_id")
                if previous_staff and str(previous_staff) != str(user.id):
                    try:
                        await context.bot.send_message(
                            chat_id=int(previous_staff),
                            text=f"You are no longer assigned to project <code>{escape(project['project_code'])}</code>.",
                            parse_mode="HTML",
                        )
                    except (TelegramError, TypeError, ValueError):
                        logger.info("Previous project assignee could not be notified about reassignment")
                taken_ids = [int(value) for value in result.get("taken_staff_ids", [])]
                failed_ids = await _notify_staff_offer_taken(context, project, taken_ids)
                if failed_ids:
                    await _notify_admins(context, f"Telegram could not deliver the unavailable-offer notice for project <code>{escape(project['project_code'])}</code> to staff IDs: <code>{', '.join(str(value) for value in failed_ids)}</code>.")
                await _notify_customer(context, project, f"An administrator is handling project <b>{escape(project['project_code'])}</b> directly. You will receive progress updates here.")
                await _admin_project_detail(update, context, project)
            return
        if data.startswith("project:admin:qc:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            current = await _repo(context).get_for_admin(project_id)
            if not current or current.get("status") != "QUALITY_CONTROL":
                return
            project = await _repo(context).update_admin(project_id, {"status": "READY_FOR_DELIVERY"}, user.id, "QUALITY_CONTROL_APPROVED")
            if project:
                await _notify_customer(context, project, f"Project <b>{escape(project['project_code'])}</b> passed quality review. The team is preparing your files for delivery.")
                await _admin_project_detail(update, context, project)
            return
        if data.startswith("project:admin:qc_return:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            current = await _repo(context).get_for_admin(project_id)
            if not current or current.get("status") != "QUALITY_CONTROL":
                return
            project = await _repo(context).update_admin(project_id, {
                "status": "IN_PROGRESS", "progress_percent": 90,
            }, user.id, "QUALITY_CONTROL_RETURNED", {"progress_percent": 90})
            if project:
                staff_id = project.get("assigned_staff_telegram_user_id")
                if staff_id:
                    try:
                        await context.bot.send_message(chat_id=int(staff_id), text=f"Quality review returned project <code>{escape(project['project_code'])}</code> for corrections. Please review the project and update progress when ready.", parse_mode="HTML")
                    except TelegramError:
                        logger.info("Assigned staff could not be notified about QC corrections")
                await _notify_customer(context, project, f"The team is making final corrections to project <b>{escape(project['project_code'])}</b>.")
                await _admin_project_detail(update, context, project)
            return
        if data.startswith("project:admin:deliver:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            project = await _repo(context).get_for_admin(project_id)
            if not project or project.get("status") != "READY_FOR_DELIVERY":
                return
            final_files = await _repo(context).files(project_id, "FINAL_DELIVERABLES")
            if not final_files:
                await _show(update, context, "Upload at least one final deliverable before sending it to the customer.", _status_keyboard(project, "ADMIN", _services(context)["config"].demo_mode))
                return
            await _show(update, context, f"Sending {len(final_files)} deliverable(s) to the customer…", _status_keyboard(project, "ADMIN", _services(context)["config"].demo_mode))
            sent = 0
            delivery_error = False
            for file_row in final_files:
                if file_row.get("sent_to_customer_at"):
                    sent += 1
                    continue
                try:
                    delivered = await _send_file_to_chat(context, int(project["telegram_user_id"]), file_row, project=project)
                    if not delivered or not await _repo(context).mark_file_delivered(str(file_row["id"]), datetime.now(timezone.utc)):
                        delivery_error = True
                        break
                    sent += 1
                except Exception as exc:
                    logger.warning("Final deliverable delivery failed", extra={"error_type": type(exc).__name__})
                    delivery_error = True
                    break
            if delivery_error or sent != len(final_files):
                project = await _repo(context).update_admin(project_id, {"status": "DELIVERY_RECONCILIATION"}, user.id, "DELIVERY_NEEDS_RECONCILIATION", {"confirmed_files_sent": sent, "total_files": len(final_files)}) or project
                await _show(update, context, "Telegram's response for at least one file was uncertain. Check the customer's chat before retrying. Confirm delivery if all files arrived, or explicitly authorize retry after checking.", _status_keyboard(project, "ADMIN", _services(context)["config"].demo_mode))
                return
            project = await _repo(context).update_admin(project_id, {
                "status": "DELIVERED", "delivered_at": datetime.now(timezone.utc).isoformat(),
            }, user.id, "DELIVERED", {"file_count": sent})
            if project:
                keyboard = InlineKeyboardMarkup([[
                    _button("✅ Accept Delivery", f"project:delivery:accept:{project_id}"),
                    _button("🔄 Request Revision", f"project:delivery:revision:{project_id}"),
                ]])
                await _notify_customer(context, project, f"🎉 Project <b>{escape(project['project_code'])}</b> is ready. The files were sent here in Telegram. Please confirm delivery or request a revision.", keyboard)
                await _admin_project_detail(update, context, project)
            return
        if data.startswith("project:admin:dconf:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            current = await _repo(context).get_for_admin(project_id)
            if not current or current.get("status") != "DELIVERY_RECONCILIATION":
                return
            project = await _repo(context).update_admin(project_id, {
                "status": "DELIVERED", "delivered_at": datetime.now(timezone.utc).isoformat(),
            }, user.id, "DELIVERY_CONFIRMED_AFTER_REVIEW")
            if project:
                keyboard = InlineKeyboardMarkup([[
                    _button("✅ Accept Delivery", f"project:delivery:accept:{project_id}"),
                    _button("🔄 Request Revision", f"project:delivery:revision:{project_id}"),
                ]])
                await _notify_customer(context, project, f"Project <b>{escape(project['project_code'])}</b> is ready. Please confirm delivery or request a revision.", keyboard)
                await _admin_project_detail(update, context, project)
            return
        if data.startswith("project:admin:dretry:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            current = await _repo(context).get_for_admin(project_id)
            if not current or current.get("status") != "DELIVERY_RECONCILIATION":
                return
            project = await _repo(context).update_admin(project_id, {"status": "READY_FOR_DELIVERY"}, user.id, "DELIVERY_RETRY_AUTHORIZED")
            if project:
                await _admin_project_detail(update, context, project)
            return
        if data.startswith("project:fileview:"):
            file_id = str(UUID(parts[2]))
            file_row = await _repo(context).get_file(file_id)
            if not file_row:
                await query.answer("That file is no longer available.", show_alert=True)
                return
            project_id = _parse_project_id(str(file_row.get("project_id") or ""))
            project, role = await _open_project_for_actor(project_id, update, context)
            if role not in {"ADMIN", "STAFF"} or not project:
                await query.answer("You do not have access to this project file.", show_alert=True)
                return
            copied = False
            try:
                storage_channel_id = file_row.get("storage_channel_id")
                storage_message_id = file_row.get("storage_message_id")
                if storage_channel_id and storage_message_id:
                    await context.bot.copy_message(
                        chat_id=update.effective_chat.id,
                        from_chat_id=int(storage_channel_id),
                        message_id=int(storage_message_id),
                    )
                    copied = True
                else:
                    # Older records may predate channel-backed project storage.
                    copied = await _send_file_to_chat(
                        context, update.effective_chat.id, file_row,
                        project_code=str(project.get("project_code") or ""), project=project,
                    )
            except (TelegramError, TypeError, ValueError) as exc:
                logger.warning("Academic project file could not be copied on request", extra={"error_type": type(exc).__name__})
            if not copied:
                await query.answer("Telegram could not retrieve this file. Ask the customer to upload it again.", show_alert=True)
                return
            await _repo(context).record_event(project_id, user.id, "FILE_OPENED_BY_STAFF" if role == "STAFF" else "FILE_OPENED_BY_ADMIN", {"file_id": file_id})
            await query.answer("File copied into this chat.")
            return
        if data.startswith("project:admin:files:"):
            if not admin:
                return
            project = await _repo(context).get_for_admin(_parse_project_id(parts[3]))
            if project:
                page = int(parts[4]) if len(parts) > 4 else 0
                await _send_files(update, context, project, page=page)
            return
        if data.startswith("project:admin:events:"):
            if not admin:
                return
            project_id = _parse_project_id(parts[3])
            project = await _repo(context).get_for_admin(project_id)
            if not project:
                return
            events = await _repo(context).events(project_id)
            lines = [f"<b>Activity · {escape(project['project_code'])}</b>"]
            for event in events:
                lines.append(f"• {escape(str(event.get('event_type')))} · {escape(str(event.get('created_at') or '')[:16])} · actor <code>{event.get('actor_telegram_user_id') or 'system'}</code>")
            if not events:
                lines.append("No activity is recorded.")
            await _show(update, context, "\n".join(lines), InlineKeyboardMarkup([[_button("Project", f"project:admin:open:{project_id}")]]))
            return

        if data == "project:staff:list" or data.startswith("project:staff:list:"):
            await staff_projects_command(update, context, int(data.rsplit(":", 1)[1]) if data.count(":") > 2 else 0)
            return
        if data.startswith("project:staff:open:"):
            project = await _repo(context).get_for_staff(_parse_project_id(parts[3]), user.id)
            if project:
                await _staff_project_detail(update, context, project)
            else:
                await _show(update, context, "This project is not assigned to your Telegram account.", InlineKeyboardMarkup([[_button("My Assigned Projects", "project:staff:list")]]))
            return
        if data.startswith("project:staff:files:"):
            project = await _repo(context).get_for_staff(_parse_project_id(parts[3]), user.id)
            if project:
                page = int(parts[4]) if len(parts) > 4 else 0
                await _send_files(update, context, project, category=None, page=page)
            return

        if data.startswith("project:level:"):
            project_id, level_code = parts[2], parts[3]
            project_id = _parse_project_id(project_id)
            project = await _repo(context).get_for_user(project_id, user.id)
            if not project or project.get("status") != "DRAFT":
                await _show(update, context, "This draft is no longer editable.", InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
                return
            if level_code == "other":
                context.user_data["academic_project_pending"] = {"kind": "field", "project_id": project_id, "field": "academic_level"}
                rows = [
                    [_button("🟨 Skip this field", f"project:skip:{project_id}:{FIELD_CODES['academic_level']}")],
                    [_button("Cancel", f"project:open:{project_id}")],
                ]
                await _show(update, context, "Send the academic level you want us to use (up to 100 characters).", InlineKeyboardMarkup(rows))
                return
            level = ACADEMIC_LEVELS.get(level_code)
            if not level:
                return
            skipped = _skipped_items(project)
            skipped.discard("academic_level")
            changed = await _repo(context).update_user_fields(project_id, user.id, {
                "academic_level": level, "skipped_fields": sorted(skipped),
            })
            if changed:
                await _repo(context).record_event(project_id, user.id, "FIELD_UPDATED", {"field": "academic_level", "value": level})
                await _show_project_dashboard(update, context, changed, notice="Academic level saved.")
            return
        if data.startswith("project:field:"):
            project_id, field_code = parts[2], parts[3]
            field = FIELD_KEYS_BY_CODE.get(field_code, "")
            project_id = _parse_project_id(project_id)
            project = await _repo(context).get_for_user(project_id, user.id)
            if not project or project.get("status") != "DRAFT" or field not in FIELDS:
                await _show(update, context, "This field can no longer be edited. Open your project list to see the latest status.", InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
                return
            label, limit, _required = FIELDS[field]
            if field == "deadline":
                today = _local_today(context)
                await _show(
                    update, context,
                    f"<b>Choose a deadline</b> for <code>{escape(str(project.get('project_code') or ''))}</code>\nCurrent: {escape(str(project.get('deadline') or 'not selected')[:10])}",
                    _deadline_calendar(project_id, today.year, today.month, today),
                )
                return
            if field == "academic_level":
                rows = [
                    [_button("📘 Diploma / Certificate", f"project:level:{project_id}:diploma"), _button("🎓 Bachelor's Degree", f"project:level:{project_id}:degree")],
                    [_button("🎓 Master's Degree", f"project:level:{project_id}:master"), _button("🎓 PhD / Doctorate", f"project:level:{project_id}:phd")],
                    [_button("Other (send text)", f"project:level:{project_id}:other")],
                    [_button("🟨 Skip this field", f"project:skip:{project_id}:{FIELD_CODES[field]}")],
                    [_button("Cancel", f"project:open:{project_id}")],
                ]
                await _show(update, context,
                    f"<b>Choose academic level</b> for <code>{escape(str(project.get('project_code') or ''))}</code>.",
                    InlineKeyboardMarkup(rows))
                return
            context.user_data["academic_project_pending"] = {"kind": "field", "project_id": project_id, "field": field}
            rows = []
            rows.append([_button("🟨 Skip this field", f"project:skip:{project_id}:{FIELD_CODES[field]}")])
            rows.append([_button("Cancel", f"project:open:{project_id}")])
            hint = "Use YYYY-MM-DD." if field == "deadline" else f"Maximum {limit} characters."
            await _show(update, context, f"Send the <b>{escape(label)}</b> for <code>{escape(str(project['project_code']))}</code>.\n{hint}", InlineKeyboardMarkup(rows))
            return
        if data.startswith("project:skip:"):
            project_id, field_code = parts[2], parts[3]
            field = FIELD_KEYS_BY_CODE.get(field_code, "")
            project_id = _parse_project_id(project_id)
            project = await _repo(context).get_for_user(project_id, user.id)
            if project and project.get("status") == "DRAFT" and field in _draft_field_keys(project):
                skipped = _skipped_items(project)
                skipped.add(field)
                updated = await _repo(context).update_user_fields(project_id, user.id, {
                    field: None, "skipped_fields": sorted(skipped),
                })
                if updated:
                    await _repo(context).record_event(project_id, user.id, "FIELD_SKIPPED", {"field": field})
                context.user_data.pop("academic_project_pending", None)
                project = await _repo(context).get_for_user(project_id, user.id)
                if project:
                    await _show_project_dashboard(update, context, project)
            return
        if data.startswith("project:skipfile:"):
            project_id, key = parts[2], parts[3]
            project_id = _parse_project_id(project_id)
            project = await _repo(context).get_for_user(project_id, user.id)
            if project and project.get("status") == "DRAFT" and key in _customer_file_keys(project):
                skipped = _skipped_items(project)
                skip_key = "instructions" if key == "instructions" else f"file:{key}"
                skipped.add(skip_key)
                patch: dict[str, Any] = {"skipped_fields": sorted(skipped)}
                if key == "instructions":
                    patch["instructions"] = None
                updated = await _repo(context).update_user_fields(project_id, user.id, patch)
                context.user_data.pop("academic_project_pending", None)
                if updated:
                    await _repo(context).record_event(project_id, user.id, "FIELD_SKIPPED", {"field": skip_key})
                    await _show_project_dashboard(update, context, updated)
            return
        if data.startswith("project:file:"):
            project_id, key = parts[2], parts[3]
            project_id = _parse_project_id(project_id)
            if key not in FILE_CATEGORIES:
                return
            project, role = await _open_project_for_actor(project_id, update, context)
            category = FILE_CATEGORIES[key][0]
            customer_file_keys = (
                _customer_file_keys(project) if project and project.get("status") == "DRAFT"
                else {"instructions", "supporting", "research", "revision"}
            )
            allowed = (
                role == "CUSTOMER" and project and project.get("status") not in {"COMPLETED", "CANCELLED"}
                and key in customer_file_keys
            ) or (role == "STAFF" and key == "working" and project and project.get("status") in {"ASSIGNED", "IN_PROGRESS"}) \
                or (role == "ADMIN" and key in {"working", "revision"}) \
                or (role == "ADMIN" and key == "final" and project and project.get("status") == "READY_FOR_DELIVERY")
            if not allowed:
                await _show(update, context, "You do not have access to upload to this project category.", InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
                return
            context.user_data["academic_project_pending"] = {
                "kind": "file", "project_id": project_id, "category": category, "role": role,
                "draft": bool(role == "CUSTOMER" and project.get("status") == "DRAFT"),
            }
            label = _file_prompt_label(project, key) if role == "CUSTOMER" else FILE_CATEGORIES[key][1]
            rows = []
            if role == "CUSTOMER" and project.get("status") == "DRAFT":
                rows.append([_button("🟨 Skip this file", f"project:skipfile:{project_id}:{key}")])
            rows.append([_button("Cancel", f"project:open:{project_id}")])
            await _show(update, context, f"Upload one document or photo for <b>{escape(label)}</b> in project <code>{escape(str(project.get('project_code')))}</code>.", InlineKeyboardMarkup(rows))
            return
        if data.startswith("project:submit:"):
            project_id = _parse_project_id(parts[2])
            current = await _repo(context).get_for_user(project_id, user.id)
            if not current or current.get("status") != "DRAFT":
                await _show(update, context, "This project was already submitted or is no longer editable.", InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
                return
            service_type = str(current.get("service_type") or "").upper()
            fixed_etb = FIXED_ETB_PRICES.get(service_type)
            fixed_payment_result: dict[str, Any] | None = None
            if fixed_etb is not None:
                if config.demo_mode:
                    await _show(update, context, "Project coin payments are disabled in this free personal demo. No coins were deducted.", InlineKeyboardMarkup([[_button("Main Dashboard", "user:main")]]))
                    return
                coin_rate = config.system_coin_topup_rate
                if coin_rate is None:
                    await _show(update, context, "The coin-to-ETB conversion is not configured. No coins were deducted; contact the administrator.", InlineKeyboardMarkup([[_button("My Project", f"project:open:{project_id}"), _button("Main Dashboard", "user:main")]]))
                    return
                fixed_payment_result = await _repo(context).submit_fixed_price_with_coins(
                    project_id,
                    user.id,
                    coin_rate,
                    config.max_referral_reward_percentage,
                    config.referral_risk_review_enabled,
                )
                outcome = str(fixed_payment_result.get("outcome") or "")
                if outcome == "INSUFFICIENT_BALANCE":
                    balance = Decimal(str(fixed_payment_result.get("balance") or 0))
                    required = Decimal(str(fixed_payment_result.get("required_coins") or 0))
                    await _show(update, context,
                        f"This project costs <b>{fixed_etb:,.0f} ETB</b> ({required:.2f} system coins). Your balance is {balance:.2f} coins, so nothing was deducted.",
                        InlineKeyboardMarkup([[_button("💼 Top Up Coins", "wallet:home")], [_button("Return to Project", f"project:open:{project_id}")]]))
                    return
                if outcome == "INCOMPLETE":
                    files = await _repo(context).files(project_id)
                    missing = _missing_required_items(current, files)
                    message = "Complete these required items before submitting: " + ", ".join(missing) + "." if missing else "Complete the required project details before submitting."
                    await _show(update, context, escape(message), InlineKeyboardMarkup([[_button("Return to Project", f"project:open:{project_id}")]]))
                    return
                if outcome == "ALREADY_SUBMITTED":
                    existing = fixed_payment_result.get("project")
                    if isinstance(existing, dict):
                        await _show_project_dashboard(update, context, existing)
                    return
                if outcome != "PAID" or not isinstance(fixed_payment_result.get("project"), dict):
                    raise RuntimeError(f"Fixed-price project submission failed: {outcome or 'unknown'}")
                project = fixed_payment_result["project"]
                await _services(context)["referrals"].notify_project_payment_reward(fixed_payment_result.get("commission"))
            else:
                project = await _repo(context).submit(project_id, user.id)
            if not project:
                files = await _repo(context).files(project_id) if current else []
                missing = []
                if current:
                    missing = _missing_required_items(current, files)
                message = "Complete these required items before submitting: " + ", ".join(missing) + "." if missing else "This project was already submitted or could not be submitted."
                await _show(update, context, escape(message), InlineKeyboardMarkup([[_button("Return to Project", f"project:open:{project_id}")]]))
                return
            files = await _repo(context).files(project_id)
            customer_name = user.full_name or user.first_name or "Telegram customer"
            username = f"@{user.username}" if user.username else "Not set"
            notice_lines = [
                "🔔 <b>New Academic Project</b>",
                f"Project: <code>{escape(project['project_code'])}</code>",
                f"Type: {escape(SERVICE_LABELS.get(str(project['service_type']), str(project['service_type'])))}",
                f"Customer Telegram ID: <code>{user.id}</code>",
                f"Customer: {escape(customer_name[:120])} · {escape(username)}",
                *_intake_summary_lines(project, files),
                f"Attachments: {len(files)} · files are stored privately in the project channel",
                (
                    f"Fixed price paid: {Decimal(str(project.get('quoted_amount') or fixed_etb)):.2f} ETB · "
                    f"{Decimal(str(project.get('paid_system_coins') or 0)):.2f} coins"
                    if project.get("paid_system_coins") is not None else "Status: Submitted"
                ),
            ]
            await _notify_admins(context,
                "\n".join(notice_lines),
                InlineKeyboardMarkup([[_button("📋 Open Project", f"project:admin:open:{project_id}"), _button("📁 View Files", f"project:admin:files:{project_id}")]]),
            )
            await _deliver_submission_brief_to_admins(context, project)
            await _show_project_dashboard(update, context, project)
            return
        if data.startswith("project:cancel:"):
            project_id = _parse_project_id(parts[2])
            project = await _repo(context).cancel_draft(project_id, user.id)
            if project:
                await _repo(context).record_event(project_id, user.id, "CANCELLED", {"source": "customer"})
            await show_user_projects(
                update, context,
                notice=("The canceled draft was removed from My Projects." if project
                        else "Only an editable draft can be canceled."),
            )
            return
        if data.startswith("project:open:"):
            project_id = _parse_project_id(parts[2])
            project, role = await _open_project_for_actor(project_id, update, context)
            if not project:
                await _show(update, context, "Project not found or you do not have access to it.", InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
            elif role == "ADMIN":
                await _admin_project_detail(update, context, project)
            elif role == "STAFF":
                await _staff_project_detail(update, context, project)
            else:
                await _show_project_dashboard(update, context, project)
            return
        if data.startswith("project:quote:accept:") or data.startswith("project:quote:decline:"):
            if admin:
                return
            action = parts[2]
            project_id = _parse_project_id(parts[3])
            project = await _repo(context).get_for_user(project_id, user.id)
            if not project or project.get("status") != "QUOTED":
                return
            if action == "accept":
                project = await _repo(context).update_admin(project_id, {"status": "AWAITING_PAYMENT"}, user.id, "QUOTE_ACCEPTED")
                if project:
                    await _notify_admins(context, f"Customer accepted the quotation for <code>{escape(project['project_code'])}</code>. Verify payment through your normal process.", InlineKeyboardMarkup([[_button("Open Project", f"project:admin:open:{project_id}")]]))
                    await _notify_customer(context, project, "Thanks. The quotation was accepted. An administrator will confirm payment and start the project.")
            else:
                project = await _repo(context).update_admin(project_id, {"status": "CANCELLED"}, user.id, "QUOTE_DECLINED")
                if project:
                    await _notify_admins(context, f"The customer declined the quotation for <code>{escape(project['project_code'])}</code>.")
            if project:
                await _show_project_dashboard(update, context, project)
            return
        if data.startswith("project:progress:"):
            project_id = _parse_project_id(parts[2])
            project, role = await _open_project_for_actor(project_id, update, context)
            if role not in {"ADMIN", "STAFF"} or not project or project.get("status") not in {"ASSIGNED", "IN_PROGRESS"}:
                return
            values = list(range(10, 100, 10))
            rows = [
                [_button(f"{value}%", f"project:setprogress:{project_id}:{value}") for value in values[index:index + 4]]
                for index in range(0, len(values), 4)
            ]
            rows.append([_button("100% · Send to QC", f"project:setprogress:{project_id}:100")])
            rows.append([_button("Back", f"project:admin:open:{project_id}" if role == "ADMIN" else f"project:staff:open:{project_id}")])
            await _show(update, context, f"<b>Progress · {escape(project['project_code'])}</b>\nCurrent: {int(project.get('progress_percent') or 0)}%\nChoose the new completion percentage.", InlineKeyboardMarkup(rows))
            return
        if data.startswith("project:setprogress:"):
            project_id = _parse_project_id(parts[2])
            value = int(parts[3])
            if not 10 <= value <= 100 or value % 10:
                return
            project, role = await _open_project_for_actor(project_id, update, context)
            if role not in {"ADMIN", "STAFF"} or not project or project.get("status") not in {"ASSIGNED", "IN_PROGRESS"}:
                return
            context.user_data["academic_project_pending"] = {
                "kind": "progress_note", "project_id": project_id, "progress_percent": value, "role": role,
            }
            back = f"project:admin:open:{project_id}" if role == "ADMIN" else f"project:staff:open:{project_id}"
            await _show(update, context,
                f"Write a clear progress note for <code>{escape(project['project_code'])}</code> (10–2,000 characters). The customer will receive this note with the completion bar.",
                InlineKeyboardMarkup([[_button("Cancel", back)]]))
            return
        if data.startswith("project:delivery:accept:") or data.startswith("project:delivery:revision:"):
            project_id = _parse_project_id(parts[3])
            project = await _repo(context).get_for_user(project_id, user.id)
            if not project or project.get("status") != "DELIVERED":
                return
            if data.startswith("project:delivery:accept:"):
                project = await _repo(context).update_admin(project_id, {"status": "COMPLETED"}, user.id, "DELIVERY_ACCEPTED")
                if project:
                    await _notify_admins(context, f"Customer accepted delivery for <code>{escape(project['project_code'])}</code>.")
                    await _show(update, context, f"Thank you for confirming delivery of <b>{escape(project['project_code'])}</b>.", InlineKeyboardMarkup([[_button("My Projects", "project:list"), _button("Main Dashboard", "user:main")]]))
            else:
                context.user_data["academic_project_pending"] = {"kind": "revision", "project_id": project_id}
                await _show(update, context, "Tell us what needs revision in one message (up to 2,000 characters).", InlineKeyboardMarkup([[_button("Cancel", f"project:open:{project_id}")]]))
            return
    except (ValueError, InvalidOperation, KeyError) as exc:
        logger.info("Invalid or expired academic project action", extra={"error_type": type(exc).__name__})
        await _show(update, context, "That project action expired. Reopen the project menu and try again.", InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
    except Exception as exc:
        logger.exception("Academic project action failed", extra={"error_type": type(exc).__name__})
        message = "The project feature is unavailable. Confirm migrations 007, 008, 012, 013, and 014 have been applied, then try again."
        await _show(update, context, message, InlineKeyboardMarkup([[_button("Main Dashboard", "user:main")]]), parse_mode=None)


async def project_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    pending = context.user_data.get("academic_project_pending")
    message = update.effective_message
    user = update.effective_user
    if not isinstance(pending, dict) or not message or not user:
        return False
    if not update.effective_chat or update.effective_chat.type != "private":
        return False
    if pending.get("kind") == "quote" and _services(context)["config"].demo_mode:
        context.user_data.pop("academic_project_pending", None)
        await reply_localized(message, "Project quotations are disabled in this free personal demo.", user.id,
            reply_markup=InlineKeyboardMarkup([[_button("My Projects", "project:list"), _button("Main Dashboard", "user:main")]]))
        return True
    kind = pending.get("kind")
    raw = (message.text or "").strip()
    project_id = str(pending.get("project_id") or "")
    try:
        if kind == "register_staff":
            if user.id not in _services(context)["config"].admin_ids:
                context.user_data.pop("academic_project_pending", None)
                return True
            id_text, separator, name_text = raw.partition("|")
            id_text = id_text.strip()
            display_name = name_text.strip() if separator else ""
            if not id_text.isdigit() or len(id_text) > 19 or not 0 < int(id_text) <= 9_223_372_036_854_775_807:
                await reply_localized(message, "Send a valid numeric Telegram ID, optionally followed by | and a display name.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("Project Staff", "project:admin:staff")]]))
                return True
            staff_id = int(id_text)
            if staff_id in _services(context)["config"].admin_ids:
                await reply_localized(message, "This Telegram account is already an administrator and can take projects directly.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("Project Staff", "project:admin:staff")]]))
                return True
            if len(display_name) > 120:
                await reply_localized(message, "Keep the staff display name under 120 characters.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("Project Staff", "project:admin:staff")]]))
                return True
            saved = await _repo(context).register_staff(staff_id, display_name, user.id)
            if not saved:
                await reply_localized(message, "Staff registration could not be saved. Please retry.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("Project Staff", "project:admin:staff")]]))
                return True
            context.user_data.pop("academic_project_pending", None)
            try:
                await context.bot.send_message(
                    chat_id=staff_id,
                    text="You have been registered as project staff. Open this bot with /start, then use /staffoffers to accept project assignments.",
                )
                notice = f"Registered staff <code>{staff_id}</code>. They were sent the staff instructions."
            except TelegramError:
                notice = f"Registered staff <code>{staff_id}</code>. Ask them to open this bot with /start before you send project offers."
            await _show_staff_registry(update, context, notice=notice)
            return True
        if kind == "field":
            field = str(pending.get("field") or "")
            if field not in FIELDS:
                context.user_data.pop("academic_project_pending", None)
                return False
            project = await _repo(context).get_for_user(project_id, user.id)
            if not project or project.get("status") != "DRAFT":
                context.user_data.pop("academic_project_pending", None)
                await reply_localized(message, "This draft is no longer editable.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
                return True
            _label, limit, _required = FIELDS[field]
            if field == "deadline":
                context.user_data.pop("academic_project_pending", None)
                today = _local_today(context)
                await _show(
                    update, context, "Choose the deadline using the calendar below.",
                    _deadline_calendar(project_id, today.year, today.month, today),
                )
                return True
            if not raw:
                await reply_localized(message, "Send a value, or use Skip this field below.", user.id,
                    reply_markup=InlineKeyboardMarkup([[
                        _button("🟨 Skip this field", f"project:skip:{project_id}:{FIELD_CODES[field]}")
                    ], [_button("Cancel", f"project:open:{project_id}")]]))
                return True
            if len(raw) > limit:
                await reply_localized(message, f"Please keep this field under {limit} characters.", user.id,
                    reply_markup=InlineKeyboardMarkup([[
                        _button("🟨 Skip this field", f"project:skip:{project_id}:{FIELD_CODES[field]}")
                    ], [_button("Cancel", f"project:open:{project_id}")]]))
                return True
            value: Any = raw
            skipped = _skipped_items(project)
            skipped.discard(field)
            changed = await _repo(context).update_user_fields(project_id, user.id, {
                field: value, "skipped_fields": sorted(skipped),
            })
            context.user_data.pop("academic_project_pending", None)
            if changed:
                await _repo(context).record_event(project_id, user.id, "FIELD_UPDATED", {"field": field})
                await _show_project_dashboard(update, context, changed, notice=f"{FIELDS[field][0]} saved.")
            return True
        if kind == "progress_note":
            role = str(pending.get("role") or "")
            value = int(pending.get("progress_percent") or 0)
            if role not in {"ADMIN", "STAFF"} or not 10 <= value <= 100 or value % 10:
                context.user_data.pop("academic_project_pending", None)
                return True
            if len(raw) < 10 or len(raw) > 2000:
                back = f"project:admin:open:{project_id}" if role == "ADMIN" else f"project:staff:open:{project_id}"
                await reply_localized(message, "Please send a detailed progress note in 10–2,000 characters.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("Cancel", back)]]))
                return True
            project = await _repo(context).get_for_admin(project_id) if role == "ADMIN" else await _repo(context).get_for_staff(project_id, user.id)
            if not project or project.get("status") not in {"ASSIGNED", "IN_PROGRESS"}:
                context.user_data.pop("academic_project_pending", None)
                await reply_localized(message, "This project is no longer accepting progress updates.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
                return True
            patch = {"progress_percent": value, "status": "QUALITY_CONTROL" if value == 100 else "IN_PROGRESS"}
            details = {"progress_percent": value, "note": raw}
            if role == "ADMIN":
                changed = await _repo(context).update_admin(project_id, patch, user.id, "PROGRESS_UPDATED", details)
            else:
                changed = await _repo(context).update_staff(project_id, user.id, patch, "PROGRESS_UPDATED", details)
            context.user_data.pop("academic_project_pending", None)
            if changed:
                if value == 100:
                    await _notify_admins(context,
                        f"✅ Project <code>{escape(changed['project_code'])}</code> reached 100% and is ready for quality control.\n{escape(raw)}",
                        InlineKeyboardMarkup([[_button("Open Project", f"project:admin:open:{project_id}")]]))
                progress_keyboard = InlineKeyboardMarkup([[
                    _button("📋 View Project", f"project:open:{project_id}"),
                    _button("📁 My Projects", "project:list"),
                ]])
                await _notify_customer(context, changed, _customer_progress_notice(changed, value, raw), progress_keyboard)
                if role == "ADMIN":
                    await _admin_project_detail(update, context, changed)
                else:
                    await _staff_project_detail(update, context, changed)
            return True
        if kind == "quote":
            if user.id not in _services(context)["config"].admin_ids:
                context.user_data.pop("academic_project_pending", None)
                return True
            value = Decimal(raw)
            if not value.is_finite() or value <= 0 or value > Decimal("9999999999.99") or value.as_tuple().exponent < -2:
                await reply_localized(message, "Enter a positive quotation amount with at most two decimal places, such as 1250 or 1250.50.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("Project", f"project:admin:open:{project_id}")]]))
                return True
            project = await _repo(context).get_for_admin(project_id)
            if not project or project.get("status") not in {"SUBMITTED", "UNDER_REVIEW"}:
                context.user_data.pop("academic_project_pending", None)
                await reply_localized(message, "This project is no longer eligible for a quotation.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("Project Queue", "project:admin:list")]]))
                return True
            changed = await _repo(context).update_admin(project_id, {
                "status": "QUOTED", "quoted_amount": str(value), "quote_currency": "ETB",
            }, user.id, "QUOTE_SENT", {"quoted_amount": str(value), "currency": "ETB"})
            context.user_data.pop("academic_project_pending", None)
            if changed:
                keyboard = InlineKeyboardMarkup([[
                    _button("✅ Accept quotation", f"project:quote:accept:{project_id}"),
                    _button("Decline", f"project:quote:decline:{project_id}"),
                ]])
                await _notify_customer(context, changed,
                    f"Quotation for <b>{escape(changed['project_code'])}</b>: <b>{value:.2f} ETB</b>. Accepting the quote does not confirm payment; an administrator will verify payment separately.", keyboard)
                await _show(update, context, f"Quotation sent for <code>{escape(changed['project_code'])}</code>: {value:.2f} ETB.", _status_keyboard(changed, "ADMIN", _services(context)["config"].demo_mode))
            return True
        if kind == "assign_staff":
            if user.id not in _services(context)["config"].admin_ids:
                context.user_data.pop("academic_project_pending", None)
                return True
            if not raw.isdigit() or len(raw) > 19 or not 0 < int(raw) <= 9_223_372_036_854_775_807:
                await reply_localized(message, "Send a valid numeric Telegram user ID.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("Project", f"project:admin:open:{project_id}")]]))
                return True
            staff_id = int(raw)
            project = await _repo(context).get_for_admin(project_id)
            if not project or project.get("status") not in {"ASSIGNED", "IN_PROGRESS", "REVISION_REQUESTED"}:
                context.user_data.pop("academic_project_pending", None)
                await reply_localized(message, "This project is not available for manual reassignment. Offer an unassigned paid project to registered staff first.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("Project Queue", "project:admin:list")]]))
                return True
            assigned_status = "IN_PROGRESS" if project.get("status") == "REVISION_REQUESTED" else "ASSIGNED"
            assignment_patch = {"status": assigned_status, "assigned_staff_telegram_user_id": staff_id}
            if project.get("status") == "REVISION_REQUESTED":
                assignment_patch["progress_percent"] = 90
            changed = await _repo(context).update_admin(project_id, assignment_patch, user.id, "STAFF_ASSIGNED", {"staff_telegram_user_id": staff_id})
            context.user_data.pop("academic_project_pending", None)
            if changed:
                await _notify_customer(context, changed, f"A staff member has been assigned to project <b>{escape(changed['project_code'])}</b>.")
                deadline_line = f"\nDeadline: {escape(str(changed['deadline'])[:10])}" if changed.get("deadline") else ""
                try:
                    await context.bot.send_message(
                        chat_id=staff_id,
                        text=f"👨‍💻 <b>New Project Assigned</b>\nProject: <code>{escape(changed['project_code'])}</code>\nType: {escape(SERVICE_LABELS.get(str(changed['service_type']), str(changed['service_type'])))}{deadline_line}",
                        reply_markup=InlineKeyboardMarkup([[_button("📋 View Project", f"project:staff:open:{project_id}")]]),
                        parse_mode="HTML",
                    )
                except TelegramError:
                    await _notify_admins(context, f"Project <code>{escape(changed['project_code'])}</code> was assigned, but Telegram could not message staff user <code>{staff_id}</code>. They must start the bot before notifications can be delivered.")
                await _show(update, context, f"Project assigned to Telegram user <code>{staff_id}</code>.", _status_keyboard(changed, "ADMIN", _services(context)["config"].demo_mode))
            return True
        if kind == "revision":
            project = await _repo(context).get_for_user(project_id, user.id)
            if not project or project.get("status") != "DELIVERED":
                context.user_data.pop("academic_project_pending", None)
                await reply_localized(message, "This project is no longer available for a revision request.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
                return True
            if not 2 <= len(raw) <= 2000:
                await reply_localized(message, "Please describe the requested changes in 2–2,000 characters.", user.id,
                    reply_markup=InlineKeyboardMarkup([[_button("Cancel", f"project:open:{project_id}")]]))
                return True
            changed = await _repo(context).update_admin(project_id, {"status": "REVISION_REQUESTED"}, user.id, "REVISION_REQUESTED", {"description": raw})
            context.user_data.pop("academic_project_pending", None)
            if changed:
                await _notify_admins(context, f"🔄 Revision requested for <code>{escape(changed['project_code'])}</code>\n{escape(raw)}", InlineKeyboardMarkup([[_button("Open Project", f"project:admin:open:{project_id}")]]))
                await _show(update, context, f"Your revision request for <b>{escape(changed['project_code'])}</b> was sent to the team.", InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
            return True
    except (InvalidOperation, ValueError):
        await reply_localized(message, "That value could not be saved. Please check it and try again.", user.id,
            reply_markup=InlineKeyboardMarkup([[_button("Return to Project", f"project:open:{project_id}")]]) if project_id else
            InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
        return True
    except Exception as exc:
        logger.warning("Academic project text action failed", extra={"error_type": type(exc).__name__})
        await reply_localized(message, "I couldn't save that change. Try again, or return to My Projects.", user.id, reply_markup=InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
        return True
    return False


def _attachment(message: Any) -> tuple[str, str, str, int | None, str, str] | None:
    document = message.document
    if document:
        return (document.file_id, document.file_unique_id, document.file_name or "project-document", document.file_size, document.mime_type or "application/octet-stream", "DOCUMENT")
    if message.photo:
        photo = message.photo[-1]
        return (photo.file_id, photo.file_unique_id, "project-photo.jpg", photo.file_size, "image/jpeg", "PHOTO")
    return None


def _file_retry_keyboard(pending: dict[str, Any]) -> InlineKeyboardMarkup:
    project_id = str(pending.get("project_id") or "")
    role = str(pending.get("role") or "")
    category = str(pending.get("category") or "")
    rows: list[list[InlineKeyboardButton]] = []
    if role == "CUSTOMER" and pending.get("draft"):
        key = {
            "CUSTOMER_INSTRUCTIONS": "instructions",
            "SUPPORTING_MATERIALS": "supporting",
            "RESEARCH_DATA": "research",
        }.get(category)
        if key:
            rows.append([_button("🟨 Skip this file", f"project:skipfile:{project_id}:{key}")])
    rows.append([_button("Cancel", f"project:open:{project_id}")])
    return InlineKeyboardMarkup(rows)


async def project_file_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    pending = context.user_data.get("academic_project_pending")
    message = update.effective_message
    user = update.effective_user
    if not isinstance(pending, dict) or pending.get("kind") != "file" or not message or not user:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        return
    attachment = _attachment(message)
    if not attachment:
        await reply_localized(message, "Send one document or photo, or choose an option below.", user.id,
            reply_markup=_file_retry_keyboard(pending))
        return
    file_id, unique_id, file_name, size, mime_type, media_type = attachment
    if size and size > 20 * 1024 * 1024:
        await reply_localized(message, "This file is over 20 MB. Send a smaller copy, or choose an option below.", user.id,
            reply_markup=_file_retry_keyboard(pending))
        return
    project_id = str(pending.get("project_id") or "")
    category = str(pending.get("category") or "")
    role = str(pending.get("role") or "")
    project, actual_role = await _open_project_for_actor(project_id, update, context)
    if not project or actual_role != role or category not in {v[0] for v in FILE_CATEGORIES.values()}:
        context.user_data.pop("academic_project_pending", None)
        await reply_localized(message, "This project upload is no longer authorized. Reopen the project to continue.", user.id,
            reply_markup=InlineKeyboardMarkup([[_button("My Projects", "project:list")]]))
        return
    storage_channel = _services(context)["config"].project_storage_channel_id.strip()
    if not storage_channel:
        await reply_localized(message, "Project file storage is not configured yet. Please contact support before retrying.", user.id,
            reply_markup=_file_retry_keyboard(pending))
        return
    storage_channel_id: int | None = None
    storage_message_id: int | None = None
    try:
        storage_chat: int | str = int(storage_channel) if storage_channel.lstrip("-").isdigit() else storage_channel
        channel_chat = await context.bot.get_chat(storage_chat)
        if str(channel_chat.type) != "channel":
            await reply_localized(message, "The configured project file destination is not a Telegram channel. Please contact support.", user.id,
                reply_markup=_file_retry_keyboard(pending))
            return
        caption = (
            f"PROJECT: {project['project_code']}\nCATEGORY: {category}\nFILE: {file_name[:180]}\n"
            f"UPLOADED_BY: {role}\nTELEGRAM_USER_ID: {user.id}\nDATE: {datetime.now(timezone.utc).date().isoformat()}"
        )
        copied = await context.bot.copy_message(
            chat_id=channel_chat.id, from_chat_id=message.chat_id, message_id=message.message_id, caption=caption,
        )
        storage_channel_id = int(channel_chat.id)
        storage_message_id = int(copied.message_id)
    except TelegramError as exc:
        logger.warning("Project file could not be copied to the configured storage channel", extra={"error_type": type(exc).__name__})
        await reply_localized(message, "Telegram could not store this file in the project channel. Check the file and try again shortly.", user.id,
            reply_markup=_file_retry_keyboard(pending))
        return
    row = {
        "project_id": project_id,
        "category": category,
        "uploaded_by_telegram_user_id": user.id,
        "uploader_role": role,
        "file_name": file_name[:255],
        "mime_type": mime_type[:150],
        "file_size_bytes": size,
        "telegram_file_id": file_id,
        "telegram_file_unique_id": unique_id,
        "telegram_media_type": media_type,
        "source_chat_id": message.chat_id,
        "source_message_id": message.message_id,
        "storage_channel_id": storage_channel_id,
        "storage_message_id": storage_message_id,
    }
    try:
        saved = await _repo(context).save_file(row)
        if not saved:
            raise RuntimeError("File record was not returned")
        await _repo(context).record_event(project_id, user.id, "FILE_UPLOADED", {"category": category, "file_name": file_name[:180]})
    except Exception as exc:
        logger.warning("Academic project file record failed", extra={"error_type": type(exc).__name__})
        await reply_localized(message, "The project file could not be recorded. Please retry the upload.", user.id,
            reply_markup=_file_retry_keyboard(pending))
        return
    context.user_data.pop("academic_project_pending", None)
    if role == "CUSTOMER" and project.get("status") == "DRAFT":
        skipped = _skipped_items(project)
        skip_key = "instructions" if category == "CUSTOMER_INSTRUCTIONS" else {
            "SUPPORTING_MATERIALS": "file:supporting",
            "RESEARCH_DATA": "file:research",
        }.get(category)
        if skip_key:
            skipped.discard(skip_key)
            project = await _repo(context).update_user_fields(project_id, user.id, {
                "skipped_fields": sorted(skipped),
            }) or project
    if role == "CUSTOMER" and project.get("status") not in {"DRAFT", "CANCELLED"}:
        await _notify_admins(context, f"📎 New customer file for <code>{escape(project['project_code'])}</code>: {escape(file_name[:160])} ({escape(_file_category_label(project, category))}).", InlineKeyboardMarkup([[_button("Open Project", f"project:admin:open:{project_id}"), _button("View Files", f"project:admin:files:{project_id}")]]))
    elif role == "STAFF":
        await _notify_admins(context, f"📎 Staff uploaded a working file for <code>{escape(project['project_code'])}</code>: {escape(file_name[:160])}.", InlineKeyboardMarkup([[_button("Open Project", f"project:admin:open:{project_id}")]]))
    if role == "ADMIN":
        project = await _repo(context).get_for_admin(project_id)
        if project:
            files = await _repo(context).files(project_id)
            await _show(update, context,
                f"✅ Saved {escape(file_name)} to {escape(category.replace('_', ' ').title())}.\n\n" + _detail_text(project, files),
                _status_keyboard(project, "ADMIN", _services(context)["config"].demo_mode))
    elif role == "STAFF":
        project = await _repo(context).get_for_staff(project_id, user.id)
        if project:
            files = await _repo(context).files(project_id)
            await _show(update, context,
                f"✅ Saved {escape(file_name)} to {escape(category.replace('_', ' ').title())}.\n\n" + _detail_text(project, files),
                _status_keyboard(project, "STAFF", _services(context)["config"].demo_mode))
    else:
        project = await _repo(context).get_for_user(project_id, user.id)
        if project:
            await _show_project_dashboard(update, context, project, notice=f"File received: {file_name}.")


def register_academic_project_handlers(application: Application) -> None:
    application.add_handler(CallbackQueryHandler(project_callback, pattern=r"^project:"))
    application.add_handler(CommandHandler("projects", project_command))
    application.add_handler(CommandHandler("staffprojects", staff_projects_command))
    application.add_handler(CommandHandler("staffoffers", staff_offers_command))
