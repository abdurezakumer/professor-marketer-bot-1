import os
from pathlib import Path

import pytest


def test_job_claim_is_atomic_and_ambiguous_sends_have_reconciliation_state() -> None:
    sql = (Path(__file__).parents[1] / "migrations" / "001_phase1_marketing.sql").read_text(encoding="utf-8").lower()
    assert "for update of j skip locked" in sql
    assert "status = 'reconciliation'" in sql
    assert "resolve_publication_reconciliation" in sql
    assert "error_classification" in sql
    assert "drop table" not in sql
    assert "truncate" not in sql


@pytest.mark.skipif(os.getenv("RUN_SUPABASE_INTEGRATION") != "1", reason="requires a dedicated test Supabase project")
@pytest.mark.asyncio
async def test_supabase_phase_one_model_catalog_is_available():
    from app.config import Settings
    from app.database.client import SupabaseDatabase
    from app.database.repositories import SettingsRepository

    config = Settings()
    db = SupabaseDatabase(config)
    rows = await SettingsRepository(db, config).models()
    assert any(row["provider_key"] == "deepseek" for row in rows)

