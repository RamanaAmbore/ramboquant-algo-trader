"""Which date ranges of a stored daily series must still be fetched (split out of
`ohlcv_store`, which re-exports these names)."""
from __future__ import annotations

import asyncio
import time
from datetime import date, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.api.persistence.ohlcv_store import OHLCVBar

# ── Missing-range computation ─────────────────────────────────────────────────

_MARKET_GAP_DAYS = 6   # gaps ≤ this many calendar days are legitimate (weekends + holidays)


# Tails the broker answered with nothing new (expired contract, unlisted holiday):
# (symbol, exchange, session) -> monotonic time of that answer.
_EMPTY_TAILS: dict[tuple[str, str, date], float] = {}
_EMPTY_TAIL_RETRY_S = 900.0


def _last_completed_session(exchange: str, upto: date, after: date) -> "date | None":
    """Newest trading day in (after, upto], by the weekday and holiday calendar."""
    from backend.brokers.broker_apis import fetch_holidays
    try:
        holidays = fetch_holidays("MCX" if exchange == "MCX" else "NSE") or set()
    except Exception:
        holidays = set()
    day = upto
    while day > after:
        if day.weekday() < 5 and day not in holidays:
            return day
        day -= timedelta(days=1)
    return None


async def _stale_tail_session(
    sym: str, exch: str, db_bars: list[OHLCVBar], to_d: date, today: date,
) -> "date | None":
    """The completed session the stored tail lacks (#153), or None. Today never
    counts: its bar is not persisted. A recently empty answer is not re-asked."""
    if not db_bars:
        return None
    db_max = date.fromisoformat(max(b["date"] for b in db_bars))
    upto = min(to_d, today - timedelta(days=1))
    if upto <= db_max:
        return None
    session = await asyncio.to_thread(_last_completed_session, exch, upto, db_max)
    asked = _EMPTY_TAILS.get((sym, exch, session))
    if asked is not None and time.monotonic() - asked < _EMPTY_TAIL_RETRY_S:
        return None
    return session


def _note_tail_answer(sym: str, exch: str, session: date,
                      merged: "dict[str, OHLCVBar]") -> None:
    """Remember a tail fetch that brought nothing up to *session*."""
    if max(merged, default="") >= session.isoformat():
        return
    if len(_EMPTY_TAILS) > 2000:
        _EMPTY_TAILS.clear()
    _EMPTY_TAILS[(sym, exch, session)] = time.monotonic()


def _compute_missing_ranges(
    existing_bars: list[OHLCVBar],
    from_d: date,
    to_d: date,
    tail_session: "date | None" = None,
) -> list[tuple[date, date]]:
    """Return the date ranges that are NOT covered by `existing_bars` within
    the interval [from_d, to_d].

    Rules:
    - Gaps ≤ _MARKET_GAP_DAYS (6) calendar days between consecutive existing
      bars are treated as legitimate market closures and do NOT split the
      covered range into two separate holes.
    - The function returns the minimum set of (start, end) pairs that the
      caller must fetch from the broker to produce a complete [from_d, to_d]
      series when merged with existing_bars.

    Four structural cases (returned slices):
      a. existing entirely inside [from_d, to_d] → [(from_d, existing_min-1),
                                                      (existing_max+1, to_d)]
      b. existing overlaps tail of requested → [(from_d, existing_min-1)]
      c. existing overlaps head of requested → [(existing_max+1, to_d)]
      d. existing disjoint / empty            → [(from_d, to_d)]

    Gaps ≤ _MARKET_GAP_DAYS between the boundary of existing_bars and the
    requested boundary are absorbed (treated as holidays), so a request for
    Mon 2026-01-05 where the existing bars end on Fri 2025-12-26 (gap=10 days)
    would still produce a fetch, but a gap of 4 days (e.g. Easter + Easter
    Monday) would not.
    """
    if not existing_bars:
        return [(from_d, to_d)]

    existing_dates = sorted({b["date"] for b in existing_bars})
    db_min = date.fromisoformat(existing_dates[0])
    db_max = date.fromisoformat(existing_dates[-1])

    missing: list[tuple[date, date]] = []

    # Head gap: from_d .. db_min-1 (if more than _MARKET_GAP_DAYS away)
    if (db_min - from_d).days > _MARKET_GAP_DAYS:
        head_to = db_min - timedelta(days=1)
        if head_to >= from_d:
            missing.append((from_d, head_to))

    # Tail gap: db_max+1 .. to_d (if more than _MARKET_GAP_DAYS away)
    # A completed session after db_max is a hole however short the gap (#153).
    if (to_d - db_max).days > _MARKET_GAP_DAYS or (tail_session and tail_session > db_max):
        tail_from = db_max + timedelta(days=1)
        if tail_from <= to_d:
            missing.append((tail_from, to_d))

    return missing
