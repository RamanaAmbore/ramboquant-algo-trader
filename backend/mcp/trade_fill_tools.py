"""MCP tool `get_trade_fills` — per-fill log with origin attribution (read-only).

Registered from kite_server.py via `register(app, _get)` (kept out of that capped
file; `_get` is passed in to avoid a circular import). Thin wrapper over
`GET /api/admin/history/trade-fills`; distinct from `get_trade_history`, which is
the per-day per-symbol `daily_book` ledger, not individual fills.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

MAX_ROWS = 500
TOOL_NAMES = ("get_trade_fills",)   # read by lab_chat.allowed_mcp_tools (in-app research chat allow-list)


def register(app: Any, get: Callable[..., Awaitable[Any]]) -> None:
    @app.tool()
    async def get_trade_fills(
        from_date: str | None = None,
        to_date: str | None = None,
        symbol: str | None = None,
        account: str | None = None,
        origin: str | None = None,
        limit: int = 200,
        include_context: bool = False,
    ) -> dict:
        """Every real broker fill, one row per fill (trade), newest first — whether
        placed by a platform agent, manually in the platform, or directly in the
        broker app. Read-only. Use this for "what filled, when, and who placed it";
        use get_trade_history for the per-day per-symbol position ledger.

        Args:
            from_date: 'YYYY-MM-DD' trading-session date, inclusive. Default: 7 days before to_date.
            to_date:   'YYYY-MM-DD' trading-session date, inclusive. Default: today's session.
            symbol:    Exact tradingsymbol (case-insensitive).
            account:   Account code or masked key. Omit for all accounts.
            origin:    'agent' (any agent), 'agent:<name>', 'manual-platform',
                       'broker-direct' (placed in the broker app) or 'unknown'.
            limit:     Max rows (default 200, hard max 500).
            include_context: Add each row's cached-only market snapshot (index levels,
                       VIX, underlying, position before/after, ...). A context with
                       as_of='capture' was read AFTER the fill (delayed capture), so it is
                       not the fill-time quote. Null on reconcile rows.

        Returns:
            dict with `rows` (broker, masked account, trade_id, order_id, exchange,
            symbol, product, side, quantity, price, filled_at, session_date, origin,
            quality 'live'|'delayed'|'backfilled', source, `derived`), `count`, `limit`,
            `from_date`, `to_date`, and `reconcile` (counts of the last Console-tradebook
            reconcile; `inserted` > 0 means the live poll had a gap). A row with
            source='reconcile' (quality 'backfilled') was inserted by that daily
            reconcile, not captured live; its origin may be 'unknown'.
        """
        params: dict[str, Any] = {"limit": max(1, min(int(limit or 200), MAX_ROWS))}
        if include_context:
            params["include_context"] = "true"
        for k, v in (("from_date", from_date), ("to_date", to_date), ("symbol", symbol),
                     ("account", account), ("origin", origin)):
            if v:
                params[k] = v
        res = await get("/api/admin/history/trade-fills", params)
        return res or {"rows": [], "count": 0, "limit": params["limit"],
                       "from_date": from_date or "", "to_date": to_date or ""}
