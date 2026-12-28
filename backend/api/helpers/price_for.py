"""Which price and previous close a Pulse row shows (#141), per exchange:

- closed (until 08:00 of the next open day): the session's stored price over the stored
  price of the session before; live values are ignored.
- flat (08:00 to the open): price = previous close = the last stored price.
- indicative (NSE 09:00 to the open): the live price, marked estimate, over the stored one.
- open: the live price over the stored previous close (never the broker close field).

A held symbol's previous close stays `daily_book.ltp` (the protected rule), so a watched
row agrees with the positions/holdings row. Other symbols read `price_snapshot`. With
nothing stored, or an unknown calendar, the row keeps the broker values."""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import msgspec
from sqlalchemy import bindparam, text

from backend.api.algo import price_session as ps
from backend.api.algo.market_cycle_types import OPEN, UNKNOWN
from backend.api.database import async_session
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


async def _held_rows(symbols: list, floor: date) -> dict:
    """(exchange, symbol) -> {session: ltp} for symbols in the newest book."""
    out: dict = {}
    async with async_session() as s:
        result = await s.execute(text("""
            SELECT exchange, symbol, date, ltp FROM daily_book
            WHERE kind IN ('positions', 'holdings') AND date >= :floor AND symbol IN :syms
              AND symbol IN (
                SELECT symbol FROM daily_book
                WHERE kind IN ('positions', 'holdings') AND date = (
                    SELECT MAX(date) FROM daily_book WHERE kind IN ('positions', 'holdings')))
            ORDER BY captured_at
        """).bindparams(bindparam("syms", expanding=True)), {"floor": floor, "syms": symbols})
        for exchange, symbol, session, ltp in result.all():
            days = out.setdefault((exchange, symbol), {})
            if ltp and float(ltp) > 0:
                days[_as_date(session)] = float(ltp)     # later capture wins
    return out


def _as_date(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def _newest(prices: dict, upto: date) -> "tuple[date | None, float | None]":
    days = [d for d in prices if d <= upto]
    return (max(days), prices[max(days)]) if days else (None, None)


def _view(now_phase: Phase, snap: dict, held: "dict | None") -> "View | None":
    """`snap` / `held`: {session: price} of one symbol; `held` None when not held."""
    kind, session = now_phase.kind, now_phase.session
    merged = {**snap, **(held or {})}               # daily_book wins for its sessions
    day, price = _newest(merged, session)
    if kind == "closed" and day != session:
        price = None        # not stored yet: the live (closing) value, never an older one
    if held is not None:
        before = session - timedelta(days=1) if kind == "closed" else session
        prev = _newest(held, before)[1]
    else:
        prev = merged.get(now_phase.previous if kind == "closed" else session)
    if kind == "flat":
        # not held: the last stored price is the previous close, older ones estimated
        value = prev if held is not None else price
        if value is None:
            return None
        return View(kind, value, value, held is None and day != session)
    if price is None and prev is None:
        return None
    return View(kind, price, prev, price is not None and day != session)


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
    held = await _held_rows(symbols, floor)
    out = {}
    for pair in wanted:
        found = _view(phases[ps.market_of(pair[0])], snap.get(pair, {}), held.get(pair))
        if found:
            out[pair] = found
    return out


def apply(view: View, ltp: float, close: "float | None") -> "tuple[float, float | None, bool]":
    """(ltp, previous close, estimated) a row shows, given its live values."""
    prev = view.prev_close or close
    if view.kind == "closed":
        return view.price or ltp, prev, view.estimated
    if view.kind == "flat":
        return view.price, view.prev_close, view.estimated
    estimated = view.kind == "indicative" and bool(ltp) and ltp != prev
    return ltp or (prev or 0.0), prev, estimated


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
        known = {p for p in pairs if p}
        found = await views(known, now)
        if remember:                        # stale: cached or substituted, not a quote
            await _remember({p: float(getattr(r, ltp) or 0.0) for r, p in zip(rows, pairs)
                             if p and not getattr(r, "stale", False)}, now)
        return [_replaced(r, found[p], ltp, close) if p in found else r
                for r, p in zip(rows, pairs)]
    except Exception as e:
        logger.warning("[PRICE-FOR] stored prices not applied: %s", e)
        return rows


def _replaced(row, view: View, ltp: str, close: str):
    price, prev, estimated = apply(view, getattr(row, ltp), getattr(row, close))
    change, pct = day_change(price, prev)
    values = {ltp: price, close: prev, "change_pct": pct}
    fields = row.__struct_fields__
    for name, value in (("change", change), ("price_estimated", estimated),
                        ("current_price", price), ("is_animating", view.kind == "open")):
        if name in fields:
            values[name] = value
    return msgspec.structs.replace(row, **values)


def pair_of(key: str) -> "tuple[str, str] | None":
    """"EXCH:SYMBOL" -> (exchange, symbol)."""
    head, sep, tail = (key or "").partition(":")
    return (head.upper(), tail.upper()) if sep else None
