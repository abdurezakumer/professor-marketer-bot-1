from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel

from google import genai
from google.genai import types

from app.ai.base import AIProvider
from app.ai.schemas import ErrorClass, NormalizedAIResponse, ProviderFailure, RequestStatus


_GEMINI_SCHEMA_KEYWORDS_TO_OMIT = frozenset({
    "default",
    "format",
    "maxItems",
    "maxLength",
    "minLength",
})


def _gemini_json_schema(response_schema: type[BaseModel]) -> dict[str, Any]:
    """Build Gemini's JSON Schema subset and leave value checks to Pydantic.

    Gemini structured output has rejected otherwise valid Pydantic schemas that
    contain array ``maxItems`` bounds. String length bounds and defaults are not
    part of the documented response JSON Schema subset either. The application
    still validates these constraints after generation with ``model_validate``.
    """
    schema = response_schema.model_json_schema()

    def strip_unsupported(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: strip_unsupported(item)
                for key, item in value.items()
                if key not in _GEMINI_SCHEMA_KEYWORDS_TO_OMIT
            }
        if isinstance(value, list):
            return [strip_unsupported(item) for item in value]
        return value

    return strip_unsupported(schema)


class GeminiProvider(AIProvider):
    provider_key = "gemini"

    def __init__(self, api_key: str, timeout_seconds: int = 60) -> None:
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=timeout_seconds * 1000))

    async def generate_structured(
        self,
        *,
        model_id: str,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int,
        parameters: dict[str, Any],
        response_schema: type[BaseModel],
    ) -> NormalizedAIResponse:
        started = time.perf_counter()
        try:
            response = await self.client.aio.models.generate_content(
                model=model_id,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    response_mime_type="application/json",
                    response_json_schema=_gemini_json_schema(response_schema),
                    max_output_tokens=max_output_tokens,
                    temperature=float(parameters.get("temperature", 0.7)),
                ),
            )
            usage = getattr(response, "usage_metadata", None)
            return NormalizedAIResponse(
                provider=self.provider_key,
                model_id=model_id,
                text=response.text or "",
                input_tokens=getattr(usage, "prompt_token_count", None) if usage else None,
                output_tokens=getattr(usage, "candidates_token_count", None) if usage else None,
                request_duration_ms=round((time.perf_counter() - started) * 1000),
                request_status=RequestStatus.SUCCEEDED,
            )
        except Exception as exc:
            code = getattr(exc, "code", None) or type(exc).__name__
            status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
            try:
                status_code = int(status)
            except (TypeError, ValueError):
                status_code = None
            code_text = str(code).upper()
            transient = status_code in {408, 429, 500, 502, 503, 504} or any(
                x in code_text for x in ("TIMEOUT", "UNAVAILABLE", "RESOURCE_EXHAUSTED", "INTERNAL")
            )
            permanent = (status_code is not None and 400 <= status_code < 500) or any(
                x in code_text for x in ("INVALID_ARGUMENT", "UNAUTHENTICATED", "PERMISSION_DENIED", "NOT_FOUND")
            )
            error_class = ErrorClass.TRANSIENT if transient else ErrorClass.PERMANENT if permanent else ErrorClass.UNKNOWN
            raise ProviderFailure("Gemini request failed. Check the API key, model ID, and provider availability.", error_class=error_class, error_code=str(code)[:100], provider=self.provider_key, model_id=model_id, request_duration_ms=round((time.perf_counter() - started) * 1000)) from exc

