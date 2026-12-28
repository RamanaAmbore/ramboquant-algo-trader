"""The ONE market-day function of the market cycle: tri-state per gate, from the
exchange-schedule SSOT (framework C.2 and section I). An unloaded schedule or holiday
set is UNKNOWN: never fail-open, never fail-closed."""
from __future__ import annotations

import asyncio
from datetime import date, time

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

OPEN, CLOSED, UNKNOWN = "open", "closed", "unknown"
SCHEDULE_TIMEOUT_S = 20
_GATE_OF = {"NSE": "NON-MCX", "BSE": "NON-MCX", "NFO": "NON-MCX", "CDS": "CURRENCY"}


async def refresh_schedule() -> None:
    """Awaited once per reconcile pass (the clock caches for 60 s)."""
    from backend.api.helpers import exchange_clock
    try:
        await asyncio.wait_for(exchange_clock.refresh(), SCHEDULE_TIMEOUT_S)
    except Exception as e:
        logger.warning("[MARKET-CYCLE] exchange schedule refresh failed: %s", e)


async def _special_session(exchange: str, day: date) -> "bool | None":
    """None = no row for the day; else whether any row has a real window."""
    from backend.brokers import broker_apis as ba
    rows = await asyncio.wait_for(ba._read_special_sessions_async(exchange, day), SCHEDULE_TIMEOUT_S)
    rows = [r for r in rows if r.get("date") == day]
    if not rows:
        return None
    return any(r.get("start") and r.get("end") and r["start"] < r["end"] for r in rows)


async def market_day(cycle_date: date, exchange: str) -> str:
    from backend.api.helpers import exchange_clock as ec
    from backend.api.helpers import exchange_clock_holidays as ech
    from backend.api.helpers import market_status_resolver as msr
    from backend.shared.helpers.date_time_utils import _parse_extra_trading_days
    gate = _GATE_OF.get(exchange.upper(), exchange.upper())
    holiday_exchange = ech.GATE_HOLIDAY_EXCHANGE.get(gate)
    if not ec._CACHE or (holiday_exchange and holiday_exchange not in ech._HOLIDAYS):
        return UNKNOWN
    try:
        hit = msr.override(cycle_date, exchange, time.min)
        if hit is not None:
            return OPEN if hit.windows else CLOSED
        special = await _special_session(exchange.upper(), cycle_date)
        if special is not None:
            return OPEN if special else CLOSED
        if cycle_date in _parse_extra_trading_days():
            return OPEN
        if ech.is_feed_holiday(gate, cycle_date):
            return CLOSED
        rows = ec._effective_gate_rows_for_date(gate, cycle_date)
        return OPEN if any(r.open_time is not None for r in rows) else CLOSED
    except Exception as e:
        logger.warning("[MARKET-CYCLE] market_day(%s, %s) unreadable: %s", cycle_date, gate, e)
        return UNKNOWN
