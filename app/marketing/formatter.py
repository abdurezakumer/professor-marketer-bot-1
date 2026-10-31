from __future__ import annotations

from html import escape

TELEGRAM_MESSAGE_LIMIT = 4096


def _utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _split_plain(text: str, max_units: int) -> list[str]:
    """Split plain text on words where possible, never splitting an escaped tag."""
    pieces: list[str] = []
    remaining = text.strip()
    while remaining:
        if _utf16_length(escape(remaining)) <= max_units:
            pieces.append(remaining)
            break
        low, high, best = 1, len(remaining), 1
        while low <= high:
            mid = (low + high) // 2
            if _utf16_length(escape(remaining[:mid])) <= max_units:
                best = mid
                low = mid + 1
            else:
                high = mid - 1
        cut = remaining.rfind(" ", 0, best + 1)
        if cut < max(1, best // 2):
            cut = best
        part = remaining[:cut].strip()
        if not part:
            part = remaining[:best]
            cut = best
        pieces.append(part)
        remaining = remaining[cut:].strip()
    return pieces


def format_content(content: dict, max_length: int = TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    """Render validated content as safe Telegram HTML and split at paragraph boundaries."""
    blocks: list[tuple[str, str | None]] = []
    title = str(content.get("title", "")).strip()
    hook = str(content.get("hook", "")).strip()
    if title:
        blocks.append((title, "b"))
    if hook and hook != title:
        blocks.append((hook, "b"))
    for paragraph in str(content.get("body", "")).splitlines():
        paragraph = paragraph.strip()
        if paragraph:
            blocks.append((paragraph, None))
    cta = str(content.get("call_to_action") or "").strip()
    if cta:
        blocks.append((cta, "i"))
    hashtags = content.get("hashtags") or []
    if hashtags:
        blocks.append((" ".join(str(tag) for tag in hashtags), None))

    parts: list[str] = []
    for raw, tag in blocks:
        overhead = (len(tag) * 2 + 5) if tag else 0
        for piece in _split_plain(raw, max_length - overhead):
            html_piece = escape(piece)
            if tag:
                html_piece = f"<{tag}>{html_piece}</{tag}>"
            parts.append(html_piece)

    messages: list[str] = []
    current = ""
    for part in parts:
        candidate = f"{current}\n\n{part}" if current else part
        if _utf16_length(candidate) <= max_length:
            current = candidate
        else:
            if current:
                messages.append(current)
            current = part
    if current:
        messages.append(current)
    if not messages:
        raise ValueError("The post has no renderable text.")
    if any(_utf16_length(message) > max_length for message in messages):
        raise ValueError("The post could not be split within Telegram's message limit.")
    return messages


def render_content(content: dict, max_length: int = TELEGRAM_MESSAGE_LIMIT) -> str:
    """Single-message convenience renderer; callers publishing should use format_content."""
    messages = format_content(content, max_length=max_length)
    return "\n\n────────\n\n".join(messages)

