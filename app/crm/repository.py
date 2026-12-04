from __future__ import annotations

from datetime import datetime
from typing import Any

from app.database.client import SupabaseDatabase, result_one, result_rows


class CRMRepository:
    """Database boundary for private CRM data; callers enforce Telegram/admin identity."""

    def __init__(self, db: SupabaseDatabase) -> None:
        self.db = db

    async def capture_customer(self, user_id: int, username: str | None, display_name: str, start_parameter: str = "") -> dict[str, Any] | None:
        return result_one(await self.db.rpc("crm_capture_customer", {
            "p_telegram_user_id": user_id, "p_username": username, "p_display_name": display_name,
            "p_start_parameter": start_parameter[:128],
        }))

    async def language(self, user_id: int) -> str:
        result = await self.db.rpc("crm_get_language", {"p_telegram_user_id": user_id})
        value = getattr(result, "data", None)
        return "am" if value == "am" else "en"

    async def set_language(self, user_id: int, language_code: str) -> bool:
        if language_code not in {"en", "am"}:
            raise ValueError("Unsupported language.")
        result = await self.db.rpc("crm_set_language", {
            "p_telegram_user_id": user_id, "p_language_code": language_code,
        })
        return bool(getattr(result, "data", False))

    async def preferences(self, user_id: int) -> dict[str, Any]:
        result = await self.db.rpc("crm_get_preferences", {"p_telegram_user_id": user_id})
        value = getattr(result, "data", None)
        return value if isinstance(value, dict) else {
            "transactional_messages_enabled": True,
            "marketing_messages_enabled": False,
            "feedback_requests_enabled": True,
        }

    async def set_preference(self, user_id: int, preference: str, enabled: bool) -> bool:
        result = await self.db.rpc("crm_set_preference", {
            "p_telegram_user_id": user_id, "p_preference": preference, "p_enabled": enabled,
        })
        return bool(getattr(result, "data", False))

    async def set_customer_exclusion(self, customer_id: str, excluded: bool, admin_id: int) -> bool:
        result = await self.db.rpc("crm_admin_set_exclusion", {
            "p_customer": customer_id, "p_excluded": excluded, "p_admin": admin_id,
        })
        return bool(getattr(result, "data", False))

    async def search_customers(
        self, *, query: str | None = None, lifecycle: str | None = None,
        order_status: str | None = None, service: str | None = None,
        feedback: str | None = None, campaign_id: str | None = None,
        page: int = 0, page_size: int = 8,
    ) -> tuple[list[dict[str, Any]], int]:
        result = await self.db.rpc("crm_search_customers", {
            "p_query": query, "p_lifecycle": lifecycle, "p_order_status": order_status,
            "p_service": service, "p_feedback": feedback, "p_campaign": campaign_id,
            "p_page": max(0, page), "p_page_size": max(1, min(page_size, 50)),
        })
        rows = result_rows(result)
        customers = [row["customer"] for row in rows if isinstance(row.get("customer"), dict)]
        return customers, int(rows[0].get("total_count", 0)) if rows else 0

    async def customer_details(self, customer_id: str) -> dict[str, Any] | None:
        customer = result_one(await self.db.execute(
            self.db.client.table("crm_customers").select("*").eq("id", customer_id).limit(1)
        ))
        if not customer:
            return None
        customer["orders"] = result_rows(await self.db.execute(
            self.db.client.table("crm_orders").select("*").eq("customer_id", customer_id)
            .order("submitted_at", desc=True).limit(20)
        ))
        customer["feedback"] = result_rows(await self.db.execute(
            self.db.client.table("crm_customer_feedback").select("feedback_type,rating,response_text,status,created_at")
            .eq("customer_id", customer_id).order("created_at", desc=True).limit(10)
        ))
        customer["outcomes"] = result_rows(await self.db.execute(
            self.db.client.table("crm_academic_outcomes").select("outcome_status,grade_value,grade_format,grade_scale,reported_instructor_feedback,created_at")
            .eq("customer_id", customer_id).order("created_at", desc=True).limit(10)
        ))
        customer["complaints"] = result_rows(await self.db.execute(
            self.db.client.table("crm_customer_complaints").select("id,description,status,resolution_notes,created_at")
            .eq("customer_id", customer_id).order("created_at", desc=True).limit(10)
        ))
        customer["followups"] = result_rows(await self.db.execute(
            self.db.client.table("crm_followup_jobs").select("id,follow_up_type,status,scheduled_at,sent_at,failure_reason")
            .eq("customer_id", customer_id).order("created_at", desc=True).limit(20)
        ))
        customer["preferences"] = result_one(await self.db.execute(
            self.db.client.table("crm_contact_preferences").select("*").eq("customer_id", customer_id).limit(1)
        )) or {}
        return customer

    async def create_order(self, user_id: int, service: str, description: str, admin_id: int) -> dict[str, Any] | None:
        return result_one(await self.db.rpc("crm_create_order", {
            "p_telegram_user_id": user_id, "p_service_category": service,
            "p_description": description, "p_admin": admin_id,
        }))

    async def update_order_status(self, order_id: str, status: str, admin_id: int) -> dict[str, Any] | None:
        return result_one(await self.db.rpc("crm_update_order_status", {
            "p_order_id": order_id, "p_new_status": status, "p_admin": admin_id,
        }))

    async def get_order(self, order_id: str) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("crm_orders").select("*").eq("id", order_id).limit(1)
        ))

    async def orders_for_telegram_user(self, telegram_user_id: int, *, limit: int = 10) -> list[dict[str, Any]]:
        customer = result_one(await self.db.execute(
            self.db.client.table("crm_customers").select("id")
            .eq("telegram_user_id", telegram_user_id).limit(1)
        ))
        if not customer:
            return []
        return result_rows(await self.db.execute(
            self.db.client.table("crm_orders")
            .select("id,service_category,status,submitted_at,delivered_at")
            .eq("customer_id", customer["id"])
            .order("submitted_at", desc=True)
            .limit(max(1, min(limit, 50)))
        ))

    async def orders(self, *, status: str | None = None, page: int = 0, page_size: int = 8) -> list[dict[str, Any]]:
        query = self.db.client.table("crm_orders").select("id,customer_id,service_category,status,submitted_at,delivered_at")
        if status:
            query = query.eq("status", status)
        return result_rows(await self.db.execute(query.order("submitted_at", desc=True)
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)))

    async def feedback_action(self, user_id: int, job_id: str, action: str, *, rating: int | None = None, text: str | None = None) -> dict[str, Any] | None:
        result = await self.db.rpc("crm_feedback_action", {
            "p_telegram_user_id": user_id, "p_job": job_id, "p_action": action,
            "p_rating": rating, "p_text": text,
        })
        value = getattr(result, "data", None)
        return value if isinstance(value, dict) else None

    async def validate_followup_action(self, user_id: int, job_id: str, followup_types: list[str]) -> bool:
        result = await self.db.rpc("crm_validate_followup_action", {
            "p_telegram_user_id": user_id, "p_job": job_id, "p_types": followup_types,
        })
        return bool(getattr(result, "data", False))

    async def set_academic_feedback(self, user_id: int, job_id: str, feedback: str) -> bool:
        result = await self.db.rpc("crm_set_academic_feedback", {
            "p_telegram_user_id": user_id, "p_job": job_id, "p_feedback": feedback,
        })
        return bool(getattr(result, "data", False))

    async def followup_settings(self) -> list[dict[str, Any]]:
        return result_rows(await self.db.execute(self.db.client.table("crm_followup_settings").select("*").order("follow_up_type")))

    async def update_followup_setting(self, follow_up_type: str, enabled: bool, delay_seconds: int, admin_id: int) -> dict[str, Any] | None:
        return result_one(await self.db.rpc("crm_update_followup_setting", {
            "p_type": follow_up_type, "p_enabled": enabled,
            "p_delay_seconds": delay_seconds, "p_admin": admin_id,
        }))

    async def pause_followups(self, paused: bool, admin_id: int) -> bool:
        result = await self.db.rpc("crm_pause_followups", {"p_paused": paused, "p_admin": admin_id})
        return bool(getattr(result, "data", False))

    async def followup_controls(self) -> dict[str, Any] | None:
        return result_one(await self.db.execute(self.db.client.table("crm_followup_controls").select("*").eq("singleton", True).limit(1)))

    async def followup_queue(self, status: str | None = None, page: int = 0, page_size: int = 8) -> list[dict[str, Any]]:
        query = self.db.client.table("crm_followup_jobs").select("id,customer_id,order_id,follow_up_type,status,scheduled_at,attempt_count,failure_reason")
        if status:
            query = query.eq("status", status)
        return result_rows(await self.db.execute(query.order("scheduled_at", desc=False)
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)))

    async def cancel_followup(self, job_id: str, admin_id: int) -> bool:
        result = await self.db.rpc("crm_cancel_followup", {"p_job": job_id, "p_admin": admin_id})
        return bool(getattr(result, "data", False))

    async def complaints(self, status: str | None = None, page: int = 0, page_size: int = 8) -> list[dict[str, Any]]:
        query = self.db.client.table("crm_customer_complaints").select("id,customer_id,order_id,description,status,created_at")
        if status:
            query = query.eq("status", status)
        return result_rows(await self.db.execute(query.order("created_at", desc=True)
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)))

    async def update_complaint(self, complaint_id: str, status: str, admin_id: int, notes: str | None = None) -> dict[str, Any] | None:
        return result_one(await self.db.rpc("crm_update_complaint", {
            "p_complaint": complaint_id, "p_status": status, "p_admin": admin_id, "p_notes": notes,
        }))

    async def analytics(self, from_at: datetime, to_at: datetime) -> dict[str, Any]:
        result = await self.db.rpc("crm_analytics", {"p_from": from_at.isoformat(), "p_to": to_at.isoformat()})
        value = getattr(result, "data", None)
        return value if isinstance(value, dict) else {}

    async def list_feedback(self, page: int = 0, page_size: int = 8) -> list[dict[str, Any]]:
        return result_rows(await self.db.execute(self.db.client.table("crm_customer_feedback").select("id,customer_id,order_id,feedback_type,rating,response_text,created_at")
            .order("created_at", desc=True).range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)))

    async def list_outcomes(self, page: int = 0, page_size: int = 8) -> list[dict[str, Any]]:
        return result_rows(await self.db.execute(self.db.client.table("crm_academic_outcomes").select("id,customer_id,order_id,outcome_status,grade_value,grade_format,reported_instructor_feedback,created_at")
            .order("created_at", desc=True).range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)))

    async def claim_due(self, worker: str, limit: int) -> list[dict[str, Any]]:
        return result_rows(await self.db.rpc("crm_claim_followups", {"p_worker": worker, "p_limit": limit}))

    async def refresh_inactive_customers(self) -> int:
        result = await self.db.rpc("crm_refresh_inactive_customers", {})
        value = getattr(result, "data", 0)
        return int(value or 0)

    async def finish(self, job_id: str, status: str, reason: str | None = None, message_id: int | None = None, retry_at: datetime | None = None) -> bool:
        result = await self.db.rpc("crm_finish_followup", {
            "p_job": job_id, "p_status": status, "p_reason": reason,
            "p_message_id": message_id, "p_retry_at": retry_at.isoformat() if retry_at else None,
        })
        return bool(getattr(result, "data", False))

    async def mark_blocked(self, user_id: int) -> None:
        await self.db.rpc("crm_set_bot_blocked", {"p_telegram_user_id": user_id})
