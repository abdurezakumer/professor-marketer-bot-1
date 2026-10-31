from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.config import Settings
from app.database.client import SupabaseDatabase, result_one, result_rows


class SettingsRepository:
    def __init__(self, db: SupabaseDatabase, config: Settings) -> None:
        self.db = db
        self.config = config

    async def active_provider(self) -> dict[str, Any]:
        result = await self.db.execute(
            self.db.client.table("ai_provider_settings").select("*").eq("scope", "global").limit(1)
        )
        row = result_one(result)
        if row:
            return row
        return {
            "scope": "global",
            "active_provider": self.config.default_ai_provider,
            "active_model_id": self.config.default_ai_model_id,
            "active_model_display_name": self.config.default_ai_model_id,
            "generation_parameters": {},
            "updated_at": None,
        }

    async def models(self, provider: str | None = None) -> list[dict[str, Any]]:
        query = self.db.client.table("ai_model_catalog").select("*").eq("enabled", True).eq("availability_status", "AVAILABLE")
        if provider:
            query = query.eq("provider_key", provider)
        query = query.order("provider_key").order("display_name")
        return result_rows(await self.db.execute(query))

    async def model(self, provider: str, model_id: str) -> dict[str, Any] | None:
        result = await self.db.execute(
            self.db.client.table("ai_model_catalog").select("*")
            .eq("provider_key", provider).eq("model_id", model_id).limit(1)
        )
        return result_one(result)

    async def set_active_provider(
        self, provider: str, model_id: str, display_name: str, admin_id: int,
        parameters: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        result = await self.db.rpc("set_active_ai_provider", {
            "p_provider": provider,
            "p_model_id": model_id,
            "p_display_name": display_name,
            "p_parameters": parameters or {},
            "p_admin": admin_id,
        })
        return result_one(result)

    async def active_strategy(self) -> dict[str, Any] | None:
        result = await self.db.execute(
            self.db.client.table("marketing_strategies").select("*").eq("is_active", True).limit(1)
        )
        return result_one(result)

    async def update_strategy_field(self, field: str, value: Any, admin_id: int) -> dict[str, Any] | None:
        allowed = {
            "business_description", "target_audience", "geographic_market", "brand_voice",
            "channel_description", "default_timezone", "posting_frequency", "promotional_content_limit",
            "marketing_objectives", "available_services", "language_preferences", "content_rules",
            "approved_ctas", "approved_contact_details", "prohibited_claims", "preferred_posting_times",
            "content_categories",
        }
        if field not in allowed:
            raise ValueError("Unsupported strategy field.")
        previous = await self.active_strategy()
        if not previous:
            raise RuntimeError("No active marketing strategy exists. Apply the database migration first.")
        result = await self.db.execute(
            self.db.client.table("marketing_strategies").update({field: value, "updated_by": admin_id, "updated_at": datetime.now(timezone.utc).isoformat()})
            .eq("id", previous["id"]).select("*")
        )
        updated = result_one(result)
        await self.audit(admin_id, "strategy_updated", "marketing_strategy", previous["id"], previous, updated or {})
        return updated

    async def audit(
        self, admin_id: int, action: str, entity_type: str, entity_id: str | None,
        previous: dict[str, Any] | None = None, new: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        await self.db.execute(self.db.client.table("admin_audit_logs").insert({
            "admin_telegram_id": admin_id,
            "action": action,
            "entity_type": entity_type,
            "entity_id": str(entity_id) if entity_id is not None else None,
            "previous_state": previous,
            "new_state": new,
            "metadata": metadata or {},
        }))

