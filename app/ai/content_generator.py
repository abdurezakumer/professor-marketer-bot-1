from __future__ import annotations

import json
import logging
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from app.ai.prompt_builder import build_generation_prompts, build_repair_prompt
from app.ai.registry import ProviderRegistry
from app.ai.schemas import (
    ErrorClass,
    GenerationRequest,
    NormalizedAIResponse,
    ProviderFailure,
    RequestStatus,
    StructuredContent,
)
from app.config import Settings
from app.database.repositories import ContentRepository, SettingsRepository
from app.database.client import SupabaseDatabase
from app.marketing.formatter import format_content
from app.marketing.reviewer import ContentReviewer
from app.referrals.content import validate_campaign_copy

logger = logging.getLogger(__name__)


def _parse_json(text: str) -> dict[str, Any]:
    candidate = text.strip()
    if candidate.startswith("```"):
        candidate = candidate.split("\n", 1)[-1]
        if candidate.endswith("```"):
            candidate = candidate[:-3]
    value = json.loads(candidate)
    if not isinstance(value, dict):
        raise ValueError("AI output must be a JSON object.")
    return value


class ContentGenerator:
    def __init__(
        self,
        config: Settings,
        db: SupabaseDatabase,
        content: ContentRepository,
        settings_repo: SettingsRepository,
        registry: ProviderRegistry,
        reviewer: ContentReviewer | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.content = content
        self.settings_repo = settings_repo
        self.registry = registry
        self.reviewer = reviewer or ContentReviewer()

    async def generate(self, request: GenerationRequest, admin_id: int) -> list[dict[str, Any]]:
        if request.alternatives > min(self.config.max_alternatives_per_request, 5):
            raise ValueError(f"At most {self.config.max_alternatives_per_request} alternatives are allowed per request.")
        active = await self.settings_repo.active_provider()
        provider_key = active["active_provider"]
        model_id = active["active_model_id"]
        spec = await self.settings_repo.model(provider_key, model_id)
        if not spec or not spec.get("enabled") or spec.get("availability_status") != "AVAILABLE":
            raise ValueError("The selected model is unavailable in the catalog. Select another model; no model was substituted.")
        self.registry.validate_model(provider_key, spec)
        if not self.registry.is_configured(provider_key):
            raise ValueError(f"{provider_key.title()} is selected, but its API key is missing. Configure {provider_key.upper()}_API_KEY and retry.")
        strategy = await self.settings_repo.active_strategy()
        if not strategy:
            raise RuntimeError("No active marketing strategy exists. Apply the database migration first.")
        provider = self.registry.create(provider_key)
        recent = await self.content.recent_summaries()
        created: list[dict[str, Any]] = []

        for index in range(1, request.alternatives + 1):
            system_prompt, user_prompt = build_generation_prompts(request, strategy, recent, index)
            response = await self._generate_with_repair(
                provider, provider_key, model_id, system_prompt, user_prompt, spec,
                active.get("generation_parameters") or {}, "content_generation",
            )
            try:
                structured = StructuredContent.model_validate(_parse_json(response.text))
            except (ValueError, ValidationError) as exc:
                await self._log_usage(response, spec, "content_generation", "malformed_output")
                raise ValueError("The selected model returned content that did not match the required schema. Try again or select another model.") from exc

            if request.campaign_id:
                if not request.campaign_context:
                    raise ValueError("Campaign content needs authoritative terms loaded from the database.")
                errors = validate_campaign_copy(structured.model_dump(mode="json"), request.campaign_context)
                if errors:
                    await self._log_usage(response, spec, "content_generation", "campaign_claim_mismatch")
                    raise ValueError("The campaign draft did not match the saved reward terms. Generate it again or edit it manually.")

            structured = structured.model_copy(update={
                "category": request.category,
                "objective": request.objective,
                "topic": request.topic or structured.topic,
                "target_audience": str(strategy.get("target_audience") or structured.target_audience),
                "campaign_id": request.campaign_id,
            })
            review = self.reviewer.review(structured, strategy, recent)
            structured = structured.model_copy(update={
                "quality_notes": list(dict.fromkeys(structured.quality_notes + review["quality_notes"]))[:10]
            })
            structured_dict = structured.model_dump(mode="json")
            rendered_messages = format_content(structured_dict)
            rendered = "\n\n---\n\n".join(rendered_messages)
            row = await self.content.create_draft(
                structured_dict, rendered, review, provider_key, model_id, admin_id,
                calendar_id=str(request.calendar_slot_id) if request.calendar_slot_id else None,
            )
            await self._log_usage(response, spec, "content_generation", None, content_post_id=row["id"])
            created.append(row)
            recent.append(f"{structured.category}: {structured.topic} ({structured.title})")
        return created

    async def revise(self, post: dict[str, Any], feedback: str, admin_id: int) -> dict[str, Any]:
        original = StructuredContent.model_validate(post["structured_content"])
        campaign_context = None
        if original.campaign_id:
            campaign = await self.content.referral_campaign(original.campaign_id)
            if not campaign or campaign.get("status") != "ACTIVE":
                raise ValueError("This referral campaign is no longer active. Its promotional post cannot be revised for publication.")
            if not await self.content.referral_promotion_allowed(original.campaign_id, UUID(post["id"])):
                raise ValueError("This campaign has reached its promotion limit or ended. Review the campaign before revising its post.")
            from app.referrals.service import ReferralService

            campaign_context = ReferralService.campaign_content_context(campaign)
        request = GenerationRequest(
            topic=original.topic,
            category=original.category,
            objective=original.objective,
            language=None,
            revision_feedback=feedback,
            original_content=original,
            campaign_id=original.campaign_id,
            campaign_context=campaign_context,
        )
        active = await self.settings_repo.active_provider()
        spec = await self.settings_repo.model(active["active_provider"], active["active_model_id"])
        if not spec or not spec.get("enabled") or spec.get("availability_status") != "AVAILABLE":
            raise ValueError("The selected model is unavailable in the catalog. Select another model; no model was substituted.")
        self.registry.validate_model(active["active_provider"], spec)
        if not self.registry.is_configured(active["active_provider"]):
            raise ValueError(f"{active['active_provider'].title()} API key is not configured.")
        strategy = await self.settings_repo.active_strategy()
        if not strategy:
            raise RuntimeError("No active marketing strategy exists.")
        provider = self.registry.create(active["active_provider"])
        system_prompt, user_prompt = build_generation_prompts(request, strategy, await self.content.recent_summaries())
        response = await self._generate_with_repair(
            provider, active["active_provider"], active["active_model_id"], system_prompt,
            user_prompt, spec, active.get("generation_parameters") or {}, "content_revision",
        )
        try:
            structured = StructuredContent.model_validate(_parse_json(response.text))
        except (ValueError, ValidationError) as exc:
            raise ValueError("The selected model returned a malformed revision. Try again.") from exc
        if original.campaign_id:
            errors = validate_campaign_copy(structured.model_dump(mode="json"), campaign_context or {})
            if errors:
                await self._log_usage(response, spec, "content_revision", "campaign_claim_mismatch")
                raise ValueError("The revised campaign post did not match the saved reward terms. Revise it again or edit it manually.")
        structured = structured.model_copy(update={
            "category": original.category, "objective": original.objective,
            "target_audience": original.target_audience, "campaign_id": original.campaign_id,
        })
        review = self.reviewer.review(structured, strategy, await self.content.recent_summaries())
        structured = structured.model_copy(update={
            "quality_notes": list(dict.fromkeys(structured.quality_notes + review["quality_notes"]))[:10]
        })
        row = await self.content.save_revision(
            UUID(post["id"]), structured.model_dump(mode="json"),
            "\n\n---\n\n".join(format_content(structured.model_dump(mode="json"))),
            feedback, active["active_provider"], active["active_model_id"], admin_id, review,
        )
        await self._log_usage(response, spec, "content_revision", None, content_post_id=post["id"])
        return row

    async def _generate_with_repair(self, provider, provider_key, model_id, system_prompt, user_prompt, spec, parameters, operation):
        token_limit = min(self.config.ai_max_output_tokens, int(spec.get("max_output_tokens") or self.config.ai_max_output_tokens))
        try:
            response = await provider.generate_structured(
                model_id=model_id, system_prompt=system_prompt, user_prompt=user_prompt,
                max_output_tokens=token_limit, parameters=parameters, response_schema=StructuredContent,
            )
            try:
                StructuredContent.model_validate(_parse_json(response.text))
            except (ValueError, ValidationError):
                await self._log_usage(response, spec, operation, "malformed_output")
                repair = await provider.generate_structured(
                    model_id=model_id, system_prompt=system_prompt,
                    user_prompt=build_repair_prompt(response.text),
                    max_output_tokens=token_limit, parameters=parameters, response_schema=StructuredContent,
                )
                try:
                    StructuredContent.model_validate(_parse_json(repair.text))
                except (ValueError, ValidationError) as exc:
                    await self._log_usage(repair, spec, operation, "malformed_output")
                    raise ValueError("The selected model returned malformed structured content after one repair attempt.") from exc
                response = repair
            await self._log_usage(response, spec, operation, None)
            return response
        except ProviderFailure as exc:
            logger.warning("AI provider request failed", extra={"provider": provider_key, "model_id": model_id, "error_code": exc.error_code})
            await self._log_usage(exc.response, spec, operation, exc.error_code)
            raise

    async def _log_usage(
        self, response: NormalizedAIResponse, spec: dict[str, Any], operation: str,
        error_code: str | None, content_post_id: str | None = None,
    ) -> None:
        input_price = spec.get("input_price_per_million_tokens")
        output_price = spec.get("output_price_per_million_tokens")
        cost = None
        if input_price is not None and output_price is not None and response.input_tokens is not None and response.output_tokens is not None:
            cost = (Decimal(str(input_price)) * response.input_tokens + Decimal(str(output_price)) * response.output_tokens) / Decimal(1_000_000)
        try:
            await self.db.execute(self.db.client.table("ai_usage_logs").insert({
                "provider_key": response.provider,
                "model_id": response.model_id,
                "operation_type": operation,
                "content_post_id": content_post_id,
                "input_tokens": response.input_tokens,
                "output_tokens": response.output_tokens,
                "estimated_cost": str(cost) if cost is not None else None,
                "request_duration_ms": response.request_duration_ms,
                "request_status": "FAILED" if error_code or response.request_status == RequestStatus.FAILED else "SUCCEEDED",
                "error_classification": response.error_classification.value if response.error_classification else None,
                "error_code": error_code,
            }))
        except Exception:
            logger.exception("Unable to save AI usage metadata")


