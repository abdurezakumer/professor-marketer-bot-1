from __future__ import annotations

from datetime import datetime
from typing import Any

from app.database.client import SupabaseDatabase


class AnalyticsRepository:
    def __init__(self, db: SupabaseDatabase) -> None:
        self.db = db

    async def report(self, start: datetime, end: datetime) -> dict[str, Any]:
        result = await self.db.rpc("marketing_analytics_report", {
            "p_from": start.isoformat(),
            "p_to": end.isoformat(),
        })
        data = getattr(result, "data", None)
        if isinstance(data, list) and data:
            data = data[0]
        if not isinstance(data, dict):
            raise RuntimeError("Analytics query returned no report data.")
        return data

