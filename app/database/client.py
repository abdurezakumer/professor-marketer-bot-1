from __future__ import annotations

import asyncio
from typing import Any

from supabase import Client, create_client

from app.config import Settings


class SupabaseDatabase:
    """Thin async bridge around the official synchronous Supabase client."""

    def __init__(self, settings: Settings, client: Client | None = None) -> None:
        if client is None:
            client = create_client(settings.supabase_url, settings.supabase_service_role_key.get_secret_value())
        self.client = client

    async def execute(self, query: Any) -> Any:
        return await asyncio.to_thread(query.execute)

    async def rpc(self, name: str, params: dict[str, Any]) -> Any:
        return await self.execute(self.client.rpc(name, params))


def result_rows(result: Any) -> list[dict[str, Any]]:
    data = getattr(result, "data", None)
    if data is None:
        return []
    if isinstance(data, dict):
        return [data]
    return [row for row in data if isinstance(row, dict)]


def result_one(result: Any) -> dict[str, Any] | None:
    rows = result_rows(result)
    return rows[0] if rows else None

