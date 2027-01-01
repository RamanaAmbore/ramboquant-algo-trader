"""#130: after a restart in closed hours the underlying spot comes from the stored
closing price; and the stored set holds the keys the positions view asks for."""
from __future__ import annotations

import asyncio

import pytest

from backend.api.algo import derivatives
from backend.api.algo import price_capture as pc
from backend.api.persistence import price_snapshot_store as store
from backend.api.persistence import write_queue
from backend.api.routes import positions_spots
from backend.brokers import broker_last_good as lkg
from backend.tests.price_snapshot_world import FRI, SUN, THU, at, world  # noqa: F401

pytestmark = pytest.mark.asyncio

KEY = "NSE:NIFTY 50"
ROW = ("NSE", "NIFTY 50")


@pytest.fixture
def restarted(monkeypatch):
    """A fresh process: no ticker tick, empty last-good cache, Sunday noon."""
    monkeypatch.setattr("backend.brokers.kite_ticker.get_ticker",
                        lambda: type("T", (), {"get_ltp_by_sym": lambda self, s: None})())
    monkeypatch.setattr(lkg, "_LAST_GOOD_LTP", {})
    monkeypatch.setattr(positions_spots, "timestamp_indian", lambda: at(SUN, 12))


async def _spots(monkeypatch):
    monkeypatch.setattr(write_queue, "_main_loop", asyncio.get_running_loop())
    return await asyncio.to_thread(positions_spots._frozen_spots, {KEY})


async def test_cold_restart_reads_fridays_stored_close(world, restarted, monkeypatch):
    await store.write({ROW: 24100.0}, FRI, settled=True)
    assert await _spots(monkeypatch) == {KEY: 24100.0}


async def test_an_older_session_is_never_used(world, restarted, monkeypatch):
    await store.write({ROW: 23900.0}, THU, settled=True)
    assert await _spots(monkeypatch) == {}


async def test_held_option_root_and_matching_month_future_are_stored(world, monkeypatch):
    await world.book("NIFTY27JAN25000CE", exchange="NFO", ltp=1)
    await world.book("GOLDM27FEB70000PE", exchange="MCX", ltp=1)
    monkeypatch.setattr(derivatives, "_mcx_nearest_future_symbol",
                        lambda *a, **k: "GOLDM27APRFUT")

    async def front(pairs):
        return [("GOLDM27FEBFUT", "MCX")]
    monkeypatch.setattr("backend.api.algo.symbol_resolver.resolve_virtual_roots", front)
    assert ROW in await pc.session_symbols("NSE", FRI)
    assert {("MCX", "GOLDM27APRFUT"), ("MCX", "GOLDM27FEBFUT")} <= \
        await pc.session_symbols("MCX", FRI)


async def test_unpatched_resolution_with_a_cold_instrument_cache(world):
    for symbol, exchange in (("CRUDEOIL27FEB6000CE", "MCX"), ("USDINR27FEB85CE", "CDS"),
                             ("SENSEX27FEB80000CE", "BFO")):
        await world.book(symbol, exchange=exchange, ltp=1)
    for market in ("NSE", "NFO", "CDS", "MCX"):
        found = await pc.session_symbols(market, FRI)
        assert all(e and s for e, s in found), found
        print(market, sorted(found))
    assert ("BSE", "SENSEX") in await pc.session_symbols("NSE", FRI)


async def test_one_unresolvable_root_does_not_fail_the_capture_set(world, monkeypatch):
    await world.book("NIFTY27JAN25000CE", exchange="NFO", ltp=1)
    await world.book("CRUDEOIL27FEB6000CE", exchange="MCX", ltp=1)

    async def boom(pairs):
        raise RuntimeError("instruments unreadable")
    monkeypatch.setattr("backend.api.algo.symbol_resolver.resolve_virtual_roots", boom)
    assert ("MCX", "CRUDEOIL27FEB6000CE") in await pc.session_symbols("MCX", FRI)
    assert ROW in await pc.session_symbols("NSE", FRI)
