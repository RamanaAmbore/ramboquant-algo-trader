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
_GATE_OF = {"NSE": "NON-MCX", "BSE": "NON-MCX", "NFO": "NON-MCX", "CDS": "CURRENCY"}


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
    return _GATE_OF.get(exchange.upper(), exchange.upper())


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


def _date_row_hours(d: date, exchange: str, trading_open: time) -> "Hours | None":
    """An open date row of the gate; it may move the open later, never earlier. The
    system's pinned copy of a default row is not an override."""
    from backend.api.helpers import exchange_clock as ec
    spans = [(max(r.open_time, trading_open), r.close_time) for r in ec._CACHE
             if r.date == d and r.gate.upper() == _gate(exchange)
             and exchange.upper() in [x.upper() for x in (r.exchanges or [])]
             and r.is_open and r.open_time and r.close_time
             and not (r.source == "system" and str(r.reason or "").startswith("pinned:"))]
    if not spans:
        return None
    return Hours(min(s for s, _ in spans), max(e for _, e in spans), "schedule")


def _special_hours(d: date, exchange: str) -> "Hours | None":
    """A special session. The sync reader holds today's rows only: another date
    answers its usual hours."""
    from backend.brokers import broker_apis as ba
    rows = ba.fetch_special_sessions("MCX" if _gate(exchange) == "MCX" else "NSE")
    spans = [(r["start"], r["end"]) for r in rows or []
             if r.get("date") == d and r.get("start") and r.get("end") and r["start"] < r["end"]]
    if not spans:
        return None
    return Hours(min(s for s, _ in spans), max(e for _, e in spans), "special_session")


def hours(d: date, exchange: str, *, regular: bool = False) -> Hours:
    """Date row, then special session, then the usual hours. A closed day answers its
    usual hours, so a trigger always resolves."""
    from backend.api.helpers import exchange_clock as ec
    try:
        usual = Hours(*_usual_hours(d, exchange), "default")
        if regular:
            return usual
        if not ec._CACHE:
            return UNKNOWN_HOURS
        return (_date_row_hours(d, exchange, usual.open)
                or _special_hours(d, exchange) or usual)
    except Exception as e:
        logger.warning("[MARKET-CYCLE] hours(%s, %s) unreadable: %s", d, exchange, e)
        return UNKNOWN_HOURS


async def _special_session(exchange: str, day: date) -> bool:
    from backend.brokers import broker_apis as ba
    rows = await asyncio.wait_for(ba._read_special_sessions_async(exchange, day), SCHEDULE_TIMEOUT_S)
    return any(r.get("date") == day and r.get("start") and r.get("end") and r["start"] < r["end"]
               for r in rows)


async def market_day(cycle_date: date, exchange: str) -> str:
    from backend.api.helpers import exchange_clock as ec
    from backend.api.helpers import exchange_clock_holidays as ech
    gate = _gate(exchange)
    holiday_exchange = ech.GATE_HOLIDAY_EXCHANGE.get(gate)
    if not ec._CACHE or (holiday_exchange and holiday_exchange not in ech._HOLIDAYS):
        return UNKNOWN
    try:
        if any(r.open_time is not None for r in ec._effective_gate_rows_for_date(gate, cycle_date)):
            return OPEN
        return OPEN if await _special_session(exchange.upper(), cycle_date) else CLOSED
    except Exception as e:
        logger.warning("[MARKET-CYCLE] market_day(%s, %s) unreadable: %s", cycle_date, gate, e)
        return UNKNOWN
