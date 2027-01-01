"""Fetch and store the closing prices of one session of one exchange family (#141).

A run that finds an account's close write missing rewrites its held book, quantity and P&L
included (`complete_held_book`). A failed fetch raises (the task retries); a symbol the
broker answers without a price stays unpriced; nothing is written after the cutoff."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta

from sqlalchemy import func, select, text

from backend.api.algo import price_session as ps
from backend.api.background_tasks._common import _run_content
from backend.api.database import async_session
from backend.api.models import DailyBook
from backend.api.persistence import price_snapshot_store as store
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.tasks import spawn_retained

logger = get_logger(__name__)

_CHUNK = 500                        # Kite quote() limit


def clock() -> datetime:
    from backend.api.algo.market_cycle import clock as engine_clock
    return engine_clock()


class FetchFailed(RuntimeError):
    """A fetch or a step failed; the run is retried. `partial`: prices already answered."""

    def __init__(self, message: str, partial: "dict | None" = None):
        super().__init__(message)
        self.partial = partial or {}


# -- the session's symbol set ---------------------------------------------------
async def _held(session: date) -> "set[tuple[str, str]]":
    """(exchange, symbol) of the newest book on or before the session."""
    async with async_session() as s:
        rows = (await s.execute(text("""
            SELECT DISTINCT exchange, symbol FROM daily_book
            WHERE kind IN ('positions', 'holdings')
              AND date = (SELECT MAX(date) FROM daily_book
                          WHERE kind IN ('positions', 'holdings') AND date <= :d)
        """), {"d": session})).all()
    return {(str(e).upper(), str(sym).upper()) for e, sym in rows if e and sym}


async def _watched() -> "set[tuple[str, str]]":
    """Every watchlist item, virtual roots resolved to the contract (`_NEXT` included)."""
    from backend.api.routes.watchlist import _build_quote_key
    from backend.api.models import WatchlistItem
    from sqlalchemy import select
    async with async_session() as s:
        items = (await s.execute(select(WatchlistItem))).scalars().all()
    out: set = set()
    for item in items:
        key, _ = await _build_quote_key(item)
        exchange, symbol = key.split(":", 1)
        out.add((exchange.upper(), symbol.upper()))
    return out


async def _underlying(exchange: str, symbol: str) -> "tuple[str, str] | None":
    """The root a held derivative is priced against (index, share or front future)."""
    from backend.api.algo.derivatives import (
        is_mcx_underlying, parse_tradingsymbol, underlying_ltp_key)
    from backend.api.algo.symbol_resolver import resolve_virtual_roots
    parsed = parse_tradingsymbol(symbol)
    if not parsed or not parsed.get("root"):
        return None
    root = str(parsed["root"]).upper()
    if ps.market_of(exchange) in ("NSE", "NFO"):
        if is_mcx_underlying(root):
            return None
        head, tail = underlying_ltp_key(root).split(":", 1)
        return head.upper(), tail.upper()
    [(contract, exch)] = await resolve_virtual_roots([(root, exchange)])
    return (exch, contract) if contract != root else None


def _option_spot(symbol: str) -> "tuple[str, str] | None":
    """The key the positions view reads as a held option's spot (#130): for MCX the
    matching-month future, which can differ from the root's front contract."""
    from backend.api.algo.derivatives import option_underlying_quote_key, parse_tradingsymbol
    if (parse_tradingsymbol(symbol) or {}).get("kind") != "opt":
        return None
    head, sep, tail = (option_underlying_quote_key(symbol) or "").partition(":")
    return (head.upper(), tail.upper()) if sep else None


async def movers_row_of(session: date):
    """The stored winners/losers row of the session, or None."""
    from backend.api.models import MoversSnapshot
    from sqlalchemy import select
    async with async_session() as s:
        return (await s.execute(
            select(MoversSnapshot).where(MoversSnapshot.date == session))).scalar_one_or_none()


async def _movers(session: date) -> "set[tuple[str, str]]":
    """Winners/losers of an NSE session; written now if the close run never did."""
    import json
    from backend.api.algo.derivatives import underlying_ltp_key
    row = await movers_row_of(session)
    if row is None:
        from backend.api.routes.watchlist import _force_movers_snapshot
        if not await _force_movers_snapshot(session.isoformat()):
            raise FetchFailed("winners/losers of the session could not be fetched")
        row = await movers_row_of(session)
    if row is None:
        return set()
    out = set()
    for item in json.loads(row.payload_json):
        if str(item.get("exchange") or "NSE").upper() != "NSE":
            continue
        head, tail = underlying_ltp_key(item["tradingsymbol"]).split(":", 1)
        out.add((head.upper(), tail.upper()))
    return out


async def session_symbols(market: str, session: date) -> "set[tuple[str, str]]":
    """Held, watched, the roots of held derivatives and (NSE) the winners/losers."""
    held = await _held(session)
    found = held | await _watched()
    for exchange, symbol in held:
        try:                    # one unresolvable root never fails the whole capture
            spots = (await _underlying(exchange, symbol), _option_spot(symbol))
        except Exception as e:  # noqa: BLE001
            logger.warning("[PRICE-SNAPSHOT] no spot key for %s:%s: %s", exchange, symbol, e)
            continue
        found.update(spot for spot in spots if spot)
    return {(e, s) for e, s in found if ps.market_of(e) == market}


# -- prices ---------------------------------------------------------------------
def _positive(answered: dict) -> "dict[tuple[str, str], float]":
    out = {}
    for key, quote in answered.items():
        price = float((quote or {}).get("last_price") or 0.0)
        if price > 0:
            exchange, symbol = key.split(":", 1)
            out[(exchange.upper(), symbol.upper())] = price
    return out


async def fetch_prices(pairs: "set[tuple[str, str]]", *,
                       allow_empty: bool = False) -> "dict[tuple[str, str], float]":
    """`last_price` per pair; pairs answered without a positive price are absent. A failed
    batch raises with the earlier batches' prices. An answer with no symbol at all is a
    failure unless `allow_empty` (only never-priced symbols are asked for, others priced)."""
    from backend.brokers.registry import get_market_data_broker
    keys = sorted(f"{e}:{s}" for e, s in pairs)
    answered: dict = {}
    try:
        broker = get_market_data_broker()
        for i in range(0, len(keys), _CHUNK):
            answered.update(await _run_content(broker.quote, keys[i:i + _CHUNK]) or {})
    except Exception as e:
        raise FetchFailed(f"quote failed: {type(e).__name__}: {e}", _positive(answered)) from e
    if keys and not answered and not allow_empty:
        raise FetchFailed(f"quote answered nothing for {len(keys)} symbols")
    return _positive(answered)


async def _settle_time(market: str, session: date) -> datetime:
    from backend.api.algo.market_lifecycle import _settled_offset_minutes
    return ps.close_at(market, session) + timedelta(minutes=_settled_offset_minutes())


async def capture(market: str, session: date, *, refetch: bool = False) -> int:
    """Freeze the session's set and price it. `refetch`: also replace the prices stored
    before close+15 (the settled run). Returns the number of prices stored."""
    if await ps.cutoff(market, session) is None:
        raise FetchFailed(f"{market} calendar unreadable")
    if not await ps.may_store(market, session, clock()):
        return 0
    exchanges = ps.exchanges_of(market)
    await store.ensure(await session_symbols(market, session), session)
    movers_error = None
    if market == "NSE":
        try:
            await store.ensure(await _movers(session), session)
        except FetchFailed as e:
            movers_error = e                    # price the rest first, then retry
    stored = await _price_set(market, session, exchanges, refetch)
    if movers_error:
        raise movers_error
    return stored


async def _price_set(market: str, session: date, exchanges: tuple, refetch: bool) -> int:
    unpriced = await store.stored_set(session, exchanges, unpriced_only=True)
    wanted = (await store.stored_set(session, exchanges, unsettled_only=True)
              if refetch else unpriced)
    if not wanted:
        return 0
    priced_before = len(await store.stored_set(session, exchanges)) > len(unpriced)
    failure = None
    try:
        prices = await fetch_prices(wanted, allow_empty=priced_before and wanted <= unpriced)
    except FetchFailed as e:
        prices, failure = e.partial, e
    now = clock()                               # the fetch may have crossed the cutoff
    if not await ps.may_store(market, session, now):
        return 0
    settled = now >= await _settle_time(market, session)
    stored = await store.write(prices, session, settled=settled)
    if len(prices) < len(wanted):
        logger.warning("[PRICE-SNAPSHOT] %s %s: %d of %d symbols answered without a price",
                       market, session, len(wanted) - len(prices), len(wanted))
    if failure:
        raise failure
    return stored


# -- the held book ----------------------------------------------------------------
_FILL_BOOK = text("""
    UPDATE daily_book SET ltp = (
        SELECT p.price FROM price_snapshot p
        WHERE p.session_date = daily_book.date AND p.symbol = daily_book.symbol
          AND p.exchange = daily_book.exchange AND p.price IS NOT NULL)
    WHERE date = :d AND exchange = :x AND kind IN ('positions', 'holdings')
      AND qty <> 0 AND (ltp IS NULL OR ltp <= 0)
      AND EXISTS (
        SELECT 1 FROM price_snapshot p
        WHERE p.session_date = daily_book.date AND p.symbol = daily_book.symbol
          AND p.exchange = daily_book.exchange AND p.price IS NOT NULL)
""")


async def fill_book_ltp(market: str, session: date) -> None:
    """Price only: an open held row of the session with no `ltp` (its close write was
    missed) takes the stored price. Never touches a stored `ltp`, quantity or P&L. Only
    from close+15 and only before the 08:00 that ends the session's own day, the window
    of the startup recovery it replaces: a later price is not made a previous close."""
    from backend.api.algo.expiry_freeze import session_date_of
    now = clock()
    if (session_date_of(now) != session or not await ps.may_store(market, session, now)
            or now < await _settle_time(market, session)):
        return
    async with async_session() as s:
        for exchange in ps.exchanges_of(market):
            await s.execute(_FILL_BOOK, {"d": session, "x": exchange})
        await s.commit()


def _written_before(stamps: dict, closes: dict) -> bool:
    """True when an account's positions predate the family's close, or its holdings (equity
    only) the NSE close. No positions write at all counts as before."""
    def before(kind):
        newest, close = stamps[kind], closes[kind]
        return (newest if newest.tzinfo else newest.replace(tzinfo=close.tzinfo)) < close
    return "positions" not in stamps or any(before(kind) for kind in stamps)


async def _accounts_to_write(market: str, session: date, rewrite: bool) -> "list[str]":
    """Accounts with no book rows of the session and, with `rewrite`, accounts whose close
    write never happened. A confirmed-empty marker counts as a positions write. Positions
    hold F&O, so they are current only if written from the F&O close."""
    from backend.brokers.registry import all_brokers
    async with async_session() as s:
        rows = (await s.execute(
            select(DailyBook.account, DailyBook.kind, func.max(DailyBook.captured_at))
            .where(DailyBook.date == session,
                   DailyBook.kind.in_(("positions", "positions_empty", "holdings")))
            .group_by(DailyBook.account, DailyBook.kind))).all()
    stamps: dict = {}
    for account, kind, newest in rows:
        group = "holdings" if kind == "holdings" else "positions"
        kinds = stamps.setdefault(account, {})
        kinds[group] = max(newest, kinds.get(group, newest))
    closes = {"positions": max(ps.close_at(market, session), ps.close_at("NFO", session)),
              "holdings": ps.close_at("NSE", session)}
    return [b.account for b in all_brokers()
            if b.account not in stamps
            or (rewrite and _written_before(stamps[b.account], closes))]


async def complete_held_book(market: str, session: date) -> None:
    """A late whole-book write (quantity, price, P&L), from close+15, never while any
    family (F&O included) is open and only while no later session has completed (the
    broker shows the book as it is now):
    - an account with no book rows of the session, until the cutoff;
    - an account whose rows predate this close (the app was down), only before the 08:00
      that ends the session's own day."""
    from backend.api.algo.daily_snapshot import snapshot_daily_book
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.api.helpers import exchange_clock
    now = clock()
    if not await ps.may_store(market, session, now) or now < await _settle_time(market, session):
        return
    latest = [await ps.last_session(m, now) for m in ps.MARKETS]
    if any(d is not None and d > session for d in latest):
        return
    if any(exchange_clock.is_exchange_open(m) for m in ps.MARKETS):
        return                              # a later family's run or `price_fill` does it
    accounts = await _accounts_to_write(market, session, session_date_of(now) == session)
    if not accounts:
        return
    # shielded: a time-limit cut never splits an account's rows from its orphan pruning
    result = await asyncio.shield(spawn_retained(
        snapshot_daily_book(target_date=session, market_open=False, accounts=accounts),
        name="price-held-book"))
    if result.get("errors"):
        raise FetchFailed(f"held book: {result['errors'][0]}")


async def settle_session(market: str, session: date, *, refetch: bool = False) -> int:
    """The held book first (contracts traded since the last write join the price set), then
    the prices, then any still missing `ltp`. A failed step does not stop the next one."""
    errors: list = []

    async def attempt(step):
        try:
            return await step
        except Exception as e:
            errors.append(f"{type(e).__name__}: {e}")

    await attempt(complete_held_book(market, session))
    stored = await attempt(capture(market, session, refetch=refetch))
    await attempt(fill_book_ltp(market, session))
    if errors:
        raise FetchFailed("; ".join(errors))
    return stored
