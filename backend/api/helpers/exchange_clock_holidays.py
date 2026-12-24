"""Feed-holiday overlay for exchange_clock (GAP-14, #25).

``exchange_schedule`` and ``market_holidays`` were two calendars that never
synced: a weekday NSE holiday with no operator date row left the NON-MCX gate
open. This module keeps the ``market_holidays`` dates in memory (reloaded with
the schedule cache) and synthesizes a holiday row (``open_time=None``) for the
gate on those dates. A real date-override row in ``exchange_schedule`` (for
example a Muhurat session on a listed holiday) still wins, because the overlay
is consulted only when no override exists.

MCX is deliberately excluded: it keeps an evening session on many NSE
holidays and its own closed days arrive as ``market_special_sessions`` rows.
"""
from __future__ import annotations

import types
from datetime import date

# gate -> holiday exchange whose market_holidays rows close the whole gate
GATE_HOLIDAY_EXCHANGE: dict[str, str] = {"NON-MCX": "NSE"}

_HOLIDAYS: dict[str, frozenset] = {}


def set_holidays(by_exchange: dict[str, set]) -> None:
    """Replace the in-memory holiday sets (whole-dict swap, atomic)."""
    global _HOLIDAYS
    _HOLIDAYS = {k.upper(): frozenset(v) for k, v in by_exchange.items()}


def is_feed_holiday(gate: str, d: date) -> bool:
    exch = GATE_HOLIDAY_EXCHANGE.get(gate.upper())
    return bool(exch) and d in _HOLIDAYS.get(exch, frozenset())


def holiday_row(gate: str, d: date, default_rows: list):
    """Synthetic closed row (open_time None) shaped like an ExchangeSchedule."""
    base = default_rows[0] if default_rows else None
    return types.SimpleNamespace(
        gate=gate, date=d, weekdays=None, open_time=None, close_time=None,
        snapshot_time=None,
        snapshot_reset_time=getattr(base, "snapshot_reset_time", None),
        exchanges=list(getattr(base, "exchanges", None) or []),
        is_open=False, session_name="feed_holiday", source="holiday_feed",
        reason="market_holidays",
    )


async def load_from_db(session) -> None:
    """Read every market_holidays row for the overlay exchanges."""
    from sqlalchemy import select
    from backend.api.models import MarketHoliday
    exchs = sorted(set(GATE_HOLIDAY_EXCHANGE.values()))
    res = await session.execute(
        select(MarketHoliday.exchange, MarketHoliday.date)
        .where(MarketHoliday.exchange.in_(exchs)))
    out: dict[str, set] = {e: set() for e in exchs}
    for ex, d in res.all():
        out.setdefault(str(ex).upper(), set()).add(d)
    set_holidays(out)
