from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    RateLimitError,
)

from app.ai.base import AIProvider
from app.ai.schemas import ErrorClass, NormalizedAIResponse, ProviderFailure, RequestStatus


class OpenAIProvider(AIProvider):
    provider_key = "openai"

    def __init__(self, api_key: str, timeout_seconds: int = 60) -> None:
        self.client = AsyncOpenAI(api_key=api_key, timeout=timeout_seconds, max_retries=0)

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
            schema = response_schema.model_json_schema()
            schema["required"] = list(schema.get("properties", {}).keys())
            response = await self.client.chat.completions.create(
                model=model_id,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": "telegram_marketing_post",
                        "strict": True,
                        "schema": schema,
                    },
                },
                max_tokens=max_output_tokens,
                temperature=float(parameters.get("temperature", 0.7)),
            )
            text = response.choices[0].message.content or ""
            usage = response.usage
            return NormalizedAIResponse(
                provider=self.provider_key,
                model_id=response.model or model_id,
                text=text,
                input_tokens=usage.prompt_tokens if usage else None,
                output_tokens=usage.completion_tokens if usage else None,
                request_duration_ms=round((time.perf_counter() - started) * 1000),
                request_status=RequestStatus.SUCCEEDED,
            )
        except (APITimeoutError, APIConnectionError) as exc:
            raise ProviderFailure("The OpenAI request timed out or could not connect.", error_class=ErrorClass.TRANSIENT, error_code=type(exc).__name__, provider=self.provider_key, model_id=model_id, request_duration_ms=round((time.perf_counter() - started) * 1000)) from exc
        except RateLimitError as exc:
            raise ProviderFailure("OpenAI rate limit reached. Try again later.", error_class=ErrorClass.TRANSIENT, error_code="rate_limit", provider=self.provider_key, model_id=model_id, request_duration_ms=round((time.perf_counter() - started) * 1000)) from exc
        except (AuthenticationError, NotFoundError, BadRequestError) as exc:
            raise ProviderFailure("OpenAI rejected the credentials, model, or request. Check the provider configuration.", error_class=ErrorClass.PERMANENT, error_code=type(exc).__name__, provider=self.provider_key, model_id=model_id, request_duration_ms=round((time.perf_counter() - started) * 1000)) from exc
        except APIStatusError as exc:
            status = getattr(exc, "status_code", 500)
            error_class = ErrorClass.TRANSIENT if status >= 500 else ErrorClass.PERMANENT
            raise ProviderFailure("OpenAI returned an API error.", error_class=error_class, error_code=f"http_{status}", provider=self.provider_key, model_id=model_id, request_duration_ms=round((time.perf_counter() - started) * 1000)) from exc
        except Exception as exc:
            raise ProviderFailure("OpenAI request failed unexpectedly.", error_class=ErrorClass.UNKNOWN, error_code=type(exc).__name__, provider=self.provider_key, model_id=model_id, request_duration_ms=round((time.perf_counter() - started) * 1000)) from exc

