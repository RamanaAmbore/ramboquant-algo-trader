"""#187 contract: watchlist, batch quote, movers (also the `symbols.*` agents), option spot
(analytics and strategy-analytics share `_resolve_spot`), single quote, chain and strategy
closed legs show the same price, previous close and % for a contract. The broker's
`ohlc.close` is wrong in every case, so any leak of it fails.

Not covered here: the positions grid's own `daily_book` query is PostgreSQL only."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.api.helpers import price_for as pf
from backend.api.helpers import price_for_wrap as wrap
from backend.api.persistence import price_snapshot_store as store
from backend.api.routes import options, options_helpers, watchlist
from backend.api.routes.options_schemas import ChainQuoteRow, ChainQuotesResponse
from backend.api.routes.options_strategy_helpers import _strategy_snapshot_quote_fallback
from backend.api.routes.quote_schemas import (BatchQuoteResponse, BatchQuoteRow,
                                              QuoteResponse)
from backend.api.routes.watchlist_schemas import MoverRow, MoversResponse, WatchlistQuote
from backend.tests.price_snapshot_world import FRI, MON, SAT, THU, at, world  # noqa: F401

pytestmark = pytest.mark.asyncio

WRONG = 77.0
# name -> (exchange, contract, previous close, last session's close, live price)
CASES = {
    "held": ("NSE", "INFY", 101.0, 111.0, 120.0),
    "unheld": ("NSE", "TCS", 200.0, 210.0, 220.0),
    "one_account_exited": ("NSE", "SBIN", 301.0, 311.0, 320.0),
    "mcx_root": ("MCX", "GOLDFUT", 901.0, 911.0, 920.0),
}


@pytest.fixture
async def book(world, monkeypatch):
    monkeypatch.setattr(pf, "async_session", world.factory)
    monkeypatch.setattr(pf, "clock", lambda: world.now)
    pf._phases.clear()
    options._LAST_KNOWN_SPOT.clear()
    for symbol, exchange, when in (("INFY", "NSE", (15, 45)), ("SBIN", "NSE", (15, 45)),
                                   ("GOLDFUT", "MCX", (23, 45))):
        prev, last = next((c[2], c[3]) for c in CASES.values() if c[1] == symbol)
        for session, price in ((THU, prev), (FRI, last)):
            await world.book(symbol, exchange=exchange, session=session, ltp=price,
                             captured=at(session, *when))
    await world.book("SBIN", account="A2", session=FRI, ltp=5, qty=0, captured=at(FRI, 15, 50))
    await store.write({("NSE", "TCS"): 200.0}, THU, settled=True)
    await store.write({("NSE", "TCS"): 210.0}, FRI, settled=True)
    yield world
    pf._phases.clear()
    options._LAST_KNOWN_SPOT.clear()


async def _batch(exchange, symbol, live):
    from backend.api.routes.quote_stored import _with_stored_prices
    key_symbol = "GOLD" if exchange == "MCX" else symbol
    resp = BatchQuoteResponse(refreshed_at="x", items=[
        BatchQuoteRow(exchange=exchange, tradingsymbol=key_symbol, ltp=live, close=WRONG)])
    out = await _with_stored_prices(resp, SimpleNamespace(
        input_to_broker={f"{exchange}:{key_symbol}": f"{exchange}:{symbol}"}))
    row = out.items[0]
    return row.ltp, row.close, row.change_pct


async def _watched(exchange, symbol, live):
    row = WatchlistQuote(item_id=1, tradingsymbol=symbol, quote_symbol=symbol,
                         exchange=exchange, ltp=live, close=WRONG)
    [r] = await watchlist._stored_quotes([row], [f"{exchange}:{symbol}"])
    return r.ltp, r.close, r.change_pct


async def _movers(exchange, symbol, live):
    """Through `_get_movers_rows`, the computation the route and the agents share."""
    row = MoverRow(tradingsymbol="GOLD" if exchange == "MCX" else symbol, exchange=exchange,
                   quote_symbol=symbol, last_price=live, previous_close=WRONG,
                   change_pct=1.0, peak_pct=1.0, sticky=False)

    async def built(is_demo):
        return MoversResponse(movers=[row], threshold_pct=0.0, session_date="x")
    from backend.api.routes.watchlist_stored import _on_stored_prices
    r = (await _on_stored_prices(built)(False)).movers[0]
    return r.last_price, r.previous_close, r.change_pct


async def _spot(exchange, symbol, live, monkeypatch):
    async def quote(broker, keys, *a, **kw):
        return {k: {"last_price": live, "ohlc": {"close": WRONG}} for k in keys}
    monkeypatch.setattr(options_helpers, "gateway_quote", quote)
    monkeypatch.setattr(options_helpers, "lookup_mcx_front_month_future",
                        AsyncMock(return_value=symbol))
    underlying = "GOLD" if exchange == "MCX" else symbol
    price, _, prev, _ = await options._resolve_spot(underlying, None)
    return price, prev, (price - prev) / prev * 100.0


def _expected(case, state):
    _, _, prev, last, live = CASES[case]
    price, ref = (last, prev) if state == "closed" else (live, last)
    return price, ref, (price - ref) / ref * 100.0


STATES = {"closed": at(SAT, 12), "open": at(MON, 10), "pre_open": at(MON, 9, 5)}


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("case", CASES)
async def test_every_surface_agrees(book, monkeypatch, case, state):
    exchange, symbol, _, _, live = CASES[case]
    book.now = STATES[state]
    want = pytest.approx(_expected(case, state))
    got = {"batch": await _batch(exchange, symbol, live),
           "watchlist": await _watched(exchange, symbol, live),
           "movers": await _movers(exchange, symbol, live),
           "spot": await _spot(exchange, symbol, live, monkeypatch)}
    for surface, values in got.items():
        assert values == want, surface


@pytest.mark.parametrize("case", CASES)
async def test_the_closed_hours_only_surfaces_show_the_session_price(book, case):
    exchange, symbol, _, last, live = CASES[case]
    book.now = STATES["closed"]
    single = await wrap.with_stored_quote(
        QuoteResponse(tradingsymbol=symbol, exchange=exchange, ltp=live, tick_size=0.05),
        exchange, symbol)
    assert single.ltp == last
    legs = await _strategy_snapshot_quote_fallback({f"{exchange}:{symbol}": symbol})
    assert legs[f"{exchange}:{symbol}"]["ohlc"]["close"] == last
    chain = await wrap.with_stored_chain(ChainQuotesResponse(
        underlying="X", expiry="x", rows=[ChainQuoteRow(
            k=1.0, ce_bid=live, ce_ask=live, pe_bid=None, pe_ask=None, ce_sym=symbol,
            exchange=exchange, ce_ltp=live)]))
    [row] = chain.rows
    assert (row.ce_ltp, row.ce_bid, row.ce_ask) == (last, last, last)


async def test_open_quotes_and_real_depth_are_left_alone(book):
    book.now = STATES["open"]
    quote = QuoteResponse(tradingsymbol="INFY", exchange="NSE", ltp=120.0, tick_size=0.05)
    assert (await wrap.with_stored_quote(quote, "NSE", "INFY")).ltp == 120.0
    failed = QuoteResponse(tradingsymbol="INFY", exchange="NSE", ltp=0.0, tick_size=0.05,
                           error="no_quote", stale=True)
    book.now = STATES["closed"]
    pf._phases.clear()
    assert (await wrap.with_stored_quote(failed, "NSE", "INFY")) is failed


async def test_a_broker_close_standing_for_the_spot_has_no_previous_close(book):
    book.now = STATES["open"]
    got = await wrap.stored_spot("INFY", (WRONG, "close", WRONG, None))
    assert got == (WRONG, "close", None, None)
    assert await wrap.stored_spot("INFY", (5.0, "override", None, None)) == (
        5.0, "override", None, None)


async def test_a_close_price_is_never_cached_as_a_spot():
    options._LAST_KNOWN_SPOT.clear()
    options._spot_cache_put("ZZZ", 10.0, "close", None, None)
    assert options._spot_cache_get("ZZZ") is None


async def test_the_spot_cache_does_not_outlive_its_session():
    from backend.shared.helpers.session_anchor import seconds_to_reset
    assert seconds_to_reset(at(FRI, 7)) == 3600
    assert seconds_to_reset(at(FRI, 9)) == 23 * 3600
