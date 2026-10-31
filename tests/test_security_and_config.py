from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import Settings
from app.security import is_admin_update, require_admin
from app.telegram.handlers import callback_handler


def test_admin_allowlist_parses_commas_and_semicolons() -> None:
    settings = Settings(telegram_admin_ids="123, 456;789")
    assert settings.admin_ids == frozenset({123, 456, 789})


def test_admin_check_uses_telegram_user_id() -> None:
    assert is_admin_update(SimpleNamespace(effective_user=SimpleNamespace(id=42)), frozenset({42}))
    assert not is_admin_update(SimpleNamespace(effective_user=SimpleNamespace(id=7)), frozenset({42}))
    assert not is_admin_update(SimpleNamespace(effective_user=None), frozenset({42}))


@pytest.mark.asyncio
async def test_unauthorized_callback_is_rejected_with_alert() -> None:
    query = SimpleNamespace(answer=AsyncMock())
    update = SimpleNamespace(effective_user=SimpleNamespace(id=17), callback_query=query, effective_message=None)
    assert not await require_admin(update, frozenset({42}))
    query.answer.assert_awaited_once()
    assert query.answer.await_args.kwargs["show_alert"] is True


@pytest.mark.asyncio
async def test_unauthorized_dashboard_callback_cannot_reach_privileged_services() -> None:
    settings = AsyncMock()
    services = {"config": Settings(telegram_admin_ids="42"), "settings": settings}
    query = SimpleNamespace(answer=AsyncMock(), data="mkt:provider")
    update = SimpleNamespace(effective_user=SimpleNamespace(id=17), callback_query=query, effective_message=None)
    context = SimpleNamespace(application=SimpleNamespace(bot_data={"services": services}))
    await callback_handler(update, context)
    query.answer.assert_awaited_once()
    settings.active_provider.assert_not_awaited()


def test_startup_requires_core_secrets_but_provider_keys_are_optional() -> None:
    settings = Settings(
        telegram_bot_token="token",
        telegram_admin_ids="42",
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="service-role",
        _env_file=None,
    )
    settings.validate_startup()
    assert not settings.provider_configured("gemini")


def test_invalid_admin_id_is_rejected() -> None:
    settings = Settings(telegram_admin_ids="abc")
    with pytest.raises(ValueError, match="TELEGRAM_ADMIN_IDS"):
        _ = settings.admin_ids

