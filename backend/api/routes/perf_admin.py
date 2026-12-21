"""Admin read-only latency diagnostics: GET /api/admin/perf/recent."""
from __future__ import annotations

from typing import Any

from litestar import Controller, get

from backend.api.auth_guard import admin_guard
from backend.api.helpers import latency_log


class PerfAdminController(Controller):
    path = "/api/admin/perf"
    guards = [admin_guard]

    @get("/recent")
    async def recent(self, limit: int = latency_log.RING_SIZE) -> dict[str, Any]:
        """Last <=500 PERF events + rolling per-route p50/p95/max."""
        limit = max(1, min(int(limit), latency_log.RING_SIZE))
        return latency_log.recent(limit)
