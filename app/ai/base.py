from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Literal

from pydantic import BaseModel

from app.ai.schemas import NormalizedAIResponse


class ConnectionCheck(BaseModel):
    connection: Literal["ok"]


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
        return await self.generate_structured(
            model_id=model_id,
            system_prompt="Return the requested JSON and nothing else.",
            user_prompt='Return this JSON object: {"connection":"ok"}',
            max_output_tokens=32,
            parameters={},
            response_schema=ConnectionCheck,
        )

