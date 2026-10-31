from __future__ import annotations

from telegram import Update


def is_admin_update(update: Update, admin_ids: frozenset[int]) -> bool:
    user = update.effective_user
    return user is not None and user.id in admin_ids


async def require_admin(update: Update, admin_ids: frozenset[int]) -> bool:
    if is_admin_update(update, admin_ids):
        chat = getattr(update, "effective_chat", None)
        if chat is None or getattr(chat, "type", "private") == "private":
            return True
        if update.callback_query:
            await update.callback_query.answer("Open the admin dashboard in a private chat.", show_alert=True)
        elif update.effective_message:
            await update.effective_message.reply_text("Open the admin dashboard in a private chat.")
        return False
    if update.callback_query:
        await update.callback_query.answer("You are not authorized to use this control.", show_alert=True)
    elif update.effective_message:
        await update.effective_message.reply_text("This command is available to administrators only.")
    return False

