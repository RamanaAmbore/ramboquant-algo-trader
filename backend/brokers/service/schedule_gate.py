"""`exchange_schedule` date rows for conn_service (#142, docs/features/market-status.md).

Level 1 of the market-status rule (a date row, the one way to declare a special
session, beats holiday and weekday hours). conn_service does not load the API's
schedule cache, so it reads today's rows itself; the rule here is held to
``market_status_resolver.override`` by a parity test.

Freshness: today's rows are re-read after ``TTL_S``, so a same-day edit arrives
without a restart. Fail-safe: a failed read keeps the last good rows of the same
day (nothing changes); with none it answers "no override", which is the calendar
path that applied before; ``read_failed`` lets the caller treat that as UNKNOWN.
Failures are never cached.
"""
from __future__ import annotations

import asyncio
import time as _clock
from datetime import date, datetime, time

from backend.shared import exchanges as _exchanges
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.derivatives_hours import HOURS_KEY
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

TTL_S = 60.0
_READ_TIMEOUT_S = 5.0
_GATE_OF_GROUP = {"equity": "NON-MCX", "derivatives": "NON-MCX", "commodity": "MCX",
                  "currency": "CURRENCY"}

_snapshot: "tuple[date, list, float] | None" = None  # (day, rows, read at)
_unread: "date | None" = None  # day whose rows were never read successfully


def reset() -> None:
    global _snapshot, _unread
    _snapshot = _unread = None


def read_failed(day: date) -> bool:
    """True when *day*'s rows could not be read and none are held: a declared
    session may be missed, so a "closed" answer is not trustworthy."""
    return _unread == day


async def _read_dated_rows(day: date) -> "list[dict]":
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import ExchangeSchedule
    cols = ("gate", "exchanges", "date", "is_open", "open_time", "close_time", "source", "reason")
    async with async_session() as s:
        found = (await s.execute(
            select(ExchangeSchedule).where(ExchangeSchedule.date == day))).scalars().all()
        return [{c: getattr(r, c) for c in cols} for r in found]


async def dated_rows(day: date) -> "list[dict]":
    global _snapshot, _unread
    held = _snapshot if _snapshot is not None and _snapshot[0] == day else None
    if held is not None and _clock.monotonic() - held[2] < TTL_S:
        return held[1]
    try:
        rows = await asyncio.wait_for(_read_dated_rows(day), _READ_TIMEOUT_S)
    except Exception as e:
        logger.warning("[CONN-TICKER-CALENDAR] exchange_schedule date rows unreadable (%s): %r",
                       "keeping last read" if held else "no override applied", e)
        _unread = None if held else day
        return held[1] if held else []
    _snapshot, _unread = (day, rows, _clock.monotonic()), None
    return rows


def _is_today_pin(row: dict) -> bool:
    return (row.get("source") == "system" and bool(row.get("is_open"))
            and str(row.get("reason") or "").startswith("pinned:"))


def _runs(row: dict) -> bool:
    return (row.get("is_open") is not False and row.get("open_time") is not None
            and row.get("close_time") is not None)


def override_windows(rows: list, exchange: str, trading_open: time) -> "list | None":
    """Level 1 for one exchange: None = no date row decides; [] = closed all day;
    else half-open (start, end) windows."""
    exch = exchange.upper()
    rows = [r for r in rows if not _is_today_pin(r)]

    def lists(r):
        return exch in [e.upper() for e in (r.get("exchanges") or [])]

    if any(lists(r) and (r.get("is_open") is False or r.get("open_time") is None) for r in rows):
        return []
    gate = _GATE_OF_GROUP.get(_exchanges.hours_group_for_exchange(exch))
    mine = [r for r in rows if str(r.get("gate")).upper() == gate]
    if not mine:
        return None
    windows = [(max(r["open_time"], trading_open), r["close_time"])
               for r in mine if lists(r) and r.get("is_open") and _runs(r)]
    return sorted((s, e) for s, e in windows if s < e)


def _trading_open(exchange: str, seg_cfg: dict) -> time:
    from backend.shared.helpers.utils import config
    key = HOURS_KEY.get(_exchanges.hours_group_for_exchange(exchange))
    if key:
        seg_cfg = config.get(key, None) or seg_cfg
    return _mt.segment_hours(seg_cfg)[0]


async def _segment_hits(seg_cfg: dict, day: date) -> list:
    rows = await dated_rows(day)
    seg_cfg = seg_cfg or {}
    codes = seg_cfg.get("exchanges") or [seg_cfg.get("holiday_exchange", "NSE")]
    return [override_windows(rows, c, _trading_open(c, seg_cfg)) for c in codes]


async def segment_day(seg_cfg: dict, day: date) -> "bool | None":
    """True: a date row gives the segment a session today. False: date rows close
    all of it. None: the calendar decides."""
    hits = await _segment_hits(seg_cfg, day)
    if any(hits):
        return True
    return False if all(h == [] for h in hits) else None


async def segment_now(seg_cfg: dict, now: datetime) -> "bool | None":
    """Same as ``segment_day`` for this minute."""
    t = now.time().replace(second=0, microsecond=0)
    hits = await _segment_hits(seg_cfg, now.date())
    if any(h and any(s <= t < e for s, e in h) for h in hits):
        return True
    return False if all(h is not None for h in hits) else None


async def all_closed(segments: dict, day: date) -> bool:
    for cfg in segments.values():
        if await segment_day(cfg, day) is not False:
            return False
    return True


def _nse_floor_close() -> time:
    """Latest default close of the non-MCX markets (equity and currency)."""
    from backend.shared.helpers.utils import config
    cds = config.get("currency_hours", None)
    return max(_mt.NSE_CLOSE, _mt.segment_hours(cds)[1]) if cds else _mt.NSE_CLOSE


async def connectivity_bounds(day: date, mcx: "tuple[time, time]",
                              default: "tuple[time, time]") -> "tuple[time, time]":
    """(open, close) of the shared ticker: the MCX gate bounds, widened by every
    other gate's date row. When an MCX date row narrows the default, the non-MCX
    markets keep their hours unless a date row closes them too."""
    rows = await dated_rows(day)
    spans = [mcx]
    spans += [(r["open_time"], r["close_time"]) for r in rows
              if str(r.get("gate")).upper() != "MCX" and _runs(r)]
    narrowed = mcx[0] > default[0] or mcx[1] < default[1]
    if narrowed and override_windows(rows, "NSE", time.min) != []:
        spans.append((default[0], _nse_floor_close()))
    return min(s for s, _ in spans), max(e for _, e in spans)
