from __future__ import annotations

from datetime import datetime, timezone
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
            .eq("id", project_id).eq("telegram_user_id", telegram_user_id).limit(1)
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

    async def list_for_user(self, telegram_user_id: int, limit: int = 20) -> list[dict[str, Any]]:
        return result_rows(await self.db.execute(
            self.db.client.table("academic_projects").select("id,project_code,service_type,project_title,status,progress_percent,deadline,created_at")
            .eq("telegram_user_id", telegram_user_id).order("created_at", desc=True).limit(max(1, min(limit, 50)))
        ))

    async def list_for_staff(self, telegram_user_id: int, limit: int = 30) -> list[dict[str, Any]]:
        rows = result_rows(await self.db.execute(
            self.db.client.table("academic_projects").select("id,project_code,service_type,project_title,status,progress_percent,deadline,created_at")
            .eq("assigned_staff_telegram_user_id", telegram_user_id)
            .order("updated_at", desc=True).limit(max(1, min(limit, 50)))
        ))
        return [row for row in rows if row.get("status") not in {"COMPLETED", "CANCELLED"}][:max(1, min(limit, 50))]

    async def list_for_admin(self, status: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        query = self.db.client.table("academic_projects").select(
            "id,project_code,service_type,project_title,status,progress_percent,deadline,telegram_user_id,assigned_staff_telegram_user_id,created_at"
        )
        if status:
            query = query.eq("status", status)
        return result_rows(await self.db.execute(query.order("created_at", desc=True).limit(max(1, min(limit, 50)))))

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
