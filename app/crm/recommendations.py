from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator
from pydantic import ValidationError

from app.ai.registry import ProviderRegistry
from app.config import Settings


class MarketingIdea(BaseModel):
    area: Literal["acquisition", "retention", "satisfaction", "service demand", "referrals", "education"]
    action: str = Field(min_length=8, max_length=180)
    measure: str = Field(min_length=3, max_length=90)

    @field_validator("action", "measure")
    @classmethod
    def no_unverified_numbers_or_promises(cls, value: str) -> str:
        if re.search(r"\d", value):
            raise ValueError("recommendation text must not introduce numeric claims")
        if re.search(r"\bguarantee(?:d|s)?\b", value, flags=re.IGNORECASE):
            raise ValueError("recommendations must not promise academic outcomes")
        return value.strip()


class CRMMarketingRecommendations(BaseModel):
    recommendations: list[MarketingIdea] = Field(min_length=3, max_length=5)
    content_topics: list[str] = Field(min_length=3, max_length=5)
    experiments: list[str] = Field(min_length=3, max_length=5)

    @field_validator("content_topics", "experiments")
    @classmethod
    def validate_ideas(cls, values: list[str]) -> list[str]:
        if any(len(value.strip()) < 5 or len(value) > 140 or re.search(r"\d", value) for value in values):
            raise ValueError("ideas must be concise and contain no numeric claims")
        if any(re.search(r"\bguarantee(?:d|s)?\b", value, flags=re.IGNORECASE) for value in values):
            raise ValueError("ideas must not promise academic outcomes")
        return [value.strip() for value in values]


async def generate_crm_recommendations(
    *, config: Settings, settings_repository, registry: ProviderRegistry, metrics: dict, usage_logger=None,
) -> CRMMarketingRecommendations:
    """Generate internal suggestions from aggregate counts only; never sends a message."""
    active = await settings_repository.active_provider()
    provider_key = active["active_provider"]
    model_id = active["active_model_id"]
    model = await settings_repository.model(provider_key, model_id)
    if not model or model.get("availability_status") != "AVAILABLE":
        raise ValueError("The selected AI model is unavailable. Choose an available model in AI Provider Settings.")
    registry.validate_model(provider_key, model)
    provider = registry.create(provider_key)
    prompt_metrics = {
        "customer acquisition": metrics.get("customers", {}),
        "order volume and service categories": metrics.get("orders", {}),
        "service satisfaction and complaint counts": metrics.get("satisfaction", {}),
        "voluntary outcomes by format": metrics.get("outcomes", {}),
        "follow-up counts": metrics.get("followups", {}),
        "verified referral counts": metrics.get("referrals", {}),
    }
    response = await provider.generate_structured(
        model_id=model_id,
        system_prompt=(
            "You are an internal marketing analyst. Return only the requested structured data. "
            "Use only the supplied aggregate metrics to choose relevant actions. Do not restate metric values, "
            "invent facts, customers, testimonials, grades, service demand, or referral performance. "
            "Write proposals as experiments, not factual claims. Do not write promotional copy or promise academic results."
        ),
        user_prompt=(
            "Prepare three to five internal marketing recommendations, content topics, and measurable experiments. "
            "For measure, name a tracked metric without inventing a target value. Data may be sparse; recommendations "
            "should be described as hypotheses. Use only these aggregate CRM metrics:\n" +
            json.dumps(prompt_metrics, ensure_ascii=False, sort_keys=True, default=str)
        ),
        max_output_tokens=min(config.ai_max_output_tokens, 1400),
        parameters=active.get("generation_parameters") or {},
        response_schema=CRMMarketingRecommendations,
    )
    text = response.text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].removesuffix("```").strip()
    try:
        report = CRMMarketingRecommendations.model_validate_json(text)
    except (ValueError, ValidationError):
        if usage_logger:
            await usage_logger(response, model, "crm_marketing_recommendations", "invalid_output")
        raise
    if usage_logger:
        await usage_logger(response, model, "crm_marketing_recommendations", None)
    return report
