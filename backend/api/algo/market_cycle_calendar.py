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
    """Awaited once per reconcile pass (the clock caches for 60 s, today's special
    sessions for the day)."""
    from backend.api.helpers import exchange_clock
    from backend.brokers import broker_apis as ba
    try:
        await asyncio.wait_for(exchange_clock.refresh(), SCHEDULE_TIMEOUT_S)
        for exchange in ("NSE", "MCX"):
            await asyncio.wait_for(ba.fetch_special_sessions_async(exchange), SCHEDULE_TIMEOUT_S)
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
    """Date row, then special session, then the usual hours (the market-status
    precedence). A closed day answers its usual hours, so a trigger always resolves.
    Special sessions are readable for today only."""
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
        spans = [(r["start"], r["end"]) for r in msr.specials_on(exchange, d)
                 if r.get("start") and r.get("end") and r["start"] < r["end"]]
        if not spans:
            return usual
        return Hours(min(s for s, _ in spans), max(e for _, e in spans), "special_session")
    except Exception as e:
        logger.warning("[MARKET-CYCLE] hours(%s, %s) unreadable: %s", d, exchange, e)
        return UNKNOWN_HOURS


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
    gate = _gate(exchange)
    holiday_exchange = ech.GATE_HOLIDAY_EXCHANGE.get(gate)
    if not ec._CACHE or (holiday_exchange and holiday_exchange not in ech._HOLIDAYS):
        return UNKNOWN
    try:
        hit = msr.override(cycle_date, exchange, time.min)
        if hit is not None:
            return OPEN if hit.windows else CLOSED
        # special rows are filed under the calendar exchange, as msr.specials_on reads them
        special = await _special_session("MCX" if gate == "MCX" else "NSE", cycle_date)
        if special is not None:
            return OPEN if special else CLOSED
        if cycle_date in _parse_extra_trading_days():
            return OPEN
        if ech.is_feed_holiday(gate, cycle_date):
            return CLOSED
        if gate == "CURRENCY" and not any(r.gate == gate and r.date is None for r in ec._CACHE):
            return OPEN if cycle_date.weekday() < 5 else CLOSED  # no default row seeded yet
        rows = ec._effective_gate_rows_for_date(gate, cycle_date)
        return OPEN if any(r.open_time is not None for r in rows) else CLOSED
    except Exception as e:
        logger.warning("[MARKET-CYCLE] market_day(%s, %s) unreadable: %s", cycle_date, gate, e)
        return UNKNOWN
