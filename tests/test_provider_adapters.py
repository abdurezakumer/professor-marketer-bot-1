from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel
import httpx
from openai import RateLimitError

from app.ai.providers import DeepSeekProvider, GeminiProvider, OpenAIProvider
from app.ai.registry import ProviderRegistry
from app.ai.schemas import RequestStatus
from app.config import Settings


class SimpleResult(BaseModel):
    result: str


@pytest.mark.asyncio
async def test_openai_adapter_normalizes_usage_and_uses_requested_model() -> None:
    provider = OpenAIProvider("unit-test-key")
    response = SimpleNamespace(
        model="gpt-4.1-mini",
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"result":"ok"}'))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=4),
    )
    provider.client.chat.completions.create = AsyncMock(return_value=response)
    normalized = await provider.generate_structured(
        model_id="gpt-4.1-mini", system_prompt="system", user_prompt="user",
        max_output_tokens=50, parameters={}, response_schema=SimpleResult,
    )
    assert normalized.provider == "openai"
    assert normalized.input_tokens == 10
    assert normalized.output_tokens == 4
    assert normalized.request_status == RequestStatus.SUCCEEDED
    args = provider.client.chat.completions.create.await_args.kwargs
    assert args["model"] == "gpt-4.1-mini"
    assert args["response_format"]["json_schema"]["schema"]["required"] == ["result"]


@pytest.mark.asyncio
async def test_deepseek_adapter_uses_openai_compatible_json_output() -> None:
    provider = DeepSeekProvider("unit-test-key")
    response = SimpleNamespace(
        model="deepseek-flash",
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"result":"ok"}'))],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=5),
    )
    provider.client.chat.completions.create = AsyncMock(return_value=response)
    normalized = await provider.generate_structured(
        model_id="deepseek-flash", system_prompt="system", user_prompt="user",
        max_output_tokens=50, parameters={}, response_schema=SimpleResult,
    )
    assert normalized.provider == "deepseek"
    assert normalized.input_tokens == 12
    assert normalized.output_tokens == 5
    assert str(provider.client.base_url).rstrip("/") == "https://api.deepseek.com"
    assert provider.client.chat.completions.create.await_args.kwargs["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
async def test_gemini_adapter_normalizes_usage(monkeypatch) -> None:
    provider = GeminiProvider("unit-test-key")
    response = SimpleNamespace(
        text='{"result":"ok"}',
        usage_metadata=SimpleNamespace(prompt_token_count=14, candidates_token_count=6),
    )
    generate = AsyncMock(return_value=response)
    monkeypatch.setattr(provider.client.aio.models, "generate_content", generate)
    normalized = await provider.generate_structured(
        model_id="gemini-3.8-flash", system_prompt="system", user_prompt="user",
        max_output_tokens=50, parameters={}, response_schema=SimpleResult,
    )
    assert normalized.provider == "gemini"
    assert normalized.input_tokens == 14
    assert normalized.output_tokens == 6
    generate.assert_awaited_once()
    assert generate.await_args.kwargs["model"] == "gemini-3.8-flash"


@pytest.mark.asyncio
async def test_openai_rate_limit_is_classified_as_transient() -> None:
    from app.ai.schemas import ErrorClass, ProviderFailure

    provider = OpenAIProvider("unit-test-key")
    response = httpx.Response(429, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
    provider.client.chat.completions.create = AsyncMock(side_effect=RateLimitError("rate limited", response=response, body={}))
    with pytest.raises(ProviderFailure) as error:
        await provider.generate_structured(
            model_id="gpt-4.1-mini", system_prompt="system", user_prompt="user",
            max_output_tokens=20, parameters={}, response_schema=SimpleResult,
        )
    assert error.value.error_class == ErrorClass.TRANSIENT
    assert error.value.error_code == "rate_limit"
    assert error.value.response.provider == "openai"
    assert error.value.response.model_id == "gpt-4.1-mini"
    assert error.value.response.request_status == RequestStatus.FAILED
    assert error.value.response.error_classification == ErrorClass.TRANSIENT


def test_registry_does_not_allow_missing_keys_or_unknown_providers() -> None:
    registry = ProviderRegistry(Settings(_env_file=None))
    assert set(registry.providers()) == {"gemini", "openai", "deepseek"}
    with pytest.raises(ValueError, match="API key is not configured"):
        registry.create("gemini")
    with pytest.raises(ValueError, match="Unknown AI provider"):
        registry.create("other")


def test_registry_rejects_a_model_from_a_different_provider() -> None:
    from app.ai.schemas import ModelSpec

    registry = ProviderRegistry(Settings(_env_file=None))
    model = ModelSpec(
        provider_key="openai", model_id="gpt-4.1-mini", display_name="GPT-4.1 mini",
        supports_structured_output=True, supports_content_generation=True,
    ).model_dump()
    with pytest.raises(ValueError, match="does not belong"):
        registry.validate_model("gemini", model)

