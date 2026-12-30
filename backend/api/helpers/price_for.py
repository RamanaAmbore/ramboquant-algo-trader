"""Which price and previous close a Pulse row shows (#141), per exchange:

- closed (until 08:00 of the next open day): the session's stored price over the stored
  price of the session before; live values are ignored.
- flat (08:00 to the open): price = previous close = the last stored price.
- indicative (NSE 09:00 to the open): the live price, marked estimate, over the stored one.
- open: the live price over the stored previous close (never the broker close field).

A held symbol's previous close stays `daily_book.ltp` (the protected rule), so a watched
row agrees with the positions/holdings row; which book row counts for a session is in
`price_for_book`. Other symbols read `price_snapshot`. An older value or the broker's is
flagged estimated; with an unknown calendar the row keeps the broker values.

`resolve` is the one reader: no other module derives a price or previous close."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import msgspec
from sqlalchemy import bindparam, text

from backend.api.algo import price_session as ps
from backend.api.algo.market_cycle_types import OPEN, UNKNOWN
from backend.api.database import async_session
from backend.api.helpers import price_for_book as fb
from backend.api.helpers.day_change import day_change
from backend.api.persistence import price_snapshot_store as store
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_PHASE_TTL_S = 30
_phases: dict = {}              # (market, minute) -> (monotonic, Phase | None)
_OLDER_DAYS = 15


@dataclass(frozen=True)
class Phase:
    kind: str                   # closed | flat | indicative | open
    session: date               # newest session whose close has passed
    previous: "date | None" = None      # the session before it (closed only)


@dataclass(frozen=True)
class View:
    kind: str
    price: "float | None" = None        # stored price of the session
    prev_close: "float | None" = None
    estimated: bool = False             # `price` is older than the session
    prev_estimated: bool = False        # `prev_close` is older than its session


def clock() -> datetime:
    return datetime.now(INDIAN_TIMEZONE)


async def _trading_phase(market: str, now: datetime) -> "Phase | None":
    """08:00 to the close of an open day; None outside it (or unknown)."""
    today = now.date()
    if now.time() < _mt.SESSION_RESET:
        return None
    if await ps.calendar.market_day(today, market) != OPEN:
        return None
    hours = ps.calendar.hours(today, market)
    if hours.open is None or now.time() >= hours.close:
        return None
    previous = await ps.previous_open_day(market, today)
    if previous is None:
        return None
    if now.time() >= hours.open:
        return Phase("open", previous)
    pre_open = market in ("NSE", "NFO") and now.time() >= _mt.NSE_PREOPEN
    return Phase("indicative" if pre_open else "flat", previous)


async def _compute_phase(market: str, now: datetime) -> "Phase | None":
    if await ps.calendar.market_day(now.date(), market) == UNKNOWN:
        return None
    trading = await _trading_phase(market, now)
    if trading:
        return trading
    session = await ps.last_session(market, now)
    if session is None:
        return None
    return Phase("closed", session, await ps.previous_open_day(market, session))


async def phase(market: str, now: datetime) -> "Phase | None":
    key = (market, now.replace(second=0, microsecond=0))
    hit = _phases.get(key)
    if hit and time.monotonic() - hit[0] < _PHASE_TTL_S:
        return hit[1]
    found = await _compute_phase(market, now)
    if len(_phases) > 64:
        _phases.clear()
    _phases[key] = (time.monotonic(), found)
    return found


async def ticks_closed(exchange: str) -> bool:
    """True while live ticks of `exchange` must be ignored (close until the open, the NSE
    pre-open excepted). Unknown or unreadable: False, the tick passes."""
    try:
        market = ps.market_of(exchange)
        now_phase = market and await phase(market, clock())
        return bool(now_phase) and now_phase.kind in ("closed", "flat")
    except Exception as e:
        logger.debug("[PRICE-FOR] tick filter off for %s: %s", exchange, e)
        return False


async def any_indicative(exchanges) -> bool:
    """True while one of `exchanges` is in the NSE pre-open (live indicative price)."""
    try:
        now = clock()
        for market in {ps.market_of(e) for e in exchanges} - {None}:
            now_phase = await phase(market, now)
            if now_phase and now_phase.kind == "indicative":
                return True
    except Exception as e:
        logger.debug("[PRICE-FOR] pre-open check failed: %s", e)
    return False


# -- stored values -----------------------------------------------------------------
async def _snapshot_rows(symbols: list, floor: date) -> dict:
    """(exchange, symbol) -> {session: price}, priced rows only."""
    out: dict = {}
    async with async_session() as s:
        result = await s.execute(text(
            "SELECT exchange, symbol, session_date, price FROM price_snapshot "
            "WHERE price IS NOT NULL AND session_date >= :floor AND symbol IN :syms"
        ).bindparams(bindparam("syms", expanding=True)), {"floor": floor, "syms": symbols})
        for exchange, symbol, session, price in result.all():
            out.setdefault((exchange, symbol), {})[_as_date(session)] = float(price)
    return out


async def _book_rows(symbols: list, floor: date) -> list:
    """Priced-or-held book rows: qty 0 (exit VWAP) is never read."""
    async with async_session() as s:
        result = await s.execute(text("""
            SELECT exchange, symbol, date, ltp, captured_at,
                   CASE WHEN payload_json LIKE :flag THEN 1 ELSE 0 END
            FROM daily_book
            WHERE kind IN ('positions', 'holdings') AND date >= :floor AND symbol IN :syms
              AND COALESCE(qty, 0) <> 0
            ORDER BY captured_at
        """).bindparams(bindparam("syms", expanding=True)),
            {"floor": floor, "syms": symbols, "flag": fb.LTP_SOURCE_LIKE})
        return result.all()


async def _book_days(floor: date) -> list:
    """Every exchange and day a book was written for, exited rows included."""
    async with async_session() as s:
        result = await s.execute(text("""
            SELECT exchange, date, MAX(captured_at) FROM daily_book
            WHERE kind IN ('positions', 'holdings') AND date >= :floor AND ltp > 0
            GROUP BY exchange, date
        """), {"floor": floor})
        return result.all()


def _as_date(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def _view(now_phase: Phase, snap: dict, book: dict, unpriced: set,
          written: set) -> "View | None":
    """One symbol's stored values; `snap` / `book`: {session: price}."""
    kind, session = now_phase.kind, now_phase.session
    if kind == "closed":
        price = book.get(session) or snap.get(session)    # never an older one: live instead
        prev, stale = (fb.value_at(now_phase.previous, book, unpriced, snap,
                                   now_phase.previous in written)
                       if now_phase.previous else (None, False))
        if price is None and prev is None:
            return None
        return View(kind, price, prev, False, stale)
    value, stale = fb.value_at(session, book, unpriced, snap, session in written)
    if value is None:
        return None
    if kind == "flat":
        return View(kind, value, value, stale, stale)
    return View(kind, None, value, False, stale)


async def views(pairs: "set[tuple[str, str]]", now: "datetime | None" = None) -> dict:
    """(exchange, symbol) -> View, for the pairs that have stored values."""
    now = (now or clock()).astimezone(INDIAN_TIMEZONE)
    phases = {}
    for market in {ps.market_of(e) for e, _ in pairs} - {None}:
        phases[market] = await phase(market, now)
    wanted = {(e, s) for e, s in pairs if phases.get(ps.market_of(e))}
    if not wanted:
        return {}
    symbols = sorted({s for _, s in wanted})
    floor = now.date() - timedelta(days=_OLDER_DAYS + 5)
    snap = await _snapshot_rows(symbols, floor)
    book, unpriced = await fb.book_by_session(await _book_rows(symbols, floor))
    written = await fb.written_sessions(await _book_days(floor))
    out = {}
    for pair in wanted:
        market = ps.market_of(pair[0])
        found = _view(phases[market], snap.get(pair, {}), book.get(pair, {}),
                      unpriced.get(pair, set()), {d for m, d in written if m == market})
        if found:
            out[pair] = found
    return out


def apply(view: View, ltp: float, close: "float | None") -> "tuple[float, float | None, bool]":
    """(ltp, previous close, estimated) a row shows, given its live values. A previous
    close taken from the broker because nothing is stored is flagged."""
    if view.kind == "flat":
        return view.price, view.prev_close, view.estimated
    prev = view.prev_close or close
    flagged = view.prev_estimated if view.prev_close else bool(close)
    if view.kind == "closed":
        return view.price or ltp, prev, view.estimated or flagged
    indicative = view.kind == "indicative" and bool(ltp) and ltp != prev
    return ltp or (prev or 0.0), prev, indicative or flagged


async def resolve(live: "dict[tuple[str, str], tuple]", now: "datetime | None" = None) -> dict:
    """The one price reader: (exchange, symbol) -> live (ltp, broker close) in,
    (price, previous close, estimated, phase kind) out. A pair of a market whose phase is
    unknown is left out (the caller keeps its values)."""
    now = (now or clock()).astimezone(INDIAN_TIMEZONE)
    found = await views(set(live), now)
    out = {}
    for pair, (ltp, close) in live.items():
        view = found.get(pair)
        if view:
            out[pair] = (*apply(view, ltp, close), view.kind)
            continue
        market = ps.market_of(pair[0])
        now_phase = market and await phase(market, now)
        if now_phase:
            out[pair] = (ltp, close, bool(close), now_phase.kind)
    return out


# -- rows ----------------------------------------------------------------------------
async def _remember(live: "dict[tuple[str, str], float]", now: datetime) -> None:
    """A symbol first read after its close (newly watched): store it under the last
    session, never after 08:00 of the next open day."""
    by_market: dict = {}
    for pair, price in live.items():
        by_market.setdefault(ps.market_of(pair[0]), {})[pair] = price
    for market, prices in by_market.items():
        now_phase = market and await phase(market, now)
        if not now_phase or now_phase.kind != "closed":
            continue
        if not await ps.may_store(market, now_phase.session, now):
            continue
        have = await store.stored_set(now_phase.session, ps.exchanges_of(market))
        new = {p: v for p, v in prices.items() if p not in have and v > 0}
        if new:
            await store.write(new, now_phase.session, settled=False, source="read")


async def overlay(rows: list, pairs: list, *, ltp: str, close: str,
                  now: "datetime | None" = None, remember: bool = False) -> list:
    """`rows[i]` belongs to broker pair `pairs[i]` (None: left alone). `ltp` / `close`
    name the row's fields. `remember`: the values are fresh broker quotes, so a symbol
    with nothing stored may be stored from them (rows marked stale never are). Never raises: on any error the rows are returned as given."""
    try:
        now = now or clock()
        live = {p: (getattr(r, ltp), getattr(r, close)) for r, p in zip(rows, pairs) if p}
        if remember:                        # stale: cached or substituted, not a quote
            await _remember({p: float(getattr(r, ltp) or 0.0) for r, p in zip(rows, pairs)
                             if p and not getattr(r, "stale", False)}, now)
        found = await resolve(live, now)      # after `_remember`: it may store a close
        return [_replaced(r, found[p], ltp, close) if p in found else r
                for r, p in zip(rows, pairs)]
    except Exception as e:
        logger.warning("[PRICE-FOR] stored prices not applied: %s", e)
        return rows


def _replaced(row, shown: tuple, ltp: str, close: str):
    price, prev, estimated, kind = shown
    change, pct = day_change(price, prev)
    values = {ltp: price, close: prev, "change_pct": pct}
    fields = row.__struct_fields__
    for name, value in (("change", change), ("price_estimated", estimated),
                        ("current_price", price), ("is_animating", kind == "open")):
        if name in fields:
            values[name] = value
    return msgspec.structs.replace(row, **values)


def pair_of(key: str) -> "tuple[str, str] | None":
    """"EXCH:SYMBOL" -> (exchange, symbol)."""
    head, sep, tail = (key or "").partition(":")
    return (head.upper(), tail.upper()) if sep else None
