"""#141: storage rules, session/cutoff arithmetic, the capture body and restart catch-up."""
from __future__ import annotations

import pytest

from backend.api.algo import price_capture as pc
from backend.api.algo import price_session as ps
from backend.api.algo.market_cycle_stages import CYCLE
from backend.api.persistence import price_snapshot_store as store
from backend.tests.price_snapshot_world import (  # noqa: F401
    FRI, MON, SAT, SUN, THU, TUE, at, world)

pytestmark = pytest.mark.asyncio

HELD = ("NSE", "HELD")


# -- storage ---------------------------------------------------------------------
async def test_zero_never_replaces_and_unsettled_never_replaces_settled(world):
    await store.ensure({HELD}, FRI)
    assert await world.price("HELD") is None
    await store.write({HELD: 100.0}, FRI, settled=False)
    await store.write({HELD: 0.0}, FRI, settled=True)
    assert await world.price("HELD") == 100.0
    await store.write({HELD: 101.0}, FRI, settled=True)
    await store.write({HELD: 99.0}, FRI, settled=False)
    await store.ensure({HELD}, FRI)
    assert await world.price("HELD") == 101.0


# -- sessions --------------------------------------------------------------------
@pytest.mark.parametrize("now,session", [
    (at(FRI, 15, 29), THU), (at(FRI, 15, 30), FRI), (at(SAT, 12), FRI),
    (at(MON, 7, 59), FRI), (at(MON, 15, 30), MON),
])
async def test_last_session(world, now, session):
    assert await ps.last_session("NSE", now) == session


@pytest.mark.parametrize("now,ok", [
    (at(FRI, 15, 29), False), (at(FRI, 15, 30), True), (at(SAT, 3), True),
    (at(SUN, 12), True), (at(MON, 7, 59), True), (at(MON, 8), False), (at(MON, 10), False),
])
async def test_may_store_until_0800_of_the_next_open_day(world, now, ok):
    assert await ps.may_store("NSE", FRI, now) is ok


async def test_the_cutoff_is_per_exchange(world):
    world.holidays = {("NSE", MON), ("MCX", MON)}       # MCX still trades its evening
    assert await ps.cutoff("NSE", FRI) == at(TUE, 8)
    assert await ps.cutoff("MCX", FRI) == at(MON, 8)


# -- capture and restarts --------------------------------------------------------
@pytest.mark.parametrize("now,stored", [
    (at(FRI, 23, 50), True), (at(SAT, 3), True), (at(SUN, 12), True),
    (at(MON, 7, 59), True), (at(MON, 8, 1), False), (at(MON, 10), False),
])
async def test_a_restart_fills_friday_until_monday_0800_only(world, now, stored):
    await world.watch(HELD)
    world.quotes = {"NSE:HELD": 100.0}
    world.now = now
    await pc.capture("NSE", FRI)
    assert await world.price("HELD") == (100.0 if stored else "absent")


async def test_catch_up_is_symbol_by_symbol(world):
    await world.watch(HELD, ("NSE", "OTHER"))
    await store.ensure({HELD}, FRI)
    await store.write({HELD: 100.0}, FRI, settled=True)
    world.quotes = {"NSE:HELD": 111.0, "NSE:OTHER": 50.0}
    world.now = at(SAT, 5)
    await pc.capture("NSE", FRI)
    assert (await world.price("HELD"), await world.price("OTHER")) == (100.0, 50.0)
    assert world.asked == [["NSE:OTHER"]]


async def test_a_failed_fetch_raises_and_stores_nothing(world):
    await world.watch(HELD)
    world.fail = True
    with pytest.raises(pc.FetchFailed):
        await pc.capture("NSE", FRI)
    assert await world.price("HELD") is None


async def test_no_price_in_the_answer_is_not_a_failure(world):
    await world.watch(HELD)
    await pc.capture("NSE", FRI)
    assert await world.price("HELD") is None


async def test_a_fetch_that_crosses_0800_writes_nothing(world):
    await world.watch(HELD)
    world.quotes = {"NSE:HELD": 100.0}
    world.now = at(MON, 7, 59)
    world.on_quote = lambda: setattr(world, "now", at(MON, 8, 0))
    await pc.capture("NSE", FRI)
    assert await world.price("HELD") is None


async def test_the_settled_run_overwrites_from_close_plus_15(world):
    await world.watch(HELD)
    world.quotes = {"NSE:HELD": 100.0}
    world.now = at(FRI, 15, 31)
    await pc.capture("NSE", FRI)
    world.quotes = {"NSE:HELD": 101.0}
    world.now = at(FRI, 15, 45)
    await pc.capture("NSE", FRI, refetch=True)
    assert await world.price("HELD") == 101.0


# -- the held book ---------------------------------------------------------------
async def test_late_fill_writes_only_a_missing_ltp(world):
    await world.book("GOLDFUT", exchange="MCX", ltp=None)
    await world.book("CLOSEDOUT", exchange="MCX", ltp=None, qty=0)
    await world.book("KEPT", exchange="MCX", ltp=70)
    world.quotes = {"MCX:GOLDFUT": 80.0, "MCX:KEPT": 81.0, "MCX:CLOSEDOUT": 82.0}
    world.now = at(SAT, 5)
    await pc.capture("MCX", FRI)
    await pc.fill_book_ltp("MCX", FRI)
    assert (await world.sql("SELECT ltp FROM daily_book WHERE symbol='CLOSEDOUT'"))[0][0] is None
    rows = await world.sql("SELECT symbol, ltp, qty, total_pnl, captured_at FROM daily_book "
                           "WHERE qty <> 0 ORDER BY symbol")
    assert [(r[0], float(r[1]), r[2], float(r[3])) for r in rows] == [
        ("GOLDFUT", 80.0, 5, 11.0), ("KEPT", 70.0, 5, 11.0)]
    assert str(rows[0][4]).startswith("2026-12-18 15:45")   # batch stamp untouched


@pytest.mark.parametrize("now", [at(FRI, 23, 44), at(SAT, 8, 0), at(SUN, 12)])
async def test_the_book_is_not_filled_outside_the_old_recovery_window(world, now):
    """A later price stays in `price_snapshot`; it is not made a held previous close."""
    await world.book("GOLDFUT", exchange="MCX", ltp=None)
    world.quotes = {"MCX:GOLDFUT": 80.0}
    world.now = now
    await pc.capture("MCX", FRI)
    await pc.fill_book_ltp("MCX", FRI)
    assert (await world.sql("SELECT ltp FROM daily_book"))[0][0] is None


async def test_the_close_run_alone_never_touches_the_book(world):
    await world.book("HELD", ltp=None)
    world.quotes = {"NSE:HELD": 100.0}
    await pc.capture("NSE", FRI)
    assert (await world.sql("SELECT ltp FROM daily_book"))[0][0] is None


@pytest.mark.parametrize("now,writes", [
    (at(FRI, 15, 44), 0), (at(FRI, 23, 50), 1), (at(SUN, 12), 1), (at(MON, 8), 0),
])
async def test_whole_book_only_for_an_account_with_no_rows(world, monkeypatch, now, writes):
    from backend.api.helpers import exchange_clock
    monkeypatch.setattr(exchange_clock, "is_exchange_open", lambda _e: False)
    world.accounts = ["A1", "A2"]
    await world.book("HELD", account="A1")
    world.now = now
    # MCX closes at 23:30: use the NSE session while no later session has completed
    if now == at(FRI, 23, 50):
        world.hours = {("MCX", FRI): (at(FRI, 9).time(), at(FRI, 23, 30).time())}
    await pc.complete_held_book("NSE", FRI)
    assert len(world.book_writes) == writes
    if writes:
        assert world.book_writes[0] == {"target_date": FRI, "market_open": False,
                                        "accounts": ["A2"]}


async def test_no_whole_book_write_after_a_later_session(world, monkeypatch):
    world.holidays = {("NSE", MON)}
    world.now = at(TUE, 5, 30)                 # MCX traded Monday evening
    await pc.complete_held_book("NSE", FRI)
    assert world.book_writes == []


# -- the set and the tasks -------------------------------------------------------
async def test_the_set_holds_held_watched_and_roots(world, monkeypatch):
    from backend.api.algo import derivatives
    monkeypatch.setattr(derivatives, "parse_tradingsymbol",
                        lambda s: {"underlying": "NIFTY"} if s.startswith("NIFTY2") else None)
    await world.watch(("NSE", "WATCHED"))
    await world.book("NIFTY26DECFUT", exchange="NFO", ltp=1)
    assert await pc.session_symbols("NSE", FRI) == {("NSE", "WATCHED"), ("NSE", "NIFTY 50")}
    assert await pc.session_symbols("NFO", FRI) == {("NFO", "NIFTY26DECFUT")}


async def test_price_tasks_are_declared_on_their_stages():
    import backend.api.algo.market_cycle_close  # noqa: F401
    CYCLE.finalize()
    for m, stage in (("nse", "1530-nse-close"), ("nfo", "1545-nfo-close"), ("cds", "1700-cds-close"),
                     ("mcx", "2330-mcx-close")):
        for kind in ("close", "settle"):
            task = CYCLE.tasks[f"price_{kind}_{m}"]
            assert (task.stage, task.catchup.name) == (stage, "always")
    assert CYCLE.tasks["price_fill"].until(FRI) == at(SAT, 8)
    assert list(CYCLE.stages) == ["0530-all-start", "0800-all-open", "1530-nse-close", "1545-nfo-close",
                                  "1700-cds-close",
                                  "2330-mcx-close", "0200-all-maint"]


async def test_retention_drops_only_sessions_older_than_30_days(world):
    from datetime import date, timedelta
    old, new = date.today() - timedelta(days=31), date.today() - timedelta(days=29)
    await store.ensure({HELD}, old)
    await store.ensure({HELD}, new)
    async with world.factory() as s:
        assert await store.purge(s) == 1
        await s.commit()
    assert await store.stored_set(new, ("NSE",)) == {HELD}


async def test_missing_winners_losers_are_fetched_for_the_session(world, monkeypatch):
    """Priced symbols are stored first; then the run fails so it is retried."""
    from unittest.mock import AsyncMock
    from backend.api.routes import watchlist
    monkeypatch.setattr(pc, "movers_row_of", world.real_movers_row)
    force = AsyncMock(return_value=0)
    monkeypatch.setattr(watchlist, "_force_movers_snapshot", force)
    await world.watch(HELD)
    world.quotes = {"NSE:HELD": 100.0}
    with pytest.raises(pc.FetchFailed):
        await pc.capture("NSE", FRI)
    force.assert_awaited_once_with("2026-12-18")
    assert await world.price("HELD") == 100.0


async def test_the_winners_losers_of_the_session_join_the_set(world, monkeypatch):
    from backend.api.models import MoversSnapshot
    monkeypatch.setattr(pc, "movers_row_of", world.real_movers_row)
    async with world.factory() as s:
        s.add(MoversSnapshot(date=FRI, payload_json='[{"tradingsymbol": "INFY"}]',
                             captured_at=at(FRI, 15, 30)))
        await s.commit()
    world.quotes = {"NSE:INFY": 1500.0}
    await pc.capture("NSE", FRI)
    assert await world.price("INFY") == 1500.0


async def test_the_sparkline_universe_includes_the_stored_close_set(world, monkeypatch):
    from unittest.mock import AsyncMock
    from backend.api.algo import daily_snapshot
    monkeypatch.setattr(daily_snapshot, "async_session", world.factory)
    monkeypatch.setattr(store, "recent_symbols", AsyncMock(return_value={("INFY", "NSE")}))
    assert ("INFY", "NSE") in await daily_snapshot._sparkline_universe_symbols()
    await world.watch(("NSE", "ZZZ"))       # the cap keeps the watched name first
    assert await daily_snapshot._sparkline_universe_symbols(cap=1) == [("ZZZ", "NSE")]
