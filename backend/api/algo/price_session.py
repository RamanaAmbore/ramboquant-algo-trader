"""Which session a price belongs to, and until when it may be stored (#141).

Per exchange family, from the market cycle's calendar (`market_cycle_calendar`, the
exchange-schedule SSOT). An UNKNOWN calendar answers None: writers refuse, readers keep
their previous behaviour."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from backend.api.algo import market_cycle_calendar as calendar
from backend.api.algo.market_cycle_types import OPEN, UNKNOWN
from backend.shared import exchanges as _exchanges
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

_MARKET_OF_GROUP = {"equity": "NSE", "derivatives": "NFO",     # F&O closes after cash (#140)
                    "currency": "CDS", "commodity": "MCX"}
MARKETS = tuple(_MARKET_OF_GROUP.values())
_LOOK_DAYS = 15                     # longest gap between two sessions that is searched


def market_of(exchange: str) -> "str | None":
    return _MARKET_OF_GROUP.get(_exchanges.hours_group_for_exchange(exchange))


def exchanges_of(market: str) -> "tuple[str, ...]":
    return tuple(code for code in _exchanges.EXCHANGES if market_of(code) == market)


def close_at(market: str, d: date) -> "datetime | None":
    close = calendar.hours(d, market).close
    return None if close is None else datetime.combine(d, close, tzinfo=INDIAN_TIMEZONE)


async def _nearest_open(market: str, d: date, step: int) -> "date | None":
    """The first open day from `d` (inclusive) going `step` days; None if unknown."""
    for n in range(_LOOK_DAYS):
        day = d + timedelta(days=step * n)
        state = await calendar.market_day(day, market)
        if state == UNKNOWN:
            return None
        if state == OPEN:
            return day
    return None


async def next_open_day(market: str, after: date) -> "date | None":
    return await _nearest_open(market, after + timedelta(days=1), 1)


async def previous_open_day(market: str, before: date) -> "date | None":
    return await _nearest_open(market, before - timedelta(days=1), -1)


async def last_session(market: str, now: datetime) -> "date | None":
    """The newest session of `market` whose close has passed."""
    now = now.astimezone(INDIAN_TIMEZONE)
    day = await _nearest_open(market, now.date(), -1)
    if day is None:
        return None
    close = close_at(market, day)
    if close is None:
        return None
    return day if now >= close else await previous_open_day(market, day)


async def cutoff(market: str, session: date) -> "datetime | None":
    """08:00 of the exchange's next open day: the last moment the session may be filled."""
    day = await next_open_day(market, session)
    return None if day is None else datetime.combine(day, _mt.SESSION_RESET,
                                                     tzinfo=INDIAN_TIMEZONE)


async def may_store(market: str, session: date, now: datetime) -> bool:
    """True from the session's close until the cutoff."""
    close, end = close_at(market, session), await cutoff(market, session)
    return close is not None and end is not None and close <= now < end
