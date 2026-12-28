"""Fetch and store the closing prices of one session of one exchange family (#141).

A late run writes prices only; see `complete_held_book` for the one exception (an account
with no book rows of the session). A failed fetch raises (the task retries); a symbol the
broker answers without a price stays unpriced; nothing is written after the cutoff."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta

from sqlalchemy import text

from backend.api.algo import price_session as ps
from backend.api.database import async_session
from backend.api.persistence import price_snapshot_store as store
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_CHUNK = 500                        # Kite quote() limit


def clock() -> datetime:
    from backend.api.algo.market_cycle import clock as engine_clock
    return engine_clock()


class FetchFailed(RuntimeError):
    """The quote call itself failed; the run is retried."""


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
    if not parsed or not parsed.get("underlying"):
        return None
    root = str(parsed["underlying"]).upper()
    if ps.market_of(exchange) == "NSE":
        if is_mcx_underlying(root):
            return None
        head, tail = underlying_ltp_key(root).split(":", 1)
        return head.upper(), tail.upper()
    [(contract, exch)] = await resolve_virtual_roots([(root, exchange)])
    return (exch, contract) if contract != root else None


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
        root = await _underlying(exchange, symbol)
        if root:
            found.add(root)
    return {(e, s) for e, s in found if ps.market_of(e) == market}


# -- prices ---------------------------------------------------------------------
async def fetch_prices(pairs: "set[tuple[str, str]]") -> "dict[tuple[str, str], float]":
    """`last_price` per pair; pairs answered without a positive price are absent."""
    from backend.brokers.registry import get_market_data_broker
    keys = sorted(f"{e}:{s}" for e, s in pairs)
    answered: dict = {}
    try:
        broker = get_market_data_broker()
        for i in range(0, len(keys), _CHUNK):
            answered.update(await asyncio.to_thread(broker.quote, keys[i:i + _CHUNK]) or {})
    except Exception as e:
        raise FetchFailed(f"quote failed: {type(e).__name__}: {e}") from e
    if keys and not answered:
        raise FetchFailed(f"quote answered nothing for {len(keys)} symbols")
    out = {}
    for key, quote in answered.items():
        price = float((quote or {}).get("last_price") or 0.0)
        if price > 0:
            exchange, symbol = key.split(":", 1)
            out[(exchange.upper(), symbol.upper())] = price
    return out


async def _settle_time(market: str, session: date) -> datetime:
    from backend.api.algo.market_lifecycle import _settled_offset_minutes
    return ps.close_at(market, session) + timedelta(minutes=_settled_offset_minutes())


async def capture(market: str, session: date, *, refetch: bool = False) -> int:
    """Freeze the session's set and price it. `refetch`: overwrite every row (the settled
    run), else only the unpriced ones. Returns the number of prices stored."""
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
    wanted = await store.stored_set(session, exchanges, unpriced_only=not refetch)
    if not wanted:
        return 0
    prices = await fetch_prices(wanted)
    now = clock()                               # the fetch may have crossed the cutoff
    if not await ps.may_store(market, session, now):
        return 0
    settled = now >= await _settle_time(market, session)
    stored = await store.write(prices, session, settled=settled)
    if len(prices) < len(wanted):
        logger.warning("[PRICE-SNAPSHOT] %s %s: %d of %d symbols answered without a price",
                       market, session, len(wanted) - len(prices), len(wanted))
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


async def _accounts_without_book(session: date) -> "list[str]":
    from backend.brokers.registry import all_brokers
    loaded = [b.account for b in all_brokers()]
    async with async_session() as s:
        have = {r[0] for r in (await s.execute(text(
            "SELECT DISTINCT account FROM daily_book "
            "WHERE date = :d AND kind IN ('positions', 'holdings')"), {"d": session})).all()}
    return [a for a in loaded if a not in have]


async def complete_held_book(market: str, session: date) -> None:
    """A late whole-book write, only for accounts with no book rows of the session, only
    after close+15 and only while no market has traded since (the broker shows the book
    as it is now)."""
    from backend.api.algo.daily_snapshot import snapshot_daily_book
    from backend.api.helpers import exchange_clock
    now = clock()
    if not await ps.may_store(market, session, now) or now < await _settle_time(market, session):
        return
    latest = [await ps.last_session(m, now) for m in ps.MARKETS]
    if any(d is not None and d > session for d in latest):
        return
    missing = await _accounts_without_book(session)
    if not missing:
        return
    open_now = any(exchange_clock.is_exchange_open(m) for m in ps.MARKETS)
    result = await snapshot_daily_book(target_date=session, market_open=open_now,
                                       accounts=missing)
    if result.get("errors"):
        raise FetchFailed(f"held book: {result['errors'][0]}")
