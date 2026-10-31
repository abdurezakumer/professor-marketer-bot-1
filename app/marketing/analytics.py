from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any


def format_analytics_report(title: str, report: dict[str, Any]) -> str:
    content = report.get("content") or {}
    publishing = report.get("publishing") or {}
    usage = report.get("ai_usage") or {}
    categories = content.get("by_category") or {}
    provider_rows = usage.get("by_provider") or []

    lines = [
        f"<b>{title}</b>",
        f"Generated: {content.get('generated', 0)} · approved: {content.get('approved', 0)} · rejected: {content.get('rejected', 0)} · published: {content.get('published', 0)}",
        f"Awaiting approval: {content.get('pending_approval', 0)}",
        "",
        f"Publishing: {publishing.get('succeeded', 0)} successful · {publishing.get('failed', 0)} failed · {publishing.get('retry_wait', 0)} waiting to retry · {publishing.get('reconciliation', 0)} need reconciliation",
        f"Pending jobs: {publishing.get('pending_jobs', 0)}",
        "",
        f"AI requests: {usage.get('requests', 0)} ({usage.get('succeeded', 0)} successful, {usage.get('failed', 0)} failed)",
        f"Input tokens: {usage.get('input_tokens') if usage.get('input_tokens') is not None else 'not reported'} · output tokens: {usage.get('output_tokens') if usage.get('output_tokens') is not None else 'not reported'}",
    ]
    estimated_cost = usage.get("estimated_cost")
    lines.append(f"Estimated AI cost: {estimated_cost if estimated_cost is not None else 'not available (pricing or usage data is missing)'}")
    lines.extend(["", "<b>Content categories</b>"])
    if categories:
        lines.extend(f"• {name}: {count}" for name, count in sorted(categories.items(), key=lambda pair: (-pair[1], pair[0]))[:8])
    else:
        lines.append("No category data for this period.")
    if provider_rows:
        lines.extend(["", "<b>AI provider usage</b>"])
        for row in provider_rows[:8]:
            input_tokens = row.get("input_tokens") if row.get("input_tokens") is not None else "n/a"
            output_tokens = row.get("output_tokens") if row.get("output_tokens") is not None else "n/a"
            cost = row.get("estimated_cost") if row.get("estimated_cost") is not None else "n/a"
            lines.append(f"• {row.get('provider_key')} / {row.get('model_id')}: {row.get('requests')} requests, {input_tokens}/{output_tokens} tokens, cost {cost}")
    lines.extend(["", f"Tracked bot starts: {report.get('bot_starts', 0)}"])
    attributed_starts = report.get("bot_starts_by_post") or []
    if attributed_starts:
        lines.append("Bot starts attributed to posts: " + ", ".join(
            f"{row.get('content_post_id')}: {row.get('starts')}" for row in attributed_starts[:5]
        ))
    unknown = report.get("unknown_metrics") or []
    if unknown:
        lines.append("Unavailable: " + " ".join(unknown))
    return "\n".join(lines)


def period_range(period: str, now: datetime) -> tuple[datetime, datetime, str]:
    if period == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, now, "Today's summary"
    if period == "weekly":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        start = start.replace(day=start.day)  # retain the supplied timezone and offset
        from datetime import timedelta
        start -= timedelta(days=now.weekday())
        return start, now, "Weekly report"
    if period == "monthly":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return start, now, "Monthly report"
    raise ValueError("Unknown analytics period.")

