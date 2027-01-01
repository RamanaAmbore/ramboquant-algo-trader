"""IN's cycle calendar (`CycleCalendar`): market day and trading hours per exchange, from
the exchange-schedule SSOT (framework C.2 and section I). An unloaded schedule or holiday
set is UNKNOWN: never fail-open, never fail-closed."""
from __future__ import annotations

import asyncio
from datetime import date, time

from backend.api.algo.market_cycle_types import CLOSED, OPEN, UNKNOWN, UNKNOWN_HOURS, Hours
from backend.shared import exchanges as _exchanges
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

SCHEDULE_TIMEOUT_S = 20


async def refresh_schedule() -> None:
    """Awaited once per reconcile pass (the clock caches for 60 s)."""
    from backend.api.helpers import exchange_clock
    try:
        await asyncio.wait_for(exchange_clock.refresh(), SCHEDULE_TIMEOUT_S)
    except Exception as e:
        logger.warning("[MARKET-CYCLE] exchange schedule refresh failed: %s", e)


def _gate(exchange: str) -> str:
    from backend.api.helpers import market_status_resolver as msr
    return msr.gate_of(exchange) or exchange.upper()


def _usual_hours(d: date, exchange: str) -> "tuple[time, time]":
    """Configured session of `d` (MCX close DST resolved, CDS on the currency hours)."""
    from backend.api.helpers.segment_cfg import segment_cfg_for_exchange
    from backend.shared.helpers import date_time_utils as dtu
    mcx = _exchanges.hours_group_for_exchange(exchange) == "commodity"
    start, end = (_mt.MCX_OPEN, dtu.mcx_close_time(d)) if mcx else (_mt.NSE_OPEN, _mt.NSE_CLOSE)
    cfg = segment_cfg_for_exchange(exchange)
    if not cfg:
        return start, end
    windows = dtu._parse_session_windows(dtu.resolve_dst_aware_sessions(cfg, d),
                                         *_mt.segment_hours(cfg))
    return windows[0][0], windows[-1][1]


def hours(d: date, exchange: str, *, regular: bool = False) -> Hours:
    """Date row, then the usual hours (the market-status precedence). A closed day
    answers its usual hours, so a trigger always resolves."""
    from backend.api.helpers import exchange_clock as ec
    from backend.api.helpers import market_status_resolver as msr
    try:
        usual = Hours(*_usual_hours(d, exchange), "default")
        if regular:
            return usual
        if not ec._CACHE:
            return UNKNOWN_HOURS
        hit = msr.override(d, exchange, usual.open)
        if hit is not None:
            return Hours(hit.open_time, hit.close_time, "schedule") if hit.windows else usual
        return usual
    except Exception as e:
        logger.warning("[MARKET-CYCLE] hours(%s, %s) unreadable: %s", d, exchange, e)
        return UNKNOWN_HOURS


async def market_day(cycle_date: date, exchange: str) -> str:
    from backend.api.helpers import exchange_clock as ec
    from backend.api.helpers import exchange_clock_holidays as ech
    from backend.api.helpers import market_status_resolver as msr
    gate = _gate(exchange)
    holiday_exchange = ech.GATE_HOLIDAY_EXCHANGE.get(gate)
    if not ec._CACHE or (holiday_exchange and holiday_exchange not in ech._HOLIDAYS):
        return UNKNOWN
    try:
        hit = msr.override(cycle_date, exchange, time.min)
        if hit is not None:
            return OPEN if hit.windows else CLOSED
        if ech.is_feed_holiday(gate, cycle_date):
            return CLOSED
        if gate == "CURRENCY" and not any(r.gate == gate and r.date is None for r in ec._CACHE):
            return OPEN if cycle_date.weekday() < 5 else CLOSED  # no default row seeded yet
        rows = ec._effective_gate_rows_for_date(gate, cycle_date)
        return OPEN if any(r.open_time is not None for r in rows) else CLOSED
    except Exception as e:
        logger.warning("[MARKET-CYCLE] market_day(%s, %s) unreadable: %s", cycle_date, gate, e)
        return UNKNOWN
