"""Which stored `daily_book` row may stand for a session, and which stored value a session
takes (#187). Read by `helpers/price_for` only.

A row's session comes from its `captured_at` on the exchange's own calendar, never from its
`date` column. A row captured while that exchange traded is no settlement. An exited row
(qty 0, exit VWAP) and a row flagged `ltp_source` (a broker fallback) are never a price."""
from __future__ import annotations

from datetime import date, datetime

from backend.api.algo import price_session as ps
from backend.api.algo.market_cycle_types import OPEN
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

LTP_SOURCE_LIKE = '%"ltp_source": %'      # `payload_json.snapshot_extras`, flagged rows only


def _as_date(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def _as_stamp(value) -> "datetime | None":
    if value is None:
        return None
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(str(value))
    return value.astimezone(INDIAN_TIMEZONE) if value.tzinfo else value.replace(
        tzinfo=INDIAN_TIMEZONE)


async def _session_of(market: str, stamp: datetime, seen: dict) -> "date | None":
    """The session a capture at `stamp` settles; None between 08:00 and the close of an open
    day (the protected `captured_at < 08:00` cut: a pre-open or intraday price is no
    settlement)."""
    day = stamp.date()
    hours = ps.calendar.hours(day, market)
    part = ("before" if stamp.time() < _mt.SESSION_RESET
            else "trading" if hours.close is None or stamp.time() < hours.close else "after")
    key = (market, day, part)
    if key not in seen:
        if part == "trading" and await ps.calendar.market_day(day, market) == OPEN:
            seen[key] = None
        else:
            seen[key] = await ps.last_session(market, stamp)
    return seen[key]


async def book_by_session(rows: list) -> "tuple[dict, dict]":
    """`rows`: (exchange, symbol, date, ltp, captured_at, flagged), oldest capture first,
    qty 0 already excluded. Returns ({pair: {session: ltp}}, {pair: sessions held with
    no usable price})."""
    prices: dict = {}
    unpriced: dict = {}
    seen: dict = {}
    for exchange, symbol, day, ltp, captured, flagged in rows:
        market = ps.market_of(exchange)
        if not market:
            continue
        stamp = _as_stamp(captured)
        session = await _session_of(market, stamp, seen) if stamp else _as_date(day)
        if session is None:
            continue
        pair = (exchange, symbol)
        if flagged or not ltp or float(ltp) <= 0:
            unpriced.setdefault(pair, set()).add(session)
        else:
            prices.setdefault(pair, {})[session] = float(ltp)    # later capture wins
    return prices, unpriced


async def written_sessions(rows: list) -> set:
    """`rows`: (exchange, date, newest captured_at). The (market, session) a book was
    written for."""
    seen: dict = {}
    out: set = set()
    for exchange, day, captured in rows:
        market = ps.market_of(exchange)
        stamp = _as_stamp(captured)
        session = market and (await _session_of(market, stamp, seen) if stamp else _as_date(day))
        if session:
            out.add((market, session))
    return out


def value_at(session: date, book: dict, unpriced: set, snap: dict, written: bool
             ) -> "tuple[float | None, bool]":
    """(value, older than the session) of one symbol: its book row, else the stored close
    of `price_snapshot`, else the newest older one. A held row without a price, or a
    session with no book written at all, keeps the older book value first (the stored
    close never replaces a held symbol's `daily_book.ltp`)."""
    if session in book:
        return book[session], False
    older_book = [d for d in book if d < session]
    if older_book and (session in unpriced or not written):
        return book[max(older_book)], True
    if session in snap:
        return snap[session], False
    older = {**{d: v for d, v in snap.items() if d < session},
             **{d: book[d] for d in older_book}}
    return (older[max(older)], True) if older else (None, False)
