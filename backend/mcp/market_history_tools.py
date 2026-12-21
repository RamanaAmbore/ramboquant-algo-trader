"""MCP tool `get_market_history` — dated Market summary / outlook history (read-only).

Registered from kite_server.py via `register(app, _get)`. Thin wrapper over
`GET /api/admin/history/market-history`.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

MAX_ROWS = 400
TOOL_NAMES = ("get_market_history",)   # read by lab_chat.allowed_mcp_tools


def register(app: Any, get: Callable[..., Awaitable[Any]]) -> None:
    @app.tool()
    async def get_market_history(kind: str = "report", limit: int = 30) -> dict:
        """One row per day of the AI Market summary ('report') or month-ahead
        Market outlook ('outlook'), newest first. Read-only; use for cross-day
        pattern analysis.

        Args:
            kind:  'report' or 'outlook'.
            limit: Max days (default 30, hard max 400).

        Returns:
            dict with `rows` (cycle_date, content, generated_by 'ai'|'claude'|'digest',
            model, status, input_hash, created_at), `count`, `limit`, `kind`.
        """
        params = {"kind": kind if kind in ("report", "outlook") else "report",
                  "limit": max(1, min(int(limit or 30), MAX_ROWS))}
        res = await get("/api/admin/history/market-history", params)
        return res or {"kind": params["kind"], "rows": [], "count": 0, "limit": params["limit"]}
