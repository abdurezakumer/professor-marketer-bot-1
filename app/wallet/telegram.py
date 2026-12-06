from __future__ import annotations

import logging
import asyncio
import hashlib
import re
from io import BytesIO
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Any
from uuid import UUID, uuid4

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import Application, CallbackQueryHandler, ContextTypes

from app.i18n import reply_localized, translate, translate_markup
from app.security import require_admin

logger = logging.getLogger(__name__)


def _services(context: ContextTypes.DEFAULT_TYPE) -> dict[str, Any]:
    return context.application.bot_data["services"]


def _button(label: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=data)


async def _show(update: Update, text: str, keyboard: InlineKeyboardMarkup | None = None) -> None:
    user_id = update.effective_user.id if update.effective_user else None
    text = translate(text, user_id)
    keyboard = translate_markup(keyboard, user_id)
    if update.callback_query:
        await update.callback_query.edit_message_text(
            text, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True,
        )
    elif update.effective_message:
        await update.effective_message.reply_text(
            text, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True,
        )


def _wallet_keyboard(demo_mode: bool = False) -> InlineKeyboardMarkup:
    rows = [] if demo_mode else [[_button("➕ Top Up Coins", "wallet:topup")]]
    rows.append([_button("Main Dashboard", "user:main")])
    return InlineKeyboardMarkup(rows)


def _provider_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [_button("🏦 CBE", "wallet:provider:cbe"), _button("📱 Telebirr", "wallet:provider:telebirr")],
        [_button("Cancel", "wallet:cancel")],
    ])


def _topup_package_keyboard() -> InlineKeyboardMarkup:
    packages = (50, 100, 200, 500, 1000, 3000)
    rows = [
        [_button(f"{amount:,} coins", f"wallet:package:{amount}") for amount in packages[index:index + 2]]
        for index in range(0, len(packages), 2)
    ]
    rows.extend([
        [_button("Other amount", "wallet:other")],
        [_button("Cancel", "wallet:cancel")],
    ])
    return InlineKeyboardMarkup(rows)


def _receipt_input_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_button("Cancel", "wallet:cancel")]])


def _extract_transaction_id(provider: str, content: str) -> str | None:
    text = " ".join((content or "").split())
    if not text:
        return None
    if provider.lower() == "cbe":
        direct_link = re.search(
            r"https?://(?:mbreceipt|mbreciept)\.cbe\.com\.et/v2-([A-Za-z0-9_-]{6,100})",
            text, flags=re.IGNORECASE,
        )
        if direct_link:
            return direct_link.group(1)
    # Prefer receipt labels in SMS/OCR. A raw reference is also accepted.
    label = re.search(
        r"(?:transaction|trans(?:action)?\s*id|reference|ref(?:erence)?|txn|tid|receipt|order)"
        r"\s*(?:id|no\.?|number|#)?\s*(?:is|:|=|#|-)?\s*([A-Za-z0-9][A-Za-z0-9-]{5,59})",
        text, flags=re.IGNORECASE,
    )
    candidates: list[str] = []
    if label:
        candidates.append(label.group(1))
    for url_token in re.findall(r"(?:TID=|/v2/|/)([A-Za-z0-9][A-Za-z0-9-]{7,59})", text, flags=re.IGNORECASE):
        candidates.append(url_token)
    for token in re.findall(r"(?<![A-Za-z0-9])[A-Za-z0-9][A-Za-z0-9-]{7,39}(?![A-Za-z0-9])", text):
        has_letter = any(c.isalpha() for c in token)
        has_digit = any(c.isdigit() for c in token)
        # Ethiopian payment references usually mix letters and digits; long all-digit IDs are allowed too.
        if (has_letter and has_digit) or (token.isdigit() and 10 <= len(token) <= 18):
            candidates.append(token)
    compact = re.sub(r"\s+", "", text)
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{7,39}", compact):
        candidates.append(compact)
    for candidate in candidates:
        normalized = re.sub(r"[^A-Z0-9]", "", candidate.upper())
        if 6 <= len(normalized) <= 60 and any(c.isdigit() for c in normalized):
            return normalized
    return None


def _receipt_ocr(data: bytes) -> str:
    from PIL import Image, ImageOps
    import pytesseract

    with Image.open(BytesIO(data)) as source:
        if source.width * source.height > 24_000_000:
            raise ValueError("The screenshot is too large to read safely. Send a smaller image or the transaction ID.")
        image = ImageOps.exif_transpose(source).convert("RGB")
        return pytesseract.image_to_string(image, config="--psm 6")[:4000]


def _display_datetime(value: Any) -> str:
    return escape(str(value or "Not provided by provider")[:80])


async def show_user_wallet(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    service = _services(context)["wallet"]
    try:
        balance = await service.balance(user.id)
        requests = await service.requests_for_user(user.id)
        ledger = await service.ledger_for_user(user.id)
    except Exception as exc:
        logger.warning("System coin wallet is unavailable", extra={"error_type": type(exc).__name__})
        await _show(
            update,
            "<b>💼 Wallet</b>\nThe system coin wallet is not available yet. The administrator may need to apply migrations 005, 006, and 016.",
            InlineKeyboardMarkup([[_button("Main Dashboard", "user:main")]]),
        )
        return

    demo_mode = _services(context)["config"].demo_mode
    lines = [f"<b>💼 System Coin Wallet</b>\nBalance: <b>{balance:.2f} coins</b>"]
    if demo_mode:
        lines.append("\nTop-ups are disabled in this free personal demo.")
    if requests:
        lines.append("\n<b>Recent top-ups</b>")
        for request in requests[:5]:
            status = str(request.get("status") or "PENDING").replace("_", " ").title()
            date = str(request.get("created_at") or "")[:10]
            lines.append(f"• {Decimal(str(request.get('amount') or 0)):.2f} coins · {escape(status)} · {escape(date)}")
            if request.get("payment_provider"):
                provider_name = "CBE" if request["payment_provider"] == "cbe" else "Telebirr"
                lines.append(f"  {provider_name} · {escape(str(request.get('payment_verification_status') or 'NOT_CHECKED').replace('_',' ').title())}")
            if request.get("payment_payer_name"):
                lines.append(f"  Bank payer: {escape(str(request['payment_payer_name'])[:100])}")
            if request.get("payment_transaction_at"):
                lines.append(f"  Bank time: {_display_datetime(request['payment_transaction_at'])}")
            if request.get("review_note"):
                lines.append(f"  {escape(str(request['review_note'])[:200])}")
    if ledger:
        lines.append("\n<b>Recent wallet activity</b>")
        for entry in ledger[:5]:
            label = str(entry.get("entry_type") or "ACTIVITY").replace("_", " ").title()
            date = str(entry.get("created_at") or "")[:10]
            lines.append(f"• {escape(label)} · {Decimal(str(entry.get('amount') or 0)):+.2f} · {escape(date)}")
    await _show(update, "\n".join(lines), _wallet_keyboard(demo_mode))


async def wallet_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not user:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await query.answer(translate("Open the bot in a private chat to use your wallet.", user.id), show_alert=True)
        return
    context.user_data.pop("customer_dashboard_pending", None)
    data = query.data or ""
    is_topup_action = (
        data in {"wallet:topup", "wallet:other"}
        or data.startswith("wallet:package:")
        or data.startswith("wallet:provider:")
    )
    if is_topup_action and _services(context)["config"].demo_mode:
        context.user_data.pop("wallet_pending", None)
        await query.answer("Coin top-ups are disabled in this free demo.", show_alert=True)
        await show_user_wallet(update, context)
        return
    await query.answer()
    if data == "wallet:home":
        context.user_data.pop("wallet_pending", None)
        await show_user_wallet(update, context)
    elif data == "wallet:topup":
        context.user_data["wallet_pending"] = {"kind": "topup_package"}
        await _show(
            update,
            "<b>Top up your system coins</b>\nChoose a package. After payment, send the SMS text or .txt file, transaction ID, or receipt screenshot. The bot checks the provider's receipt page. Receipts over 72 hours old expire; unmatched receipts go to admin review.",
            _topup_package_keyboard(),
        )
    elif data == "wallet:other":
        action = context.user_data.get("wallet_pending")
        if not isinstance(action, dict) or action.get("kind") != "topup_package":
            await show_user_wallet(update, context)
            return
        context.user_data["wallet_pending"] = {"kind": "topup_amount"}
        await _show(
            update,
            "Send the number of coins you want to purchase. You can use up to two decimal places.",
            _receipt_input_keyboard(),
        )
    elif data.startswith("wallet:package:"):
        action = context.user_data.get("wallet_pending")
        try:
            amount = int(data.rsplit(":", 1)[1])
        except (ValueError, IndexError):
            amount = 0
        if not isinstance(action, dict) or action.get("kind") != "topup_package" or amount not in {50, 100, 200, 500, 1000, 3000}:
            context.user_data.pop("wallet_pending", None)
            await _show(update, "That coin package expired. Open Wallet and choose a package again.", _wallet_keyboard())
            return
        context.user_data["wallet_pending"] = {
            "kind": "topup_provider", "amount": str(amount), "idempotency_key": str(uuid4()),
        }
        await _show(update, f"You selected <b>{amount:,} system coins</b>. Choose your payment provider:", _provider_keyboard())
    elif data.startswith("wallet:provider:"):
        provider = data.rsplit(":", 1)[1]
        if provider not in {"cbe", "telebirr"}:
            await show_user_wallet(update, context)
            return
        action = context.user_data.get("wallet_pending")
        if not isinstance(action, dict) or action.get("kind") != "topup_provider":
            await show_user_wallet(update, context)
            return
        action.update({"kind": "topup_receipt", "provider": provider})
        context.user_data["wallet_pending"] = action
        config = _services(context)["config"]
        provider_name = "CBE" if provider == "cbe" else "Telebirr"
        rate = config.system_coin_topup_rate
        payment_amount = (Decimal(action["amount"]) * rate).quantize(Decimal("0.01")) if rate is not None else None
        lines = [f"<b>{provider_name} payment receipt</b>"]
        if payment_amount is not None:
            lines.append(f"Pay <b>{payment_amount:.2f} ETB</b> for {Decimal(action['amount']):.2f} coins.")
        else:
            lines.append(f"Request: {Decimal(action['amount']):.2f} coins. The coin price is not configured yet, so an administrator will review the amount.")
        if config.system_coin_topup_payment_instructions.strip():
            lines.append(escape(config.system_coin_topup_payment_instructions.strip()[:700]))
        if provider == "cbe":
            lines.append("For CBE Birr, send the original SMS or receipt link too; its public receipt page may need the payer phone number.")
        lines.append("Now send the bank SMS, transaction/reference ID, or a clear screenshot with the transaction ID visible.")
        await _show(update, "\n\n".join(lines), _receipt_input_keyboard())
    elif data == "wallet:cancel":
        context.user_data.pop("wallet_pending", None)
        await show_user_wallet(update, context)


async def wallet_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    action = context.user_data.get("wallet_pending")
    message = update.effective_message
    user = update.effective_user
    if not isinstance(action, dict) or not message or not user:
        return False
    if _services(context)["config"].demo_mode:
        context.user_data.pop("wallet_pending", None)
        await reply_localized(message, "Coin top-ups are disabled in this free personal demo.", user.id)
        return True
    if not update.effective_chat or update.effective_chat.type != "private":
        return False
    value = (message.text or message.caption or "").strip()

    if action.get("kind") == "topup_amount":
        try:
            amount = Decimal(value)
        except InvalidOperation:
            await reply_localized(message, "Send a valid coin amount, such as 100 or 250.50.", user.id)
            return True
        if not amount.is_finite() or amount <= 0 or amount > Decimal("1000000000") or amount.as_tuple().exponent < -2:
            await reply_localized(message, "Amount must be greater than zero, at most 1,000,000,000 coins, and use no more than two decimal places.", user.id)
            return True
        context.user_data["wallet_pending"] = {
            "kind": "topup_provider", "amount": str(amount), "idempotency_key": str(uuid4()),
        }
        await reply_localized(message, "Choose where you paid:", user.id, reply_markup=_provider_keyboard())
        return True

    if action.get("kind") == "topup_receipt":
        if not value and not message.photo and not message.document:
            return False
        receipt_file_id = action.get("receipt_file_id")
        receipt_text = value
        if message.photo or message.document:
            file_id, file_size, _mime_type, attachment_kind = _receipt_attachment(message)
            if not file_id or not attachment_kind:
                await reply_localized(message, "Send a receipt screenshot, a plain .txt SMS file, or paste the SMS/transaction ID.", user.id)
                return True
            max_size = 10 * 1024 * 1024 if attachment_kind == "image" else 100 * 1024
            if file_size and file_size > max_size:
                limit = "10 MB" if attachment_kind == "image" else "100 KB"
                await reply_localized(message, f"The receipt file is over {limit}. Send a smaller file or paste the transaction ID.", user.id)
                return True
            action["receipt_fingerprint"] = None
            try:
                telegram_file = await context.bot.get_file(file_id)
                image_bytes = bytes(await telegram_file.download_as_bytearray())
                if len(image_bytes) > max_size:
                    limit = "10 MB" if attachment_kind == "image" else "100 KB"
                    await reply_localized(message, f"The receipt file is over {limit}. Send a smaller file or paste the transaction ID.", user.id)
                    return True
                action["receipt_fingerprint"] = hashlib.sha256(image_bytes).hexdigest()
                if attachment_kind == "image":
                    receipt_file_id = file_id
                    receipt_text = await asyncio.to_thread(_receipt_ocr, image_bytes)
                else:
                    receipt_file_id = None
                    receipt_text = image_bytes.decode("utf-8-sig", errors="replace")[:4000]
            except Exception as exc:
                logger.info("Receipt screenshot OCR is unavailable", extra={"error_type": type(exc).__name__})
                receipt_text = ""
            if value:
                receipt_text = f"{value}\n{receipt_text}"[:4000]
            action["receipt_file_id"] = receipt_file_id
            action["receipt_ocr_text"] = receipt_text
        else:
            receipt_text = f"{action.get('receipt_ocr_text') or ''}\n{value}"[:4000]

        provider = str(action.get("provider") or "")
        transaction_id = _extract_transaction_id(provider, receipt_text)
        if not transaction_id:
            action["receipt_ocr_text"] = receipt_text[-3500:]
            context.user_data["wallet_pending"] = action
            await reply_localized(message,
                "I couldn't read a transaction ID from that message or screenshot. Send the SMS text or type the transaction/reference ID shown on the receipt.",
                user.id,
                reply_markup=_receipt_input_keyboard(),
            )
            return True
        if len(receipt_text) < 2:
            receipt_text = f"Transaction ID: {transaction_id}"
        payment_details = " ".join(receipt_text.split())[:500]
        amount = Decimal(action["amount"])
        wallet = _services(context)["wallet"]
        try:
            request = await wallet.create_topup_request(
                user.id, amount, provider, transaction_id, payment_details,
                receipt_file_id, action.get("receipt_fingerprint"), UUID(action["idempotency_key"]),
            )
        except Exception as exc:
            logger.warning("System coin top-up request failed", extra={"error_type": type(exc).__name__})
            await reply_localized(message, "I couldn't save this receipt. Please try again from Wallet; your receipt has not been credited.", user.id)
            return True
        if request.get("duplicate"):
            context.user_data.pop("wallet_pending", None)
            await reply_localized(message,
                "This transaction reference or exact receipt image has already been submitted. Each CBE or Telebirr receipt can be used only once.",
                user.id,
                reply_markup=_wallet_keyboard(),
            )
            return True
        context.user_data.pop("wallet_pending", None)
        request_id = str(request["id"])
        try:
            result, verification = await wallet.verify_topup(request, provider, transaction_id, receipt_text)
        except Exception as exc:
            logger.warning("System coin top-up verification failed", extra={"error_type": type(exc).__name__})
            result = {"status": "PENDING"}
            verification = None

        status = str(result.get("status") or "PENDING")
        bank_summary = ""
        if verification:
            facts = []
            if verification.amount_etb is not None:
                facts.append(f"Bank amount: {verification.amount_etb:.2f} {verification.currency or 'ETB'}")
            if verification.transaction_at:
                facts.append(f"Bank time: {verification.transaction_at.isoformat()}")
            if verification.payer_name:
                facts.append(f"Payer: {verification.payer_name}")
            if verification.receiver_name:
                facts.append(f"Receiver: {verification.receiver_name}")
            if verification.receiver_account:
                facts.append(f"Receiver account: {verification.receiver_account}")
            bank_summary = "\n".join(facts)

        if status == "APPROVED":
            user_message = (
                f"Payment verified. {amount:.2f} system coins have been added. "
                f"New balance: {Decimal(str(result.get('balance') or 0)):.2f} coins."
            )
            if verification and verification.payer_name:
                user_message += f"\nBank payer: {verification.payer_name}."
            if verification and verification.transaction_at:
                user_message += f"\nBank transaction time: {verification.transaction_at.isoformat()}."
            if verification and verification.receiver_name:
                user_message += f"\nPaid to: {verification.receiver_name}."
        elif status == "EXPIRED":
            user_message = "This payment receipt has expired. Only payments made within the last 72 hours qualify; no coins were added."
        else:
            reason = verification.message if verification else "The provider check is temporarily unavailable."
            user_message = f"Receipt saved for admin review. No coins were added yet.\nReason: {reason}"
            if verification and verification.payer_name:
                user_message += f"\nBank payer found: {verification.payer_name}."
            if verification and verification.transaction_at:
                user_message += f"\nBank transaction time: {verification.transaction_at.isoformat()}."
            if verification and verification.receiver_name:
                user_message += f"\nReceipt receiver: {verification.receiver_name}."
        await reply_localized(message, user_message, user.id, reply_markup=_wallet_keyboard())

        config = _services(context)["config"]
        username = f"@{user.username}" if user.username else "not set"
        provider_name = "CBE" if provider == "cbe" else "Telebirr"
        result_label = {"APPROVED": "AUTO-CREDITED", "EXPIRED": "EXPIRED · NOT CREDITED"}.get(status, "ADMIN REVIEW NEEDED")
        notice = (
            f"System coin top-up · {result_label}\nRequest: {request_id}\nCustomer: {user.full_name} ({username})\n"
            f"Telegram user ID: {user.id}\nRequested: {amount:.2f} coins\nProvider: {provider_name}\n"
            f"Transaction ID: {transaction_id}\nVerification: {verification.status if verification else 'MANUAL_REVIEW'}\n"
            f"Details: {verification.message if verification else 'Verification could not finish.'}"
        )
        if bank_summary:
            notice += "\n" + bank_summary
        keyboard = InlineKeyboardMarkup([[_button("Review Top-Up", f"walletadmin:review:{request_id}")]]) if status == "PENDING" else None
        for admin_id in config.admin_ids:
            try:
                if receipt_file_id:
                    await context.bot.send_photo(
                        chat_id=admin_id, photo=receipt_file_id,
                        caption=notice[:1000], reply_markup=keyboard,
                    )
                else:
                    await context.bot.send_message(chat_id=admin_id, text=notice, reply_markup=keyboard, disable_web_page_preview=True)
            except TelegramError as exc:
                logger.info("Top-up request notification could not be delivered", extra={"error_type": type(exc).__name__})
        return True
    return False


def _receipt_attachment(message: Any) -> tuple[str | None, int | None, str | None, str | None]:
    if getattr(message, "photo", None):
        photo = message.photo[-1]
        return photo.file_id, photo.file_size, "image/jpeg", "image"
    document = getattr(message, "document", None)
    if not document:
        return None, None, None, None
    mime_type = str(getattr(document, "mime_type", "") or "").lower()
    file_name = str(getattr(document, "file_name", "") or "").lower()
    if mime_type.startswith("image/"):
        return document.file_id, document.file_size, mime_type, "image"
    if mime_type == "text/plain" or file_name.endswith(".txt"):
        return document.file_id, document.file_size, mime_type or "text/plain", "text"
    return None, document.file_size, mime_type, None


async def wallet_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update, _services(context)["config"].admin_ids):
        return
    query = update.callback_query
    if not query:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        await query.answer("Open the admin dashboard in a private chat.", show_alert=True)
        return
    if _services(context)["config"].demo_mode:
        await query.answer("Top-up approvals are disabled in this free personal demo.", show_alert=True)
        await _show(update, "System coin top-ups and approvals are disabled in this free personal demo.",
                    InlineKeyboardMarkup([[_button("Admin Dashboard", "mkt:main")]]))
        return
    await query.answer()
    data = query.data or ""
    service = _services(context)["wallet"]
    try:
        if data == "walletadmin:home":
            requests = await service.pending_requests()
            rows = [[_button(f"Review {Decimal(str(row['amount'])):.2f} · user {row['telegram_user_id']}", f"walletadmin:review:{row['id']}")] for row in requests]
            if not requests:
                rows.append([_button("Refresh", "walletadmin:home")])
                text = "<b>System Coin Top-Ups</b>\nNo pending top-up requests."
            else:
                text = f"<b>System Coin Top-Ups</b>\n{len(requests)} pending request(s). Review payment details before approval."
            rows.append([_button("Admin Dashboard", "mkt:main")])
            await _show(update, text, InlineKeyboardMarkup(rows))
        elif data.startswith("walletadmin:review:"):
            request_id = UUID(data.split(":", 2)[2])
            request = await service.topup_request(request_id)
            if not request:
                raise ValueError("Top-up request not found.")
            status = str(request.get("status") or "UNKNOWN")
            amount = Decimal(str(request.get("amount") or 0))
            provider = str(request.get("payment_provider") or "Not provided").upper()
            transaction_id = str(request.get("payment_transaction_id") or "Not provided")
            verification = str(request.get("payment_verification_status") or "NOT_CHECKED").replace("_", " ").title()
            etb_amount = request.get("payment_amount_etb")
            expected_etb_amount = request.get("payment_expected_amount_etb")
            payer_name = request.get("payment_payer_name")
            receiver_name = request.get("payment_receiver_name")
            receiver_account = request.get("payment_receiver_account")
            text = (
                "<b>Review System Coin Top-Up</b>\n"
                f"Request: <code>{request_id}</code>\nCustomer Telegram ID: <code>{request['telegram_user_id']}</code>\n"
                f"Amount: <b>{amount:.2f} coins</b>\nStatus: {escape(status)}\nProvider: {escape(provider)}\n"
                f"Transaction ID: <code>{escape(transaction_id)}</code>\nVerification: {escape(verification)}\n"
                f"Bank amount: {escape(str(etb_amount or 'Not verified'))} {escape(str(request.get('payment_currency') or ''))}\n"
                f"Package minimum: {escape(str(expected_etb_amount or 'Not recorded'))} ETB\n"
                f"Bank time: {_display_datetime(request.get('payment_transaction_at'))}\n"
                f"Payer: {escape(str(payer_name or 'Not returned by provider')[:150])}\n"
                f"Receiver: {escape(str(receiver_name or 'Not returned by provider')[:150])}\n"
                f"Receiver account: {escape(str(receiver_account or 'Not returned by provider')[:80])}\n"
                f"Check note: {escape(str(request.get('payment_verification_details') or ''))}\n"
                f"Submitted text: {escape(str(request.get('payment_details') or '')[:500])}"
            )
            rows = []
            if status == "PENDING":
                rows.append([
                    _button("Approve & Credit", f"walletadmin:confirm:APPROVE:{request_id}"),
                    _button("Reject", f"walletadmin:confirm:REJECT:{request_id}"),
                ])
            rows.append([_button("Pending Top-Ups", "walletadmin:home")])
            await _show(update, text, InlineKeyboardMarkup(rows))
            if request.get("payment_receipt_file_id"):
                try:
                    await context.bot.send_photo(
                        chat_id=update.effective_chat.id,
                        photo=str(request["payment_receipt_file_id"]),
                        caption=f"Receipt for top-up {request_id}",
                    )
                except TelegramError as exc:
                    logger.info("Top-up receipt image could not be displayed", extra={"error_type": type(exc).__name__})
        elif data.startswith("walletadmin:confirm:"):
            _, _, decision, raw_id = data.split(":", 3)
            if decision not in {"APPROVE", "REJECT"}:
                raise ValueError("Invalid top-up decision.")
            request_id = UUID(raw_id)
            result = await service.decide_topup(request_id, update.effective_user.id, decision)
            status = result["status"]
            user_id = int(result["telegram_user_id"])
            amount = Decimal(str(result["amount"]))
            if status == "APPROVED":
                message = f"Your {amount:.2f} system coins were added. New balance: {Decimal(str(result['balance'])):.2f} coins."
                admin_message = f"Top-up approved. {amount:.2f} coins credited to user {user_id}."
            elif status == "EXPIRED":
                message = "This payment receipt is outside the 72-hour payment window. No coins were added."
                admin_message = f"Top-up expired for user {user_id}; no coins were added."
            else:
                message = f"Your {amount:.2f}-coin top-up request was rejected. Contact support if you need help."
                admin_message = f"Top-up rejected for user {user_id}."
            try:
                await context.bot.send_message(chat_id=user_id, text=message)
            except TelegramError as exc:
                logger.info("Customer could not be notified about top-up decision", extra={"error_type": type(exc).__name__})
            await _show(update, admin_message, InlineKeyboardMarkup([[_button("Pending Top-Ups", "walletadmin:home"), _button("Admin Dashboard", "mkt:main")]]))
    except (ValueError, InvalidOperation) as exc:
        await _show(update, escape(str(exc)), InlineKeyboardMarkup([[_button("Pending Top-Ups", "walletadmin:home")]]))
    except Exception as exc:
        logger.exception("Wallet administrator action failed", extra={"callback_prefix": data.split(":", 2)[:2]})
        await _show(update, "The wallet action could not be completed. Confirm migrations 005, 006, and 016 are applied, then try again.", InlineKeyboardMarkup([[_button("Pending Top-Ups", "walletadmin:home")]]))


def register_wallet_handlers(application: Application) -> None:
    application.add_handler(CallbackQueryHandler(wallet_callback, pattern=r"^wallet:"))
    application.add_handler(CallbackQueryHandler(wallet_admin_callback, pattern=r"^walletadmin:"))
    async def media_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        from app.academic_projects.telegram import project_file_input

        project_pending = context.user_data.get("academic_project_pending") or {}
        if isinstance(project_pending, dict) and project_pending.get("kind") == "file":
            await project_file_input(update, context)
        else:
            await wallet_text_input(update, context)

    from telegram.ext import MessageHandler, filters
    application.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, media_input))
