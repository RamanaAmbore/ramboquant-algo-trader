"""#141 readers: which price / previous close watchlist, batch quote and movers rows show."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.api.helpers import price_for as pf
from backend.api.persistence import price_snapshot_store as store
from backend.api.routes.quote_schemas import BatchQuoteResponse, BatchQuoteRow
from backend.api.routes.watchlist_schemas import MoverRow, MoversResponse, WatchlistQuote
from backend.tests.price_snapshot_world import (  # noqa: F401
    FRI, MON, SAT, THU, TUE, at, world)

pytestmark = pytest.mark.asyncio

W = ("NSE", "WATCHED")


@pytest.fixture
async def stored(world, monkeypatch):
    """WATCHED closed at 100 on Thursday and 110 on Friday."""
    monkeypatch.setattr(pf, "async_session", world.factory)
    monkeypatch.setattr(pf, "clock", lambda: world.now)
    pf._phases.clear()
    await store.write({W: 100.0}, THU, settled=True)
    await store.write({W: 110.0}, FRI, settled=True)
    return world


def _row(ltp=120.0, close=90.0):
    return WatchlistQuote(item_id=1, tradingsymbol="WATCHED", quote_symbol="WATCHED",
                          exchange="NSE", ltp=ltp, close=close)


async def _shown(world, now, *, ltp=120.0, pair=W, stale=False):
    world.now = now
    pf._phases.clear()
    row = _row(ltp)
    row.stale = stale
    [r] = await pf.overlay([row], [pair], ltp="ltp", close="close", now=now, remember=True)
    return r.ltp, r.close, r.change, r.price_estimated


@pytest.mark.parametrize("now,shown", [
    (at(FRI, 16), (110.0, 100.0, 10.0, False)),         # closed: stored pair, live ignored
    (at(SAT, 12), (110.0, 100.0, 10.0, False)),
    (at(MON, 7, 59), (110.0, 100.0, 10.0, False)),
    (at(MON, 8), (110.0, 110.0, 0.0, False)),           # 08:00: flat
    (at(MON, 8, 59), (110.0, 110.0, 0.0, False)),
    (at(MON, 9), (120.0, 110.0, 10.0, True)),           # NSE pre-open: indicative
    (at(MON, 9, 15), (120.0, 110.0, 10.0, False)),      # open: stored previous close
])
async def test_a_watched_row_through_the_day(stored, now, shown):
    assert await _shown(stored, now) == shown


async def test_the_reset_is_per_exchange(stored):
    """NSE holiday with the MCX evening open: NSE keeps the closed values all day."""
    stored.holidays = {("NSE", MON), ("MCX", MON)}
    await store.write({("MCX", "GOLDFUT"): 80.0}, FRI, settled=True)
    assert await _shown(stored, at(MON, 10)) == (110.0, 100.0, 10.0, False)
    assert (await _shown(stored, at(MON, 10), pair=("MCX", "GOLDFUT")))[:3] == (80.0, 80.0, 0.0)


async def test_a_missing_session_keeps_the_older_price_marked(stored):
    await stored.sql("DELETE FROM price_snapshot WHERE session_date=:d", d=FRI)
    assert await _shown(stored, at(MON, 8, 30)) == (100.0, 100.0, 0.0, True)


async def test_nothing_stored_keeps_the_broker_values_and_flags_them(stored):
    """#187: the broker close is the last resort and is marked estimated."""
    assert await _shown(stored, at(MON, 8, 30), pair=("NSE", "NEW")) == (120.0, 90.0, 30.0, True)


@pytest.mark.parametrize("now,kept", [(at(SAT, 3), True), (at(MON, 8, 30), False)])
async def test_a_symbol_first_read_after_the_close_is_stored(stored, now, kept):
    await _shown(stored, now, pair=("NSE", "NEW"))
    assert (await stored.price("NEW") == 120.0) is kept


async def test_a_cached_or_substituted_value_is_never_stored(stored):
    await _shown(stored, at(SAT, 3), pair=("NSE", "NEW"), stale=True)
    assert await stored.price("NEW") == "absent"


async def test_just_after_the_close_an_older_price_never_replaces_the_live_one(stored):
    """Before the close write has run, the row shows the live (closing) value."""
    await stored.sql("DELETE FROM price_snapshot WHERE session_date=:d", d=FRI)
    assert await _shown(stored, at(FRI, 15, 30)) == (120.0, 100.0, 20.0, False)


async def test_a_held_symbol_keeps_the_book_previous_close(stored):
    """The protected rule: daily_book.ltp, even over a stored snapshot price."""
    from backend.tests.price_snapshot_world import THU as thu
    await stored.book("WATCHED", session=thu, ltp=101)
    await stored.book("WATCHED", session=FRI, ltp=111)
    assert await _shown(stored, at(SAT, 12)) == (111.0, 101.0, 10.0, False)
    assert await _shown(stored, at(MON, 8, 30)) == (111.0, 111.0, 0.0, False)
    assert await _shown(stored, at(MON, 10)) == (120.0, 111.0, 9.0, False)


async def test_a_held_symbol_with_no_book_price_is_not_given_a_new_previous_close(stored):
    """Not approved (Q6): the older daily_book.ltp stays the previous close."""
    await stored.book("WATCHED", session=THU, ltp=101)
    await stored.book("WATCHED", session=FRI, ltp=None)
    assert (await _shown(stored, at(MON, 10)))[1] == 101.0


async def test_a_read_error_returns_the_rows_unchanged(stored, monkeypatch):
    monkeypatch.setattr(pf, "views", AsyncMock(side_effect=RuntimeError("db")))
    assert await _shown(stored, at(SAT, 12)) == (120.0, 90.0, 0.0, False)


async def test_watchlist_quotes_apply_the_stored_prices(stored, monkeypatch):
    from backend.api.routes import watchlist
    stored.now = at(SAT, 12)
    monkeypatch.setattr(watchlist, "_batch_broker_quotes", AsyncMock(return_value={
        "NSE:WATCHED": {"last_price": 120.0, "ohlc": {"close": 90.0}}}))
    item = SimpleNamespace(id=1, tradingsymbol="WATCHED", exchange="NSE")
    [r] = await watchlist._fetch_quotes([item])
    assert (r.ltp, r.close) == (110.0, 100.0)


async def test_batch_quote_applies_them_per_key(stored):
    """A mixed NSE + MCX batch after 15:30: NSE is stored, MCX stays live."""
    from backend.api.routes.quote import _with_stored_prices
    stored.now = at(FRI, 16)
    await store.write({("MCX", "GOLDFUT"): 80.0}, THU, settled=True)
    resp = BatchQuoteResponse(refreshed_at="x", items=[
        BatchQuoteRow(exchange="NSE", tradingsymbol="WATCHED", ltp=120.0, close=90.0),
        BatchQuoteRow(exchange="MCX", tradingsymbol="GOLD", ltp=85.0, close=70.0)])
    out = await _with_stored_prices(resp, SimpleNamespace(
        input_to_broker={"MCX:GOLD": "MCX:GOLDFUT"}))
    assert [(r.ltp, r.close) for r in out.items] == [(110.0, 100.0), (85.0, 80.0)]


async def test_winners_and_losers_read_zero_before_the_open_and_keep_their_side(stored):
    from backend.api.routes.watchlist import _movers_with_stored_prices
    stored.now = at(MON, 8, 30)
    await store.write({("NSE", "INFY"): 1500.0}, FRI, settled=True)
    row = MoverRow(tradingsymbol="INFY", exchange="NSE", last_price=1500.0,
                   previous_close=1600.0, change_pct=-6.25, peak_pct=-6.25, sticky=False)
    out = await _movers_with_stored_prices(
        MoversResponse(movers=[row], threshold_pct=3.0, session_date="2026-12-21"))
    [r] = out.movers
    assert (r.previous_close, r.change_pct, r.direction) == (1500.0, 0.0, "losers")


@pytest.mark.parametrize("now,dropped", [
    (at(FRI, 15, 29), False), (at(FRI, 15, 30), True), (at(MON, 8, 30), True),
    (at(MON, 9), False), (at(MON, 10), False),
])
async def test_live_ticks_of_a_closed_exchange_are_dropped(stored, now, dropped):
    from backend.api.routes import quote
    stored.now = now
    quote._TOKEN_MAP_CACHE.clear()
    quote._TOKEN_EXCHANGE.clear()
    quote._TOKEN_SOURCE[0] = None
    quote._TOKEN_MAP_CACHE["1999-01-01"] = {("OLD", "MCX"): 7, ("OLD2", "MCX"): 8}
    today = quote._TOKEN_MAP_CACHE[quote._ist_today()] = {
        ("WATCHED", "NSE"): 7, ("ALIAS", "NSE"): 7}
    try:
        assert await quote._tick_dropped(7) is dropped
        assert ("7" in await quote._open_ticks({"7": {}})) is not dropped
        assert await quote._tick_dropped(999) is False
        quote._TOKEN_EXCHANGE[55] = "MARKER"      # not rebuilt for the same map
        await quote._tick_dropped(7)
        assert quote._TOKEN_EXCHANGE[55] == "MARKER" and quote._TOKEN_SOURCE[0] is today
    finally:
        quote._TOKEN_MAP_CACHE.clear()
        quote._TOKEN_EXCHANGE.clear()


async def test_a_holding_on_another_exchange_does_not_price_the_row(stored):
    await stored.book("WATCHED", exchange="BSE", session=FRI, ltp=555, kind="holdings")
    assert (await _shown(stored, at(SAT, 12)))[:2] == (110.0, 100.0)


@pytest.mark.parametrize("now,holiday,mcx_time", [
    (at(MON, 9, 5), False, False), (at(MON, 18), True, True)])
async def test_nse_names_stay_while_only_mcx_is_open(stored, monkeypatch, now, holiday,
                                                     mcx_time):
    """Mon 09:05 (NSE pre-open) and an NSE holiday evening: last session's names."""
    import json
    from backend.api.routes import watchlist as wl
    from backend.shared.helpers import date_time_utils as dtu
    if holiday:
        stored.holidays = {("NSE", MON), ("MCX", MON)}
    stored.now = now
    await store.write({("NSE", "INFY"): 1500.0}, FRI, settled=True)
    snap = SimpleNamespace(date=FRI, captured_at=at(FRI, 15, 30), payload_json=json.dumps([{
        "tradingsymbol": "INFY", "exchange": "NSE", "last_price": 1500.0,
        "previous_close": 1600.0, "change_pct": -6.25, "peak_pct": -6.25}]))
    monkeypatch.setattr(dtu, "timestamp_indian", lambda: now)
    monkeypatch.setattr(wl, "_load_latest_movers_snapshot", AsyncMock(return_value=snap))
    monkeypatch.setattr(wl, "_movers_prewarm_special_sessions", AsyncMock())
    monkeypatch.setattr(wl, "_movers_probe_market_state", lambda _n: (False, True))
    monkeypatch.setattr(wl, "_movers_rebuild_universes_if_needed", AsyncMock())
    monkeypatch.setattr(wl, "_movers_build_key_to_meta",
                        lambda *_: {"MCX:GOLDFUT": {"underlying": "GOLD", "exchange": "MCX"}})
    monkeypatch.setattr(wl, "_movers_fetch_quotes_cached",
                        AsyncMock(return_value={"MCX:GOLDFUT": {}}))
    resp = await wl._movers_with_stored_prices(await wl._get_movers_rows(False))
    assert [r.tradingsymbol for r in resp.movers] == ["INFY"]
    if holiday:                                  # NSE stays on the closed values
        assert resp.movers[0].previous_close == 1600.0
    else:
        assert resp.movers[0].previous_close == 1500.0


async def test_an_nse_only_batch_in_the_pre_open_is_quoted_live(stored, monkeypatch):
    stored.now = at(MON, 9, 5)
    assert await pf.any_indicative({"NSE"}) is True
    stored.now = at(MON, 8, 30)
    pf._phases.clear()
    assert await pf.any_indicative({"NSE"}) is False
