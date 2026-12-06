from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.database.client import SupabaseDatabase, result_one, result_rows


class AcademicProjectRepository:
    """Database access for academic projects; Telegram handlers enforce user roles."""

    def __init__(self, db: SupabaseDatabase) -> None:
        self.db = db

    async def create(self, customer_id: str, telegram_user_id: int, service_type: str, project_code: str) -> dict[str, Any] | None:
        row = {
            "customer_id": customer_id,
            "telegram_user_id": telegram_user_id,
            "service_type": service_type,
            "project_code": project_code,
        }
        return result_one(await self.db.execute(
            self.db.client.table("academic_projects").insert(row).select("*")
        ))

    async def get_for_user(self, project_id: str, telegram_user_id: int) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("academic_projects").select("*")
            .eq("id", project_id).eq("telegram_user_id", telegram_user_id)
            .neq("status", "CANCELLED").limit(1)
        ))

    async def get_for_staff(self, project_id: str, telegram_user_id: int) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("academic_projects").select("*")
            .eq("id", project_id).eq("assigned_staff_telegram_user_id", telegram_user_id).limit(1)
        ))

    async def get_for_admin(self, project_id: str) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("academic_projects").select("*").eq("id", project_id).limit(1)
        ))

    async def list_for_user(
        self, telegram_user_id: int, page: int = 0, page_size: int = 8,
    ) -> tuple[list[dict[str, Any]], int]:
        result = await self.db.execute(
            self.db.client.table("academic_projects")
            .select("id,project_code,service_type,project_title,status,progress_percent,deadline,created_at", count="exact")
            .eq("telegram_user_id", telegram_user_id).neq("status", "CANCELLED")
            .order("created_at", desc=True)
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)
        )
        return result_rows(result), int(getattr(result, "count", 0) or 0)

    async def list_for_staff(
        self, telegram_user_id: int, page: int = 0, page_size: int = 8,
    ) -> tuple[list[dict[str, Any]], int]:
        result = await self.db.execute(
            self.db.client.table("academic_projects")
            .select("id,project_code,service_type,project_title,status,progress_percent,deadline,created_at", count="exact")
            .eq("assigned_staff_telegram_user_id", telegram_user_id)
            .neq("status", "COMPLETED").neq("status", "CANCELLED")
            .order("updated_at", desc=True)
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)
        )
        return result_rows(result), int(getattr(result, "count", 0) or 0)

    async def list_for_admin(
        self, status: str | None = None, page: int = 0, page_size: int = 8,
    ) -> tuple[list[dict[str, Any]], int]:
        query = self.db.client.table("academic_projects").select(
            "id,project_code,service_type,project_title,status,progress_percent,deadline,telegram_user_id,assigned_staff_telegram_user_id,created_at",
            count="exact",
        )
        if status:
            query = query.eq("status", status)
        result = await self.db.execute(query.order("created_at", desc=True)
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1))
        return result_rows(result), int(getattr(result, "count", 0) or 0)

    async def register_staff(self, telegram_user_id: int, display_name: str, registered_by: int) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("academic_project_staff").upsert({
                "telegram_user_id": telegram_user_id,
                "display_name": display_name[:120],
                "active": True,
                "registered_by": registered_by,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }, on_conflict="telegram_user_id").select("*")
        ))

    async def list_staff(
        self, active: bool | None = True, page: int = 0, page_size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        query = self.db.client.table("academic_project_staff").select(
            "telegram_user_id,display_name,active,created_at", count="exact"
        )
        if active is not None:
            query = query.eq("active", active)
        result = await self.db.execute(query.order("created_at", desc=False)
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1))
        return result_rows(result), int(getattr(result, "count", 0) or 0)

    async def active_staff_count(self) -> int:
        result = await self.db.execute(
            self.db.client.table("academic_project_staff").select("telegram_user_id", count="exact")
            .eq("active", True).limit(1)
        )
        return int(getattr(result, "count", 0) or 0)

    async def set_staff_active(self, telegram_user_id: int, active: bool) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("academic_project_staff").update({
                "active": active, "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("telegram_user_id", telegram_user_id).select("telegram_user_id,display_name,active")
        ))

    async def is_active_staff(self, telegram_user_id: int) -> bool:
        row = result_one(await self.db.execute(
            self.db.client.table("academic_project_staff").select("telegram_user_id")
            .eq("telegram_user_id", telegram_user_id).eq("active", True).limit(1)
        ))
        return bool(row)

    async def pending_offers_for_staff(
        self, telegram_user_id: int, page: int = 0, page_size: int = 10,
    ) -> tuple[list[dict[str, Any]], int]:
        result = await self.db.execute(
            self.db.client.table("academic_project_staff_offers")
            .select("project_id,offered_at", count="exact")
            .eq("staff_telegram_user_id", telegram_user_id).eq("status", "PENDING")
            .order("offered_at", desc=True)
            .range(max(0, page) * page_size, max(0, page) * page_size + page_size - 1)
        )
        return result_rows(result), int(getattr(result, "count", 0) or 0)

    async def offer_to_staff(self, project_id: str, admin_id: int, staff_ids: list[int]) -> dict[str, Any]:
        return result_one(await self.db.rpc("offer_academic_project_to_staff", {
            "p_project": project_id,
            "p_admin": admin_id,
            "p_staff_ids": staff_ids,
        })) or {"outcome": "NO_ACTIVE_STAFF", "staff_ids": []}

    async def respond_to_staff_offer(self, project_id: str, staff_id: int, accept: bool) -> dict[str, Any]:
        return result_one(await self.db.rpc("respond_academic_project_offer", {
            "p_project": project_id,
            "p_staff": staff_id,
            "p_accept": accept,
        })) or {"outcome": "OFFER_NOT_FOUND"}

    async def submit_fixed_price_with_coins(
        self,
        project_id: str,
        telegram_user_id: int,
        etb_per_coin: Decimal,
        max_reward_percentage: Decimal | float,
        risk_review_enabled: bool,
    ) -> dict[str, Any]:
        return result_one(await self.db.rpc("academic_project_submit_fixed_coin_payment", {
            "p_project": project_id,
            "p_telegram_user_id": telegram_user_id,
            "p_etb_per_coin": str(etb_per_coin),
            "p_max_reward_percentage": str(max_reward_percentage),
            "p_risk_review_enabled": risk_review_enabled,
        })) or {"outcome": "NOT_FOUND"}

    async def take_as_admin(self, project_id: str, admin_id: int) -> dict[str, Any]:
        return result_one(await self.db.rpc("admin_take_academic_project", {
            "p_project": project_id,
            "p_admin": admin_id,
        })) or {"outcome": "PROJECT_UNAVAILABLE"}

    async def update_user_fields(self, project_id: str, telegram_user_id: int, patch: dict[str, Any]) -> dict[str, Any] | None:
        patch = {**patch, "updated_at": datetime.now(timezone.utc).isoformat()}
        return result_one(await self.db.execute(
            self.db.client.table("academic_projects").update(patch)
            .eq("id", project_id).eq("telegram_user_id", telegram_user_id).eq("status", "DRAFT").select("*")
        ))

    async def submit(self, project_id: str, telegram_user_id: int) -> dict[str, Any] | None:
        result = await self.db.rpc("academic_project_submit", {
            "p_project": project_id,
            "p_telegram_user_id": telegram_user_id,
        })
        return result_one(result)

    async def update_admin(self, project_id: str, patch: dict[str, Any], actor: int, event: str, details: dict[str, Any] | None = None) -> dict[str, Any] | None:
        patch = {**patch, "updated_at": datetime.now(timezone.utc).isoformat()}
        row = result_one(await self.db.execute(
            self.db.client.table("academic_projects").update(patch).eq("id", project_id).select("*")
        ))
        if row:
            await self.record_event(project_id, actor, event, details or patch)
        return row

    async def update_staff(self, project_id: str, telegram_user_id: int, patch: dict[str, Any], event: str, details: dict[str, Any] | None = None) -> dict[str, Any] | None:
        patch = {**patch, "updated_at": datetime.now(timezone.utc).isoformat()}
        row = result_one(await self.db.execute(
            self.db.client.table("academic_projects").update(patch)
            .eq("id", project_id).eq("assigned_staff_telegram_user_id", telegram_user_id).select("*")
        ))
        if row:
            await self.record_event(project_id, telegram_user_id, event, details or patch)
        return row

    async def cancel_draft(self, project_id: str, telegram_user_id: int) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("academic_projects").update({
                "status": "CANCELLED", "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("id", project_id).eq("telegram_user_id", telegram_user_id).eq("status", "DRAFT").select("*")
        ))

    async def save_file(self, row: dict[str, Any]) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("academic_project_files").insert(row).select("*")
        ))

    async def get_file(self, file_id: str) -> dict[str, Any] | None:
        return result_one(await self.db.execute(
            self.db.client.table("academic_project_files").select("*").eq("id", file_id).limit(1)
        ))

    async def mark_file_delivered(self, file_id: str, delivered_at: datetime) -> bool:
        row = result_one(await self.db.execute(
            self.db.client.table("academic_project_files").update({
                "sent_to_customer_at": delivered_at.isoformat(),
            }).eq("id", file_id).select("id")
        ))
        return bool(row)

    async def files(self, project_id: str, category: str | None = None) -> list[dict[str, Any]]:
        query = self.db.client.table("academic_project_files").select("*").eq("project_id", project_id)
        if category:
            query = query.eq("category", category)
        return result_rows(await self.db.execute(query.order("created_at", desc=False).limit(100)))

    async def events(self, project_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return result_rows(await self.db.execute(
            self.db.client.table("academic_project_events").select("actor_telegram_user_id,event_type,details,created_at")
            .eq("project_id", project_id).order("created_at", desc=True).limit(max(1, min(limit, 50)))
        ))

    async def record_event(self, project_id: str | UUID, actor: int | None, event: str, details: dict[str, Any] | None = None) -> None:
        await self.db.execute(self.db.client.table("academic_project_events").insert({
            "project_id": str(project_id),
            "actor_telegram_user_id": actor,
            "event_type": event[:80],
            "details": details or {},
        }))
