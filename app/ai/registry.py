from __future__ import annotations

from typing import Any

from app.ai.schemas import ModelSpec
from app.ai.base import AIProvider
from app.ai.providers import DeepSeekProvider, GeminiProvider, OpenAIProvider
from app.config import Settings


class ProviderRegistry:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._constructors = {
            "gemini": GeminiProvider,
            "openai": OpenAIProvider,
            "deepseek": DeepSeekProvider,
        }

    def providers(self) -> tuple[str, ...]:
        return tuple(self._constructors)

    def is_configured(self, provider: str) -> bool:
        return provider in self._constructors and self.settings.provider_configured(provider)

    def validate_model(self, provider: str, model: dict[str, Any]) -> ModelSpec:
        if provider not in self._constructors:
            raise ValueError("Unknown AI provider.")
        spec = ModelSpec.model_validate(model)
        if spec.provider_key != provider:
            raise ValueError("The selected model does not belong to this provider.")
        if not spec.enabled or not spec.supports_content_generation or not spec.supports_structured_output:
            raise ValueError("The selected model is not enabled for structured content generation.")
        return spec

    def create(self, provider: str) -> AIProvider:
        constructor = self._constructors.get(provider)
        if constructor is None:
            raise ValueError("Unknown AI provider.")
        key = self.settings.provider_key(provider)
        if not key:
            raise ValueError(f"{provider.title()} API key is not configured. Add {provider.upper()}_API_KEY to the runtime environment.")
        return constructor(key, timeout_seconds=self.settings.ai_request_timeout_seconds)

