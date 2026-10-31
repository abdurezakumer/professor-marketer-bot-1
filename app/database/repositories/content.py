from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

from app.config import Settings
from app.database.client import SupabaseDatabase, result_one, result_rows


class ContentRepository:
    def __init__(self, db: SupabaseDatabase, config: Settings) -> None:
        self.db = db
        self.config = config

    async def recent_summaries(self, limit: int = 10) -> list[str]:
        result = await self.db.execute(
            self.db.client.table("content_posts").select("title,topic,category,status,structured_content,created_at")
            .order("created_at", desc=True).limit(max(1, min(limit, 20)))
        )
        return [
            f"{row.get('category')}: {row.get('topic')}. "
            f"{(row.get('structured_content') or {}).get('title', '')}. "
            f"{(row.get('structured_content') or {}).get('hook', '')}. "
            f"{(row.get('structured_content') or {}).get('body', '')[:700]}"
            for row in result_rows(result)
        ]

    async def create_draft(
        self, content: dict[str, Any], rendered: str, quality_review: dict[str, Any],
        provider: str, model_id: str, admin_id: int, calendar_id: str | None = None,
    ) -> dict[str, Any]:
        result = await self.db.rpc("create_content_draft", {
            "p_post": {
                "calendar_id": calendar_id or "",
                "structured_content": content,
                "rendered_content": rendered,
                "quality_review": quality_review,
                "normalized_text_hash": quality_review.get("normalized_text_hash"),
                "provider_key": provider,
                "model_id": model_id,
            },
            "p_revision_reason": "Initial generated draft",
            "p_admin": admin_id,
        })
        row = result_one(result)
        if not row:
            raise RuntimeError("Database did not return the saved content draft.")
        return row

    async def save_revision(
        self, post_id: UUID, content: dict[str, Any], rendered: str, reason: str,
        provider: str, model_id: str, admin_id: int, quality_review: dict[str, Any],
    ) -> dict[str, Any]:
        payload = dict(content)
        result = await self.db.rpc("save_content_revision", {
            "p_content_post_id": str(post_id),
            "p_structured_content": payload,
            "p_rendered_content": rendered,
            "p_revision_reason": reason[:2000],
            "p_provider_key": provider,
            "p_model_id": model_id,
            "p_admin": admin_id,
            "p_quality_review": quality_review,
            "p_normalized_text_hash": quality_review.get("normalized_text_hash"),
        })
        row = result_one(result)
        if not row:
            raise RuntimeError("Database did not return the saved revision.")
        return row

    async def get_post(self, post_id: UUID) -> dict[str, Any] | None:
        result = await self.db.execute(
            self.db.client.table("content_posts").select("*").eq("id", str(post_id)).limit(1)
        )
        return result_one(result)

    async def revisions(self, post_id: UUID) -> list[dict[str, Any]]:
        result = await self.db.execute(
            self.db.client.table("content_revisions").select("revision_number,revision_reason,provider_key,model_id,created_at")
            .eq("content_post_id", str(post_id)).order("revision_number")
        )
        return result_rows(result)

    async def list_posts(self, status: str | None = None, page: int = 0, page_size: int = 8) -> list[dict[str, Any]]:
        query = self.db.client.table("content_posts").select("id,title,topic,category,status,scheduled_at,created_at,current_revision")
        if status:
            query = query.eq("status", status)
        query = query.order("created_at", desc=True).range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)
        return result_rows(await self.db.execute(query))

    async def transition(self, post_id: UUID, expected: str, new: str, admin_id: int, note: str | None = None) -> dict[str, Any] | None:
        result = await self.db.rpc("transition_content_post", {
            "p_content_post_id": str(post_id),
            "p_expected_status": expected,
            "p_new_status": new,
            "p_admin": admin_id,
            "p_note": note,
        })
        return result_one(result)

    async def schedule(self, post_id: UUID, scheduled_at: datetime, admin_id: int) -> dict[str, Any] | None:
        if not self.config.telegram_channel_id.strip():
            raise ValueError("TELEGRAM_CHANNEL_ID is not configured in the bot environment.")
        result = await self.db.rpc("schedule_content_post", {
            "p_content_post_id": str(post_id),
            "p_scheduled_at": scheduled_at.isoformat(),
            "p_admin": admin_id,
            "p_destination_chat_id": self.config.telegram_channel_id,
            "p_max_attempts": self.config.max_publish_attempts,
        })
        return result_one(result)

    async def cancel_schedule(self, post_id: UUID, admin_id: int) -> dict[str, Any] | None:
        return result_one(await self.db.rpc("cancel_scheduled_content", {
            "p_content_post_id": str(post_id), "p_admin": admin_id,
        }))

    async def recover_failed_publication(self, post_id: UUID, admin_id: int) -> dict[str, Any] | None:
        return result_one(await self.db.rpc("recover_failed_publication", {
            "p_content_post_id": str(post_id), "p_admin": admin_id,
        }))

    async def failed_posts(self, page: int = 0, page_size: int = 8) -> list[dict[str, Any]]:
        result = await self.db.execute(
            self.db.client.table("content_posts").select("id,title,topic,category,status,updated_at")
            .eq("status", "FAILED").order("updated_at", desc=True)
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)
        )
        return result_rows(result)

    async def reconciliation_posts(self, page: int = 0, page_size: int = 8) -> list[dict[str, Any]]:
        result = await self.db.execute(
            self.db.client.table("content_posts").select("id,title,topic,category,status,updated_at")
            .eq("status", "RECONCILIATION_REQUIRED").order("updated_at", desc=True)
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)
        )
        return result_rows(result)

    async def resolve_reconciliation(self, post_id: UUID, resolution: str, admin_id: int) -> dict[str, Any] | None:
        return result_one(await self.db.rpc("resolve_publication_reconciliation", {
            "p_content_post_id": str(post_id), "p_resolution": resolution, "p_admin": admin_id,
        }))

    async def add_calendar_slot(
        self, planned_at: datetime, timezone_name: str, category: str, objective: str,
        topic: str, admin_id: int, strategy_id: str | None, status: str = "APPROVED",
    ) -> dict[str, Any] | None:
        payload = {
            "planned_date": planned_at.date().isoformat(),
            "planned_time": planned_at.time().replace(tzinfo=None).isoformat(),
            "timezone": timezone_name,
            "category": category,
            "objective": objective,
            "topic": topic,
            "status": status,
            "created_by": admin_id,
        }
        if strategy_id:
            payload["strategy_id"] = strategy_id
        result = await self.db.execute(self.db.client.table("content_calendar").insert(payload).select("*"))
        row = result_one(result)
        if row:
            await self.db.execute(self.db.client.table("admin_audit_logs").insert({
                "admin_telegram_id": admin_id, "action": "calendar_slot_added",
                "entity_type": "content_calendar", "entity_id": row["id"],
                "new_state": {"topic": topic, "planned_at": planned_at.isoformat()},
            }))
        return row

    async def create_calendar_proposals(
        self, slots: list[dict[str, Any]], timezone_name: str,
        strategy_id: str | None, admin_id: int,
    ) -> list[dict[str, Any]]:
        payload = [
            {
                "planned_date": slot["planned_date"],
                "planned_time": slot["planned_time"],
                "timezone": timezone_name,
                "category": slot["category"],
                "objective": slot["objective"],
                "topic": slot["topic"],
            }
            for slot in slots
        ]
        result = await self.db.rpc("create_calendar_proposals", {
            "p_slots": payload,
            "p_strategy_id": strategy_id,
            "p_admin": admin_id,
        })
        return result_rows(result)

    async def set_calendar_status(self, slot_id: UUID, expected: str, status: str, admin_id: int) -> bool:
        result = await self.db.execute(
            self.db.client.table("content_calendar").update({"status": status})
            .eq("id", str(slot_id)).eq("status", expected).select("id")
        )
        row = result_one(result)
        if row:
            await self.db.execute(self.db.client.table("admin_audit_logs").insert({
                "admin_telegram_id": admin_id, "action": f"calendar_slot_{status.lower()}",
                "entity_type": "content_calendar", "entity_id": str(slot_id),
                "previous_state": {"status": expected}, "new_state": {"status": status},
            }))
            return True
        return False

    async def update_calendar_slot(
        self, slot_id: UUID, planned_at: datetime, timezone_name: str,
        category: str, objective: str, topic: str, admin_id: int,
    ) -> bool:
        previous = await self.get_calendar_slot(slot_id)
        if not previous or previous.get("status") not in {"PROPOSED", "APPROVED"}:
            return False
        result = await self.db.execute(
            self.db.client.table("content_calendar").update({
                "planned_date": planned_at.date().isoformat(),
                "planned_time": planned_at.time().replace(tzinfo=None).isoformat(),
                "timezone": timezone_name,
                "category": category,
                "objective": objective,
                "topic": topic,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", str(slot_id)).in_("status", ["PROPOSED", "APPROVED"]).select("id")
        )
        row = result_one(result)
        if row:
            await self.db.execute(self.db.client.table("admin_audit_logs").insert({
                "admin_telegram_id": admin_id, "action": "calendar_slot_edited",
                "entity_type": "content_calendar", "entity_id": str(slot_id),
                "previous_state": {key: previous.get(key) for key in ("planned_date", "planned_time", "category", "objective", "topic", "status")},
                "new_state": {"planned_at": planned_at.isoformat(), "category": category, "objective": objective, "topic": topic},
            }))
            return True
        return False

    async def calendar_slots(self, page: int = 0, page_size: int = 8) -> list[dict[str, Any]]:
        result = await self.db.execute(
            self.db.client.table("content_calendar").select("*").in_("status", ["PROPOSED", "APPROVED"])
            .order("planned_date").order("planned_time")
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)
        )
        return result_rows(result)

    async def get_calendar_slot(self, slot_id: UUID) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("content_calendar").select("*").eq("id", str(slot_id)).limit(1)
        ))

    async def mark_calendar_generated(self, slot_id: UUID) -> None:
        await self.db.execute(
            self.db.client.table("content_calendar").update({"status": "GENERATED"})
            .eq("id", str(slot_id)).eq("status", "APPROVED")
        )

    async def due_jobs(self, worker_id: str, limit: int) -> list[dict[str, Any]]:
        result = await self.db.rpc("claim_due_jobs", {"p_worker": worker_id, "p_limit": limit})
        return result_rows(result)

    async def start_publication(self, job_id: UUID, worker_id: str, destination: str) -> dict[str, Any] | None:
        return result_one(await self.db.rpc("start_publication_attempt", {
            "p_job_id": str(job_id), "p_worker": worker_id, "p_destination_chat_id": destination,
        }))

    async def finish_publication(
        self, publication_id: UUID, status: str, message_ids: list[int],
        error_code: str | None, error_message: str | None, next_retry_at: datetime | None = None,
    ) -> None:
        await self.db.rpc("finish_publication_attempt", {
            "p_publication_id": str(publication_id),
            "p_status": status,
            "p_message_ids": message_ids,
            "p_error_code": error_code,
            "p_error_message": error_message or "",
            "p_next_retry_at": next_retry_at.isoformat() if next_retry_at else None,
        })

    async def reconcile_expired_jobs(self, lease_seconds: int) -> int:
        result = await self.db.rpc("reconcile_expired_publish_jobs", {"p_lease_seconds": lease_seconds})
        data = getattr(result, "data", 0)
        try:
            return int(data or 0)
        except (TypeError, ValueError):
            return 0

    async def publication_status_counts(self) -> dict[str, int]:
        result = await self.db.execute(
            self.db.client.table("scheduled_jobs").select("status")
            .in_("status", ["PENDING", "PROCESSING", "RETRY_WAIT", "FAILED", "RECONCILIATION"])
        )
        counts: dict[str, int] = {}
        for row in result_rows(result):
            key = row.get("status", "UNKNOWN")
            counts[key] = counts.get(key, 0) + 1
        return counts

    async def latest_published_at(self) -> str | None:
        result = await self.db.execute(
            self.db.client.table("content_posts").select("published_at").eq("status", "PUBLISHED")
            .order("published_at", desc=True).limit(1)
        )
        row = result_one(result)
        return row.get("published_at") if row else None

    async def referral_campaign(self, campaign_id: UUID) -> dict[str, Any] | None:
        result = await self.db.execute(
            self.db.client.table("referral_campaigns").select("*").eq("id", str(campaign_id)).limit(1)
        )
        return result_one(result)

    async def referral_promotion_allowed(self, campaign_id: UUID, post_id: UUID | None = None) -> bool:
        result = await self.db.rpc("check_referral_promotion", {
            "p_campaign_id": str(campaign_id), "p_post_id": str(post_id) if post_id else None,
        })
        return bool(getattr(result, "data", False))

    async def log_event(self, event_type: str, telegram_user_id: int | None = None, metadata: dict[str, Any] | None = None) -> None:
        values = {
            "event_type": event_type,
            "source": "telegram",
            "telegram_user_id": telegram_user_id,
            "metadata": metadata or {},
        }
        start_parameter = str((metadata or {}).get("start_parameter", ""))
        if event_type == "bot_start" and start_parameter.startswith("post_"):
            try:
                values["content_post_id"] = str(UUID(start_parameter.removeprefix("post_")))
            except ValueError:
                pass
        await self.db.execute(self.db.client.table("marketing_events").insert(values))

