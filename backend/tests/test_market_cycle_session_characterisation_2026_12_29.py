"""S7 (#134): when the ticker connects, the instrument dumps download and the sparklines warm.
Written and first run against the legacy schedulers (SessionGuard, the 30 s tick and the
sleep-until loops); only the adapters (the fixtures' patches and the `*Server` classes)
changed when the market cycle took over."""
from __future__ import annotations

import asyncio
import copy
from contextlib import ExitStack
from datetime import date, datetime, time as dtime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.background_tasks import data_refresh as dr
from backend.api.background_tasks import market_status as ms
from backend.api.background_tasks import session_cycle as sc
from backend.api.background_tasks import warm_tasks as wt
from backend.shared.helpers import date_time_utils as dtu
from backend.tests.market_cycle_helpers import Clock, MemoryStore, make_engine, tick

pytestmark = pytest.mark.asyncio

IST = ZoneInfo("Asia/Kolkata")
MON, TUE, SAT = date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 26)
_REAL_SLEEP = asyncio.sleep


def at(day, h, m=0):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


def every_minute(start, end):
    while start <= end:
        yield start
        start += timedelta(minutes=1)


def process(*keys):
    """The declared cycle reduced to `keys`."""
    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {k: cycle.tasks[k] for k in keys}
    return cycle


@pytest.fixture(autouse=True)
def no_engine_alert():
    """None of these schedules raises a CRITICAL."""
    raised: list = []
    with patch.object(mc.mlog, "alert", lambda row, **k: raised.append((row.task, k))):
        yield
    assert raised == []


class Server:
    keys: tuple = ()

    def __init__(self, world):
        self.world, self.booted = world, False
        # one run table per world: a new server is a restart over the same rows
        self.engine = make_engine(process(*self.keys), clock=Clock(), store=world.store)

    async def drive(self, now):
        self.world.clock.now = now
        boot, self.booted = not self.booted, True
        await tick(self.engine, now, boot=boot, passes=2)


class _Stop(BaseException):
    pass


class VirtualTime:
    """`asyncio.sleep` moves this clock; a sleep past `end` ends the loop under test."""

    def __init__(self, start, end=None):
        self.now, self.end = start, end

    def __call__(self, *_a):
        return self.now

    async def sleep(self, s, *_a, **_k):
        if self.end is not None and self.now + timedelta(seconds=s) > self.end:
            raise _Stop()
        self.now += timedelta(seconds=s)
        await _REAL_SLEEP(0)

    async def run(self, body):
        with patch("asyncio.sleep", self.sleep):
            try:
                await body()
            except _Stop:
                pass


# -- ticker ----------------------------------------------------------------------
class TickerWorld:
    def __init__(self):
        self.clock = VirtualTime(at(MON, 7))
        self.connects: list = []
        self.store = MemoryStore()
        self.verdict = sc._CAL_OPEN

    async def verdict_of(self, _today):
        return self.verdict

    def new_process(self):
        sc._ticker_restart_done_global = None
        sc._TICKER_CALENDAR_STATE = {"date": None, "connected": False, "idle": False,
                                     "reason": "", "checked_at": 0.0}

    def startup_connect(self, now):
        """What `_start_kite_ticker` records when it connects at process start."""
        sc._ticker_calendar_mark(now.date(), connected=True, idle=False, reason="connected",
                                 seed_restart_sentinel=now.time() >= dtime(8, 0))


@pytest.fixture
def ticker():
    w = TickerWorld()
    saved = (sc._ticker_restart_done_global, sc._TICKER_CALENDAR_STATE)
    with ExitStack() as stack:
        for p in (patch.object(sc, "_ticker_calendar_verdict", w.verdict_of),
                  patch.object(sc, "_snapshot_restart_ticker",
                               lambda: w.connects.append(w.clock.now)),
                  patch.object(sc, "_ticker_window_end", lambda _d: dtime(23, 30)),
                  patch.object(sc, "timestamp_indian", w.clock),
                  patch.object(sc._time, "time", lambda: w.clock.now.timestamp()),
                  patch.object(cal, "refresh_schedule", AsyncMock())):
            stack.enter_context(p)
        w.new_process()
        yield w
    sc._ticker_restart_done_global, sc._TICKER_CALENDAR_STATE = saved


class TickerServer(Server):
    """One server process: the market cycle's `ticker_connect` task."""
    keys = ("ticker_connect",)

    def __init__(self, world):
        super().__init__(world)
        world.new_process()

    async def run(self, start, end):
        for now in every_minute(start, end):
            await self.drive(now)


async def test_a_server_up_before_0800_connects_once_at_0800_each_day(ticker):
    server = TickerServer(ticker)
    await server.run(at(MON, 7), at(MON, 9))
    await server.run(at(TUE, 7), at(TUE, 9))
    assert ticker.connects == [at(MON, 8), at(TUE, 8)]


@pytest.mark.parametrize("day", [MON, SAT])
async def test_a_restart_in_the_day_connects_once(ticker, day):
    await TickerServer(ticker).run(at(day, 10), at(day, 11))
    assert ticker.connects == [at(day, 10)]


async def test_every_restart_connects_again(ticker):
    await TickerServer(ticker).run(at(MON, 8), at(MON, 9))
    await TickerServer(ticker).run(at(MON, 9, 30), at(MON, 10))
    assert ticker.connects == [at(MON, 8), at(MON, 9, 30)]


async def test_a_startup_connect_from_0800_is_not_repeated(ticker):
    server = TickerServer(ticker)
    ticker.startup_connect(at(MON, 10))
    await server.run(at(MON, 10), at(MON, 11))
    assert ticker.connects == []


async def test_a_startup_connect_before_0800_is_restarted_at_0800(ticker):
    server = TickerServer(ticker)
    ticker.startup_connect(at(MON, 7))
    await server.run(at(MON, 7), at(MON, 9))
    assert ticker.connects == [at(MON, 8)]


async def test_a_closed_day_connects_nothing_and_shows_idle(ticker):
    ticker.verdict = sc._CAL_CLOSED
    await TickerServer(ticker).run(at(SAT, 7), at(SAT, 12))
    assert ticker.connects == []
    assert sc._TICKER_CALENDAR_STATE["idle"] and not sc.ticker_connected_today()


async def test_a_special_session_added_later_connects_within_five_minutes(ticker):
    ticker.verdict = sc._CAL_CLOSED
    server = TickerServer(ticker)
    await server.run(at(SAT, 8), at(SAT, 11))
    ticker.verdict = sc._CAL_OPEN
    await server.run(at(SAT, 11, 1), at(SAT, 12))
    [connected] = ticker.connects
    assert at(SAT, 11, 1) <= connected <= at(SAT, 11, 6)


async def test_an_unreadable_calendar_connects(ticker):
    ticker.verdict = sc._CAL_UNKNOWN
    await TickerServer(ticker).run(at(SAT, 8), at(SAT, 9))
    assert ticker.connects == [at(SAT, 8)]


@pytest.mark.parametrize("h,m", [(23, 30), (23, 45)])
async def test_a_start_after_the_window_connects_nothing(ticker, h, m):
    await TickerServer(ticker).run(at(MON, h, m), at(MON, 23, 59))
    assert ticker.connects == []


# -- instruments and chain instruments --------------------------------------------
def _dump(day):
    items = [SimpleNamespace(e="NFO"), SimpleNamespace(e="NSE")]
    return SimpleNamespace(cycle_date=day.isoformat(), count=len(items), items=items)


class Dumps:
    def __init__(self):
        self.clock = VirtualTime(at(MON, 7))
        self.full: list = []          # download times
        self.chain: list = []         # chain (re)builds from the warm full cache
        self.file = None              # the persisted dump of `GAP-53`
        self.store = MemoryStore()

    async def run_blocking(self, fn, *a):
        return fn(*a)

    def fetch(self):
        self.full.append(self.clock.now)
        return _dump(self.clock.now.date())

    def load_today(self, *_):
        return self.file if self.file and self.file.cycle_date == self.clock.now.date().isoformat() else None

    def save(self, result):
        self.file = result
        return True

    def expiries(self, items):
        self.chain.append(self.clock.now)
        return {"NIFTY": []}


@pytest.fixture
def dumps():
    from backend.api import cache
    from backend.api.persistence import instruments_file_cache as ifc
    from backend.api.routes import instruments as ri
    w = Dumps()
    saved = dict(cache._store)
    with ExitStack() as stack:
        for p in (patch.object(dr, "_run", w.run_blocking),
                  patch.object(dr, "timestamp_indian", w.clock),
                  patch.object(dtu, "timestamp_indian", w.clock),
                  patch.object(dr._time, "monotonic", lambda: w.clock.now.timestamp()),
                  patch.object(ri, "_fetch_instruments", w.fetch),
                  patch.object(ri, "_fetch_chain_instruments", MagicMock(return_value=None)),
                  patch.object(ri, "_build_expiries_index", w.expiries),
                  patch.object(ri, "InstrumentsResponse", SimpleNamespace),
                  patch.object(ifc, "load_today", w.load_today),
                  patch.object(ifc, "save", w.save),
                  patch.object(ifc, "install_chain", MagicMock()),
                  patch.object(cal, "refresh_schedule", AsyncMock())):
            stack.enter_context(p)
        cache._store.pop("instruments", None)
        cache._store.pop("instruments_chain", None)
        yield w
    cache._store.clear()
    cache._store.update(saved)


class InstrumentServer(Server):
    """One server process: the start-up load, then the daily `instruments` task."""
    keys = ("instruments",)
    body = staticmethod(lambda: dr._task_instruments())

    def __init__(self, world):
        super().__init__(world)
        from backend.api import cache
        cache._store.pop("instruments", None)
        dr._INSTALLED_AT.clear()
        dr._HYDRATED.clear()

    async def run(self, start, end):
        self.world.clock.now, self.world.clock.end = start, None
        await self.world.clock.run(self.body)          # the start-up load
        loaded = self.world.clock.now
        for now in every_minute(start, end):
            if now >= loaded:
                await self.drive(now)


@pytest.mark.parametrize("day", [MON, SAT])
async def test_a_dump_at_start_and_one_every_day_at_0800(dumps, day):
    await InstrumentServer(dumps).run(at(day, 5), at(day + timedelta(days=1), 9))
    assert dumps.full == [at(day, 5, 2), at(day, 8), at(day + timedelta(days=1), 8)]


async def test_a_start_just_before_0800_downloads_once(dumps):
    await InstrumentServer(dumps).run(at(MON, 7, 59), at(MON, 12))
    assert dumps.full == [at(MON, 8, 1)]


async def test_a_start_in_the_day_downloads_once_and_waits_for_tomorrow(dumps):
    await InstrumentServer(dumps).run(at(MON, 10), at(TUE, 9))
    assert dumps.full == [at(MON, 10, 2), at(TUE, 8)]


async def test_a_restart_reuses_todays_persisted_dump(dumps):
    dumps.file = _dump(MON)
    await InstrumentServer(dumps).run(at(MON, 10), at(MON, 23))
    assert dumps.full == []


class ChainServer(InstrumentServer):
    keys = ("chain_instruments",)
    body = staticmethod(lambda: dr._task_chain_instruments())


async def test_the_chain_is_rebuilt_from_the_full_dump_at_start_and_0802(dumps):
    from backend.api import cache
    server = ChainServer(dumps)
    dr._HYDRATED.add("full")
    cache._store["instruments"] = (at(TUE, 23).timestamp(), _dump(MON))
    await server.run(at(MON, 7), at(TUE, 9))
    assert [t.replace(second=0) for t in dumps.chain] == [at(MON, 7), at(MON, 8, 2), at(TUE, 8, 2)]


# -- sparkline warm ---------------------------------------------------------------
class Warms:
    def __init__(self):
        self.clock = VirtualTime(at(MON, 7))
        self.times: list = []
        self.idle = False
        self.store = MemoryStore()

    async def warm(self, symbols, days=5):
        self.times.append(self.clock.now)
        return 1


@pytest.fixture
def warms():
    from backend.api.routes import quote
    from backend.brokers import kite_ticker
    from backend.shared.helpers import utils
    w = Warms()
    segments = [{"name": n, "hours_start": dtime(8, 0)} for n in ("NON-MCX", "MCX")]
    tk = MagicMock()
    tk.has_sym.return_value = True
    with ExitStack() as stack:
        for p in (patch.object(ms, "_get_segments", lambda: segments),
                  patch.object(cal, "refresh_schedule", AsyncMock()),
                  patch.object(wt, "timestamp_indian", w.clock),
                  patch.object(quote, "warm_sparkline_cache", w.warm),
                  patch.object(quote, "_qt_read_instr_store_tier1", lambda _d: {}),
                  patch.object(wt, "_sparkline_collect_watchlist", AsyncMock()),
                  patch.object(wt, "_sparkline_collect_holdings_live", MagicMock()),
                  patch.object(wt, "_sparkline_collect_positions", MagicMock()),
                  patch.object(wt, "_sparkline_collect_snapshot", AsyncMock()),
                  patch.object(wt, "_sparkline_collect_movers", MagicMock()),
                  patch.object(kite_ticker, "get_ticker", lambda: tk),
                  patch.object(utils, "is_engine_idle", lambda: w.idle)):
            stack.enter_context(p)
        yield w


class WarmServer(Server):
    """One server process: the three `sparkline_warm_*` tasks."""
    keys = ("sparkline_warm_nonmcx", "sparkline_warm_mcx", "sparkline_warm_night")

    async def run(self, start, end):
        for now in every_minute(start, end):
            await self.drive(now)


async def test_warms_at_0030_and_at_each_gate_open(warms):
    await WarmServer(warms).run(at(MON, 0, 5), at(TUE, 0, 45))
    assert warms.times == [at(MON, 0, 30), at(MON, 8), at(MON, 8), at(TUE, 0, 30)]


async def test_a_weekend_warms_too(warms):
    await WarmServer(warms).run(at(SAT, 0, 5), at(SAT, 9))
    assert warms.times == [at(SAT, 0, 30), at(SAT, 8), at(SAT, 8)]


async def test_no_warm_at_process_start(warms):
    await WarmServer(warms).run(at(MON, 10), at(MON, 23))
    assert warms.times == []


async def test_an_idle_engine_warms_nothing(warms):
    warms.idle = True
    await WarmServer(warms).run(at(MON, 0, 5), at(MON, 9))
    assert warms.times == []
