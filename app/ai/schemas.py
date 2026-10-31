from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RequestStatus(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class ErrorClass(StrEnum):
    TRANSIENT = "TRANSIENT"
    PERMANENT = "PERMANENT"
    UNKNOWN = "UNKNOWN"


class StructuredContent(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=2, max_length=160)
    category: str = Field(min_length=2, max_length=80)
    objective: str = Field(min_length=2, max_length=80)
    target_audience: str = Field(min_length=2, max_length=300)
    topic: str = Field(min_length=2, max_length=300)
    hook: str = Field(min_length=2, max_length=400)
    body: str = Field(min_length=20, max_length=12000)
    call_to_action: str | None = Field(default=None, max_length=600)
    hashtags: list[str] = Field(default_factory=list, max_length=10)
    suggested_media: str | None = Field(default=None, max_length=300)
    suggested_publication_time: datetime | None = None
    campaign_id: UUID | None = None
    requires_fact_check: bool = False
    quality_notes: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("hashtags")
    @classmethod
    def normalize_hashtags(cls, values: list[str]) -> list[str]:
        return [("#" + value.lstrip("# "))[:80] for value in values if value.strip()]


class GenerationRequest(BaseModel):
    topic: str | None = Field(default=None, max_length=300)
    category: str = Field(default="educational_tips", min_length=2, max_length=80)
    objective: str = Field(default="educate", min_length=2, max_length=80)
    language: str | None = None
    alternatives: int = Field(default=1, ge=1, le=5)
    revision_feedback: str | None = Field(default=None, max_length=2000)
    original_content: StructuredContent | None = None
    calendar_slot_id: UUID | None = None
    campaign_id: UUID | None = None
    campaign_context: dict[str, Any] | None = None


class ModelSpec(BaseModel):
    provider_key: Literal["gemini", "openai", "deepseek"]
    model_id: str
    display_name: str
    enabled: bool = True
    supports_structured_output: bool = True
    supports_content_generation: bool = True
    max_output_tokens: int | None = None
    input_price_per_million_tokens: Decimal | None = None
    output_price_per_million_tokens: Decimal | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class NormalizedAIResponse(BaseModel):
    provider: str
    model_id: str
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_cost: Decimal | None = None
    request_duration_ms: int
    request_status: RequestStatus
    error_classification: ErrorClass | None = None
    error_code: str | None = None


class ProviderFailure(RuntimeError):
    def __init__(
        self, message: str, *, error_class: ErrorClass, error_code: str = "provider_error",
        provider: str = "unknown", model_id: str = "unknown", request_duration_ms: int = 0,
    ) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.error_code = error_code[:100]
        self.response = NormalizedAIResponse(
            provider=provider,
            model_id=model_id,
            text="",
            request_duration_ms=request_duration_ms,
            request_status=RequestStatus.FAILED,
            error_classification=error_class,
            error_code=self.error_code,
        )

