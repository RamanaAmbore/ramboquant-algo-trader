"""#141 review: a late run repairs the held book (quantity and P&L, not only price), the
book fill never overwrites, winter MCX restarts keep the previous day's session, retries
stay narrow. The broker is a stand-in; store, capture and `snapshot_daily_book` are real."""
from __future__ import annotations

from datetime import date, datetime, time
from types import SimpleNamespace

import pytest

from backend.api.algo import daily_snapshot
from backend.api.algo import market_cycle_close as mc
from backend.api.algo import price_capture as pc
from backend.api.algo import price_session as ps
from backend.api.persistence import price_snapshot_store as store
from backend.shared import exchanges as registry_exchanges
from backend.tests.price_snapshot_world import (  # noqa: F401
    FRI, MON, SAT, SUN, THU, TUE, at, world)

pytestmark = pytest.mark.asyncio

_REAL_SNAPSHOT = daily_snapshot.snapshot_daily_book
CRUDE, NEW, CLOSED_OUT = "CRUDEOILM26DECFUT", "SILVERMIC26FEBFUT", "GOLDPETAL26DECFUT"


def _pos(symbol, qty, ltp, pnl, close):
    return {"tradingsymbol": symbol, "exchange": "MCX", "quantity": qty, "last_price": ltp,
            "pnl": pnl, "unrealised": pnl, "realised": 0, "close_price": close, "average_price": close - 10,
            "overnight_quantity": qty, "multiplier": 1, "product": "NRML"}


class _Broker:
    def __init__(self, account, book):
        self.account, self.book = account, book

    def positions(self):
        return {"net": [dict(r) for r in self.book.get("positions", [])]}

    def holdings(self):
        return [dict(r) for r in self.book.get("holdings", [])]

    def trades(self):
        return []

    def margins(self, *a, **k):
        return {}


@pytest.fixture
def real_book(world, monkeypatch):
    """The real `snapshot_daily_book` over the world's tables; `world.live` is what each
    account's broker shows now."""
    from backend.api.helpers import exchange_clock
    from backend.brokers import registry
    world.live = {}
    world.clock_patch = lambda: monkeypatch.setattr(
        daily_snapshot, "timestamp_indian", lambda: world.now)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return world.now.astimezone(tz) if tz else world.now.replace(tzinfo=None)

    monkeypatch.setattr(daily_snapshot, "datetime", Clock)
    monkeypatch.setattr(daily_snapshot, "snapshot_daily_book", _REAL_SNAPSHOT)
    monkeypatch.setattr(daily_snapshot, "async_session", world.factory)
    monkeypatch.setattr(daily_snapshot, "_get_connections",
                        lambda: SimpleNamespace(conn={a: 1 for a in world.live}))
    monkeypatch.setattr(registry, "all_brokers",
                        lambda: [_Broker(a, b) for a, b in world.live.items()])
    monkeypatch.setattr(exchange_clock, "is_exchange_open", lambda _e: False)
    world.clock_patch()
    return world


async def _rows(world, account="A1"):
    found = await world.sql(
        "SELECT symbol, qty, ltp, total_pnl FROM daily_book "
        "WHERE account=:a AND kind='positions' AND date=:d ORDER BY symbol", a=account, d=FRI)
    return {r[0]: (r[1], None if r[2] is None else float(r[2]),
                   None if r[3] is None else float(r[3])) for r in found}


async def _afternoon_book(world):
    """What the 15:45 write left: MCX still open, so no price and no P&L."""
    await world.book(CRUDE, exchange="MCX", qty=2)
    await world.book(CLOSED_OUT, exchange="MCX", qty=4)
    world.hours = {("MCX", FRI): (time(9), time(23, 55))}
    world.live = {"A1": {"positions": [
        _pos(CRUDE, 3, 6100, 400, 5900), _pos(NEW, 1, 90000, 200, 89000),
        _pos(CLOSED_OUT, 0, 7000, 75, 6900)]}}
    world.quotes = {f"MCX:{CRUDE}": 6100, f"MCX:{NEW}": 90000, f"MCX:{CLOSED_OUT}": 7000}


# -- item 1: quantity and P&L -----------------------------------------------------
async def test_down_across_the_mcx_close_a_restart_repairs_quantity_and_pnl(real_book):
    world = real_book
    await _afternoon_book(world)
    world.now = at(SAT, 1)
    await mc.price_fill(SimpleNamespace(cycle_date=FRI))
    rows = await _rows(world)
    assert rows[CRUDE] == (3, 6100.0, 400.0)
    assert rows[NEW][:2] == (1, 90000.0)
    assert rows[CLOSED_OUT][0] == 0
    assert await world.price(NEW) == 90000.0          # the new contract joins the price set


async def test_a_failed_quote_does_not_stop_the_book_repair(real_book):
    world = real_book
    await _afternoon_book(world)
    world.now, world.fail = at(SAT, 1), True
    with pytest.raises(pc.FetchFailed):
        await mc.price_fill(SimpleNamespace(cycle_date=FRI))
    assert (await _rows(world))[CRUDE][0] == 3


@pytest.mark.parametrize("now,writes", [
    (at(SAT, 1), [["A1"]]), (at(SAT, 7, 59), [["A1"]]),
    (at(SAT, 8), []), (at(SUN, 12), []),
])
async def test_existing_rows_are_rewritten_only_before_0800(world, monkeypatch, now, writes):
    from backend.api.helpers import exchange_clock
    monkeypatch.setattr(exchange_clock, "is_exchange_open", lambda _e: False)
    await world.book(CRUDE, exchange="MCX")
    world.now = now
    await pc.complete_held_book("MCX", FRI)
    assert [w["accounts"] for w in world.book_writes] == writes


@pytest.mark.parametrize("kinds,stale", [
    ({"positions": 23, "holdings": 23}, False),
    ({"positions_empty": 23}, False),
    ({"positions": 23, "holdings": 15}, False),     # written after the NSE close
    ({"positions": 23, "holdings": 14}, True),      # holdings older than the NSE close
    ({"positions": 15, "holdings": 23}, True),      # positions fetch failed at the close
    ({"holdings": 23}, True),                       # positions never confirmed
])
async def test_an_account_is_current_only_when_every_kind_was_written_after_the_close(
        world, monkeypatch, kinds, stale):
    from backend.api.helpers import exchange_clock
    monkeypatch.setattr(exchange_clock, "is_exchange_open", lambda _e: False)
    for kind, hour in kinds.items():
        await world.book(f"S{kind}", kind=kind, captured=at(FRI, hour, 45))
    world.now = at(SAT, 1)
    await pc.complete_held_book("MCX", FRI)
    assert bool(world.book_writes) is stale


async def test_existing_rows_are_not_rewritten_while_a_market_trades(world, monkeypatch):
    from backend.api.helpers import exchange_clock
    monkeypatch.setattr(exchange_clock, "is_exchange_open", lambda e: e == "MCX")
    await world.book("HELD", captured=at(FRI, 15))
    world.now = at(FRI, 18)
    await pc.complete_held_book("NSE", FRI)
    assert world.book_writes == []


# -- item 2: the book fill -----------------------------------------------------------
@pytest.mark.parametrize("kind", ["positions", "holdings"])
@pytest.mark.parametrize("ltp,after", [(None, 80.0), (0, 80.0), (70, 70.0), (99.5, 99.5)])
async def test_fill_writes_a_missing_price_and_never_replaces_one(world, kind, ltp, after):
    await world.book("HELD", ltp=ltp, kind=kind)
    await store.ensure({("NSE", "HELD")}, FRI)
    await store.write({("NSE", "HELD"): 80.0}, FRI, settled=True)
    world.now = at(SAT, 5)
    await pc.fill_book_ltp("NSE", FRI)
    rows = await world.sql("SELECT ltp, qty, total_pnl FROM daily_book")
    assert [(float(r[0]), r[1], float(r[2])) for r in rows] == [(after, 5, 11.0)]


@pytest.mark.parametrize("session,now,filled", [
    (FRI, at(SAT, 7, 59), True), (FRI, at(SAT, 8), False), (FRI, at(SAT, 8, 1), False),
    (MON, at(TUE, 7, 59), True), (MON, at(TUE, 8), False),
])
async def test_fill_refuses_from_0800(world, session, now, filled):
    await world.book("HELD", session=session, ltp=None)
    await store.ensure({("NSE", "HELD")}, session)
    await store.write({("NSE", "HELD"): 80.0}, session, settled=True)
    world.now = now
    await pc.fill_book_ltp("NSE", session)
    assert ((await world.sql("SELECT ltp FROM daily_book"))[0][0] is not None) is filled


# -- item 4: winter MCX, through the real cycle engine ---------------------------
def _engine(world, monkeypatch):
    from backend.api.algo import market_cycle_calendar as cal
    from backend.api.algo.market_cycle_stages import CYCLE
    from backend.api.helpers import exchange_clock
    from backend.tests.market_cycle_helpers import make_engine

    async def nothing(*a):
        return None
    monkeypatch.setattr(cal, "refresh_schedule", nothing)
    monkeypatch.setattr(mc, "_sparkline", nothing)
    monkeypatch.setattr(exchange_clock, "is_exchange_open", lambda _e: False)
    CYCLE.finalize()
    prices = [t for t in CYCLE.ordered() if t.key.startswith("price_")]
    # on the instance dict, so undo removes it (setattr would leave a bound method behind)
    monkeypatch.setitem(CYCLE.__dict__, "ordered", lambda: prices)
    return make_engine(CYCLE)


@pytest.mark.parametrize("session,next_day", [(THU, FRI), (FRI, SAT)])
@pytest.mark.parametrize("h,m,settled", [(0, 5, False), (2, 30, True), (7, 59, True)])
async def test_winter_mcx_restart_after_midnight_stores_the_previous_session(
        world, monkeypatch, session, next_day, h, m, settled):
    from backend.tests.market_cycle_helpers import tick
    eng = _engine(world, monkeypatch)
    world.hours = {("MCX", d): (time(9), time(23, 55)) for d in (THU, FRI)}
    await world.book(CRUDE, exchange="MCX", session=session, captured=at(session, 15, 45))
    world.quotes = {f"MCX:{CRUDE}": 6100}
    world.now = at(next_day, h, m)
    await tick(eng, world.now, boot=True, passes=3)
    rows = await world.sql("SELECT session_date, price, settled FROM price_snapshot "
                           "WHERE symbol=:s", s=CRUDE)
    assert [(str(r[0]), float(r[1]), bool(r[2])) for r in rows] == [
        (session.isoformat(), 6100.0, settled)]
    assert eng.store.rows[(session, "price_close_mcx")].status == "done"
    settle = eng.store.rows[(session, "price_settle_mcx")]
    assert settle.status == ("done" if settled else "pending")
    assert settle.trigger_at == at(next_day, 0, 10)
    assert {w["target_date"] for w in world.book_writes} <= {session}
    if settled:
        assert world.book_writes


# -- item 6: families, batches, retries -----------------------------------------------
@pytest.mark.parametrize("exchange,market", [
    ("NSE", "NSE"), ("BSE", "NSE"), ("NFO", "NFO"), ("BFO", "NFO"),
    ("CDS", "CDS"), ("BCD", "CDS"), ("MCX", "MCX"), ("NCO", "MCX"),
])
async def test_every_exchange_maps_to_its_family(exchange, market):
    assert ps.market_of(exchange) == market
    assert exchange in ps.exchanges_of(market)


async def test_the_parametrized_list_is_the_whole_registry():
    assert sorted(c for m in ps.MARKETS for c in ps.exchanges_of(m)) == sorted(
        registry_exchanges.EXCHANGES)


async def test_quotes_are_batched_at_500_and_answered_batches_are_kept(world):
    await store.ensure({("NSE", f"S{n:04d}") for n in range(1100)}, FRI)
    world.quotes = {f"NSE:S{n:04d}": 10 for n in range(1100)}

    def break_on_third():
        world.fail = len(world.asked) == 3
    world.on_quote = break_on_third
    with pytest.raises(pc.FetchFailed):
        await pc.capture("NSE", FRI)
    assert [len(a) for a in world.asked] == [500, 500, 100]
    assert len(await store.stored_set(FRI, ("NSE",), unpriced_only=True)) == 100


async def test_one_unpriceable_symbol_the_broker_leaves_out_is_not_a_failure(world, monkeypatch):
    from backend.brokers import registry
    asked = []

    def quote(keys):
        asked.append(list(keys))
        return {k: {"last_price": 10} for k in keys if k != "NSE:DEAD"}
    monkeypatch.setattr(registry, "get_market_data_broker",
                        lambda: SimpleNamespace(quote=quote))
    await world.watch(("NSE", "LIVE"), ("NSE", "DEAD"))
    await pc.capture("NSE", FRI)
    for refetch in (False, True, False):
        await pc.capture("NSE", FRI, refetch=refetch)
    assert asked[0] == ["NSE:DEAD", "NSE:LIVE"]
    assert all(a == ["NSE:DEAD"] for a in asked[2:]), asked


async def test_a_settle_retry_asks_only_for_what_is_not_final(world):
    await world.watch(("NSE", "A"), ("NSE", "B"))
    world.quotes = {"NSE:A": 10, "NSE:B": 0}
    world.now = at(FRI, 15, 45)
    await pc.capture("NSE", FRI, refetch=True)
    await pc.capture("NSE", FRI, refetch=True)
    assert world.asked == [["NSE:A", "NSE:B"], ["NSE:B"]]


async def test_an_unknown_calendar_fails_the_run_so_it_is_retried(world, monkeypatch):
    from backend.api.algo import market_cycle_calendar as cal
    from backend.api.algo.market_cycle_types import UNKNOWN

    async def unknown(d, market):
        return UNKNOWN
    monkeypatch.setattr(cal, "market_day", unknown)
    with pytest.raises(pc.FetchFailed):
        await pc.capture("NSE", FRI)
    with pytest.raises(pc.FetchFailed):
        await mc.price_fill(SimpleNamespace(cycle_date=FRI))


# -- replaces the deleted startup-snapshot and SessionGuard tests --------------------------
@pytest.fixture
def closed(monkeypatch):
    from backend.api.helpers import exchange_clock
    monkeypatch.setattr(exchange_clock, "is_exchange_open", lambda _e: False)


def _winter(world):
    world.hours = {("MCX", d): (time(9), time(23, 55)) for d in (THU, FRI)}


async def _restart(world, now):
    world.now = now
    await mc.price_fill(SimpleNamespace(cycle_date=now.date()))
    return [w["target_date"] for w in world.book_writes]


async def _written(world, session, hour, minute=45):
    await world.book("INFY", kind="holdings", session=session, ltp=1,
                     captured=at(session, 15, 45))
    await world.book(CRUDE, exchange="MCX", session=session, ltp=1,
                     captured=at(session, hour, minute))


@pytest.mark.parametrize("now", [at(SAT, 0, 30), at(SAT, 6, 41)])
async def test_a_complete_book_is_left_alone_on_restart(world, closed, now):
    """2026-11-05 incident: holdings at 15:45, MCX positions after the close."""
    await _written(world, FRI, 23)
    assert await _restart(world, now) == []


@pytest.mark.parametrize("now,writes", [
    (at(FRI, 10), False), (at(FRI, 14), False),       # same day, before the close
    (at(SAT, 0, 5), False), (at(SAT, 0, 10), True),   # winter close+15 is 00:10
    (at(SAT, 1, 59), True), (at(SAT, 2), True), (at(SAT, 7, 59), True),
    (at(SAT, 8), False), (at(SAT, 10), False),
])
async def test_the_mcx_repair_window_in_winter(world, closed, now, writes):
    _winter(world)
    await _written(world, FRI, 15)
    world.now = now
    await pc.complete_held_book("MCX", FRI)
    assert bool(world.book_writes) is writes


@pytest.mark.parametrize("now", [at(MON, 0, 30), at(MON, 7, 59)])
async def test_after_a_non_trading_day_friday_rows_are_not_rewritten(world, closed, now):
    await _written(world, FRI, 15)
    assert await _restart(world, now) == []


async def test_after_a_holiday_the_earlier_session_is_not_rewritten(world, closed):
    world.holidays = {("NSE", MON), ("CDS", MON)}

    async def all_closed(d, market):
        from backend.api.algo.market_cycle_types import CLOSED, OPEN
        return CLOSED if d.weekday() >= 5 or d == MON else OPEN
    from backend.api.algo import market_cycle_calendar as cal
    cal.market_day = all_closed                       # already patched by `world`
    await _written(world, FRI, 15)
    assert await _restart(world, at(TUE, 0, 30)) == []


async def test_nothing_is_written_while_only_currency_trades(world, monkeypatch):
    from backend.api.helpers import exchange_clock
    monkeypatch.setattr(exchange_clock, "is_exchange_open", lambda e: e == "CDS")
    await world.book("HELD", captured=at(FRI, 14))
    world.now = at(FRI, 16)
    await pc.complete_held_book("NSE", FRI)
    assert world.book_writes == []


@pytest.mark.parametrize("errors", [[], ["A1 positions fetch failed"]])
async def test_an_account_error_makes_the_run_retry(world, closed, monkeypatch, errors):
    async def snapshot(**kw):
        return {"errors": errors}
    monkeypatch.setattr(daily_snapshot, "snapshot_daily_book", snapshot)
    await _written(world, FRI, 15)
    world.now = at(SAT, 1)
    if errors:
        with pytest.raises(pc.FetchFailed):
            await pc.complete_held_book("MCX", FRI)
    else:
        await pc.complete_held_book("MCX", FRI)


async def test_an_unloaded_calendar_writes_no_book(world, closed, monkeypatch):
    from backend.api.algo import market_cycle_calendar as cal
    from backend.api.algo.market_cycle_types import UNKNOWN

    async def unknown(d, market):
        return UNKNOWN
    monkeypatch.setattr(cal, "market_day", unknown)
    await _written(world, FRI, 15)
    world.now = at(SAT, 1)
    await pc.complete_held_book("MCX", FRI)
    assert world.book_writes == []


async def test_the_repair_keeps_a_settled_row(real_book):
    world = real_book
    await world.book(CRUDE, exchange="MCX", qty=2, ltp=6000)
    await world.sql("UPDATE daily_book SET payload_json=:p",
                    p='{"snapshot_extras": {"settled": true}}')
    world.live = {"A1": {"positions": [_pos(CRUDE, 2, 6500, 999, 5900)]}}
    world.now = at(SAT, 1)
    await pc.complete_held_book("MCX", FRI)
    assert (await _rows(world))[CRUDE] == (2, 6000.0, 11.0)


async def test_an_empty_answer_to_the_settled_run_is_a_failure(world):
    await world.watch(("NSE", "HELD"))
    world.quotes = {"NSE:HELD": 100.0}
    world.now = at(FRI, 15, 31)
    await pc.capture("NSE", FRI)
    from backend.brokers import registry
    broker = registry.get_market_data_broker()
    answer, broker.quote = broker.quote, lambda keys: {}
    world.now = at(FRI, 15, 45)
    with pytest.raises(pc.FetchFailed):
        await pc.capture("NSE", FRI, refetch=True)
    rows = await world.sql("SELECT price, settled FROM price_snapshot")
    assert [(float(r[0]), bool(r[1])) for r in rows] == [(100.0, False)]
    broker.quote, world.quotes = answer, {"NSE:HELD": 101.0}
    await pc.capture("NSE", FRI, refetch=True)
    assert await world.price("HELD") == 101.0
