from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.ai.prompts_calendar import CALENDAR_SYSTEM_PROMPT
from app.ai.registry import ProviderRegistry
from app.ai.schemas import ProviderFailure
from app.config import Settings
from app.database.repositories import ContentRepository, SettingsRepository
from app.database.client import SupabaseDatabase

logger = logging.getLogger(__name__)


class CalendarSlotProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    planned_date: date
    planned_time: time
    category: str = Field(min_length=2, max_length=80)
    objective: str = Field(min_length=2, max_length=80)
    topic: str = Field(min_length=2, max_length=300)


class CalendarProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slots: list[CalendarSlotProposal] = Field(min_length=1, max_length=7)


class CalendarPlanner:
    def __init__(self, config: Settings, db: SupabaseDatabase, content: ContentRepository, settings_repo: SettingsRepository, registry: ProviderRegistry) -> None:
        self.config = config
        self.db = db
        self.content = content
        self.settings_repo = settings_repo
        self.registry = registry

    async def propose_next_week(self, admin_id: int) -> list[dict[str, Any]]:
        strategy = await self.settings_repo.active_strategy()
        active = await self.settings_repo.active_provider()
        if not strategy:
            raise RuntimeError("No active marketing strategy exists.")
        if not self.registry.is_configured(active["active_provider"]):
            raise ValueError(f"{active['active_provider'].title()} API key is not configured.")
        spec = await self.settings_repo.model(active["active_provider"], active["active_model_id"])
        if not spec or not spec.get("enabled") or spec.get("availability_status") != "AVAILABLE":
            raise ValueError("The selected model is unavailable in the catalog. Select another model; no model was substituted.")
        self.registry.validate_model(active["active_provider"], spec)

        timezone_name = strategy.get("default_timezone") or self.config.default_timezone
        zone = ZoneInfo(timezone_name)
        local_today = datetime.now(zone).date()
        next_monday = local_today + timedelta(days=(7 - local_today.weekday()))
        next_sunday = next_monday + timedelta(days=6)
        context = {
            "strategy": {key: strategy.get(key) for key in (
                "business_description", "target_audience", "geographic_market", "marketing_objectives",
                "available_services", "brand_voice", "language_preferences", "content_rules",
                "approved_ctas", "prohibited_claims", "posting_frequency", "preferred_posting_times",
                "promotional_content_limit", "content_categories",
            )},
            "week_start": next_monday.isoformat(),
            "week_end": next_sunday.isoformat(),
            "timezone": timezone_name,
            "recent_content_summaries": await self.content.recent_summaries(),
            "output_schema": CalendarProposal.model_json_schema(),
            "instruction": "Return JSON with a slots array. Propose topics only; do not write post bodies.",
        }
        provider = self.registry.create(active["active_provider"])
        try:
            response = await provider.generate_structured(
                model_id=active["active_model_id"], system_prompt=CALENDAR_SYSTEM_PROMPT,
                user_prompt=json.dumps(context, ensure_ascii=False, default=str),
                max_output_tokens=min(self.config.ai_max_output_tokens, 1800),
                parameters=active.get("generation_parameters") or {},
                response_schema=CalendarProposal,
            )
        except ProviderFailure as exc:
            await self._log_usage(active, spec, exc.response, exc.error_code)
            raise
        try:
            proposal = CalendarProposal.model_validate_json(response.text)
        except (ValueError, ValidationError) as exc:
            await self._log_usage(active, spec, response, "malformed_output")
            raise ValueError("The selected model returned an invalid content calendar. Try again.") from exc
        await self._log_usage(active, spec, response, None)
        allowed_categories = strategy.get("content_categories") or []
        for slot in proposal.slots:
            if not next_monday <= slot.planned_date <= next_sunday:
                raise ValueError("The proposed calendar contains a date outside next week. Please regenerate it.")
            if allowed_categories and slot.category not in allowed_categories:
                raise ValueError("The proposed calendar contains an unapproved content category. Please regenerate it.")
        slot_payloads: list[dict[str, str]] = []
        for slot in proposal.slots:
            slot_payloads.append({
                "planned_date": slot.planned_date.isoformat(),
                "planned_time": slot.planned_time.isoformat(),
                "category": slot.category,
                "objective": slot.objective,
                "topic": slot.topic,
            })
        return await self.content.create_calendar_proposals(slot_payloads, timezone_name, strategy.get("id"), admin_id)

    async def _log_usage(self, active: dict[str, Any], spec: dict[str, Any], response: Any, error_code: str | None) -> None:
        input_tokens = getattr(response, "input_tokens", None) if response else None
        output_tokens = getattr(response, "output_tokens", None) if response else None
        price_in = spec.get("input_price_per_million_tokens")
        price_out = spec.get("output_price_per_million_tokens")
        cost = None
        if price_in is not None and price_out is not None and input_tokens is not None and output_tokens is not None:
            cost = (Decimal(str(price_in)) * input_tokens + Decimal(str(price_out)) * output_tokens) / Decimal(1_000_000)
        try:
            await self.db.execute(self.db.client.table("ai_usage_logs").insert({
                "provider_key": active["active_provider"],
                "model_id": active["active_model_id"],
                "operation_type": "calendar_planning",
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "estimated_cost": str(cost) if cost is not None else None,
                "request_duration_ms": getattr(response, "request_duration_ms", None) if response else None,
                "request_status": "FAILED" if error_code or getattr(getattr(response, "request_status", None), "value", None) == "FAILED" else "SUCCEEDED",
                "error_classification": getattr(getattr(response, "error_classification", None), "value", None),
                "error_code": error_code,
            }))
        except Exception:
            logger.exception("Unable to save calendar planning usage metadata")

