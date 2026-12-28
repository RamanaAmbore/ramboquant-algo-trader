"""#141 with the #140 hours: equity F&O (NFO, BFO) closes 15:45, cash 15:30. F&O prices are
neither captured nor final before that, and no book is written while any market is open.
The calendar, the exchange clock and the cycle engine are real; broker and book are stand-ins."""
from __future__ import annotations

from datetime import time
from types import SimpleNamespace

import pytest

from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_close as mc
from backend.api.algo import price_capture as pc
from backend.api.algo import price_session as ps
from backend.api.helpers import exchange_clock as ec
from backend.api.helpers import exchange_clock_holidays as ech
from backend.api.helpers import price_for
from backend.api.routes import quote
from backend.brokers import broker_apis as ba
from backend.shared.helpers import date_time_utils as dtu
from backend.tests.market_cycle_helpers import make_engine, tick
from backend.tests.price_snapshot_world import FRI, at, world  # noqa: F401

pytestmark = pytest.mark.asyncio

_REAL_DAY, _REAL_HOURS = cal.market_day, cal.hours      # before `world` stubs them
INDEX_EXPIRING = "NIFTY26DEC24000CE"
FUT, BSE_FUT = "RELIANCE26DECFUT", "SENSEX26DECFUT"
PRICES = {"NSE:INFY": 100.0, f"NFO:{FUT}": 200.0, f"NFO:{INDEX_EXPIRING}": 5.0,
          f"BFO:{BSE_FUT}": 300.0}


def _row(gate, exchanges, open_time, close_time, day=None, **kw):
    fields = dict(gate=gate, exchanges=exchanges, date=day, weekdays=[0, 1, 2, 3, 4],
                  session_name="regular", is_open=open_time is not None, open_time=open_time,
                  close_time=close_time, source="operator", reason=None, snapshot_time=None,
                  snapshot_reset_time=time(8, 0))
    return SimpleNamespace(**{**fields, **kw})


DEFAULTS = [_row("NON-MCX", ["NSE", "BSE", "NFO", "BFO", "CDS"], time(8), time(15, 30)),
            _row("MCX", ["MCX", "NCO"], time(8), time(23, 30)),
            _row("CURRENCY", ["CDS", "BCD"], time(9), time(17))]
OTHERS_SHUT = [_row("MCX", ["MCX", "NCO"], None, None, FRI),
               _row("CURRENCY", ["CDS", "BCD"], None, None, FRI)]


@pytest.fixture
async def fo(world, monkeypatch):
    async def none(*a):
        return []
    monkeypatch.setattr(cal, "market_day", _REAL_DAY)
    monkeypatch.setattr(cal, "hours", _REAL_HOURS)
    monkeypatch.setattr(cal, "refresh_schedule", none)
    monkeypatch.setattr(mc, "_sparkline", none)
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + OTHERS_SHUT)
    monkeypatch.setattr(ec, "_now_ist", lambda: world.now)
    monkeypatch.setattr(ech, "_HOLIDAYS", {"NSE": frozenset(), "MCX_FULL": frozenset()})
    monkeypatch.setattr(ba, "_read_special_sessions_async", none)
    monkeypatch.setattr(ba, "fetch_special_sessions", lambda *a: [])
    monkeypatch.setattr(ba, "fetch_holidays", lambda *a: set())
    monkeypatch.setattr(dtu, "timestamp_indian", lambda: world.now)
    monkeypatch.setattr(price_for, "clock", lambda: world.now)
    price_for._phases.clear()
    dtu.clear_close_time_cache()
    world.quotes = dict(PRICES)
    await world.watch(*(tuple(k.split(":")) for k in PRICES))
    await world.book("INFY", captured=at(FRI, 15, 40), ltp=1)
    yield world
    price_for._phases.clear()
    dtu.clear_close_time_cache()


def _engine(monkeypatch, store=None):
    from backend.api.algo.market_cycle_stages import CYCLE
    CYCLE.finalize()
    if "ordered" not in CYCLE.__dict__:
        prices = [t for t in CYCLE.ordered() if t.key.startswith("price_")]
        monkeypatch.setitem(CYCLE.__dict__, "ordered", lambda: prices)
    return make_engine(CYCLE, store=store)


async def _stored(world):
    rows = await world.sql("SELECT exchange, price, settled FROM price_snapshot "
                           "WHERE session_date=:d AND price IS NOT NULL", d=FRI)
    return {(e, float(p), bool(s)) for e, p, s in rows}


CASH = lambda settled: {("NSE", 100.0, settled)}
FNO = lambda settled: {("NFO", 200.0, settled), ("NFO", 5.0, settled), ("BFO", 300.0, settled)}
WINDOWS = [((15, 35), CASH(False), False),
           ((15, 46), CASH(True) | FNO(False), True),
           ((16, 1), CASH(True) | FNO(True), True)]


@pytest.mark.parametrize("hm,stored,book", WINDOWS)
async def test_a_restart_in_each_window(fo, monkeypatch, hm, stored, book):
    fo.now = at(FRI, *hm)
    await tick(_engine(monkeypatch), fo.now, boot=True, passes=3)
    assert await _stored(fo) == stored
    assert bool(fo.book_writes) is book
    assert all(w["market_open"] is False for w in fo.book_writes)


async def test_the_running_engine_through_the_three_windows(fo, monkeypatch):
    fo.now = at(FRI, 15, 0)
    eng = _engine(monkeypatch)
    await tick(eng, fo.now, boot=True, passes=3)
    for hm, stored, book in WINDOWS:
        fo.now = at(FRI, *hm)
        await tick(eng, fo.now, passes=3)
        assert await _stored(fo) == stored, hm
        assert bool(fo.book_writes) is book, hm


async def test_restarts_over_the_same_run_records(fo, monkeypatch):
    store = None
    for hm, stored, _ in WINDOWS:
        fo.now = at(FRI, *hm)
        eng = _engine(monkeypatch, store)
        await tick(eng, fo.now, boot=True, passes=3)
        store = eng.store
        assert await _stored(fo) == stored, hm


@pytest.mark.parametrize("hm", [(15, 35), (15, 46), (16, 1)])
async def test_no_book_write_while_another_market_trades(fo, monkeypatch, hm):
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS)         # currency and MCX open
    fo.accounts = ["A1", "A2"]                          # A2 has no rows at all
    fo.now = at(FRI, *hm)
    await tick(_engine(monkeypatch), fo.now, boot=True, passes=3)
    assert fo.book_writes == []


async def test_the_missing_account_is_written_by_the_last_close(fo, monkeypatch):
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS)
    fo.accounts = ["A1", "A2"]
    fo.now = at(FRI, 23, 46)
    await tick(_engine(monkeypatch), fo.now, boot=True, passes=3)
    assert fo.book_writes and "A2" in fo.book_writes[0]["accounts"]


async def test_the_fo_close_is_kept_on_a_pinned_day(fo, monkeypatch):
    pin = _row("NON-MCX", ["NSE", "BSE", "NFO", "BFO"], time(8), time(15, 30), FRI,
               source="system", reason="pinned: probe")
    monkeypatch.setattr(ec, "_CACHE", DEFAULTS + OTHERS_SHUT + [pin])
    assert ps.close_at("NFO", FRI) == at(FRI, 15, 45)
    assert ps.close_at("NSE", FRI) == at(FRI, 15, 30)
    fo.now = at(FRI, 15, 35)
    assert await pc.capture("NFO", FRI) == 0 and await _stored(fo) == set()


async def test_fo_ticks_and_quotes_stay_live_until_the_fo_close(fo):
    fo.now = at(FRI, 15, 35)
    assert await price_for.ticks_closed("NSE") is True
    for code in ("NFO", "BFO"):
        assert await price_for.ticks_closed(code) is False
        assert quote._is_exchange_segment_closed(code) is False
    assert quote._is_exchange_segment_closed("NSE") is True
    fo.now = at(FRI, 15, 46)
    for code in ("NFO", "BFO"):
        assert await price_for.ticks_closed(code) is True
        assert quote._is_exchange_segment_closed(code) is True


@pytest.mark.parametrize("hm,kind", [((8, 30), "flat"), ((9, 5), "indicative"), ((9, 20), "open")])
async def test_the_morning_rules_are_the_cash_ones(fo, hm, kind):
    for market in ("NSE", "NFO"):
        assert (await price_for.phase(market, at(FRI, *hm))).kind == kind


@pytest.mark.parametrize("now,given_up", [((15, 50), False), ((16, 1), True)])
async def test_a_recorded_fo_close_without_its_settled_run(fo, monkeypatch, now, given_up):
    """Known gap G5, F&O as cash: the process dies between `nfo:close` and close+15. Back
    before 16:00 the lifecycle still fires the settled pass; later it never does."""
    from backend.api import database
    from backend.api.algo import market_lifecycle as ml

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, _stmt):
            return SimpleNamespace(all=lambda: [("nfo", "close", at(FRI, 15, 45))])

    fo.now = at(FRI, *now)
    monkeypatch.setattr(database, "async_session", lambda: Session())
    monkeypatch.setattr(ml, "timestamp_indian", lambda: fo.now)
    monkeypatch.setattr(ml, "_settled_offset_minutes", lambda: 15)
    lifecycle = ml.market_lifecycle                     # one instance per process
    for name, value in (("_hydrated", False), ("_settled_fired", {}), ("_last_close_at", {}),
                        ("_open_state", {}), ("_replay_close", set())):
        monkeypatch.setattr(lifecycle, name, value)
    await lifecycle._hydrate_from_audit()
    assert bool(lifecycle._settled_fired.get("nfo")) is given_up
