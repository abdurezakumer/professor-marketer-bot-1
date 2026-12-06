from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, field_validator

from app.ai.schemas import NormalizedAIResponse


class ConnectionCheck(BaseModel):
    connection: str

    @field_validator("connection")
    @classmethod
    def validate_connection(cls, value: str) -> str:
        if value != "ok":
            raise ValueError("Provider did not return the expected connection marker.")
        return value


class AIProvider(ABC):
    provider_key: str

    @abstractmethod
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
        """Generate JSON text and normalize provider usage metadata."""

    async def test_connection(self, model_id: str) -> NormalizedAIResponse:
        response = await self.generate_structured(
            model_id=model_id,
            system_prompt="Return the requested JSON and nothing else.",
            user_prompt='Return this JSON object: {"connection":"ok"}',
            max_output_tokens=32,
            parameters={},
            response_schema=ConnectionCheck,
        )
        ConnectionCheck.model_validate_json(response.text)
        return response


def provider_failure_hint(error: Exception) -> str:
    """Return a safe, actionable category without exposing provider request data."""
    code = str(getattr(error, "error_code", getattr(error, "code", "")) or "").upper()
    if any(value in code for value in ("401", "UNAUTHENTICATED", "INVALID_API_KEY")):
        return "Google rejected the API key. Check the deployed key and its API access."
    if any(value in code for value in ("403", "PERMISSION_DENIED", "FORBIDDEN")):
        return "Google denied API access for this key or project. Check the key restrictions and Gemini API access settings."
    if any(value in code for value in ("404", "NOT_FOUND")):
        return "Google could not find this model for the key. Check the active model ID and model access."
    if any(value in code for value in ("429", "RESOURCE_EXHAUSTED", "QUOTA")):
        return "Google rate or quota limits blocked the request. Check the API project's quota and retry later."
    if any(value in code for value in ("400", "INVALID_ARGUMENT", "INVALID_REQUEST")):
        return "Google rejected the test request or structured-output schema. Check model compatibility."
    if any(value in code for value in ("500", "502", "503", "504", "UNAVAILABLE", "INTERNAL", "TIMEOUT")):
        return "The provider is temporarily unavailable. Retry the test shortly."
    return "The provider returned an unexpected error. Check its API status and Vercel function logs."

