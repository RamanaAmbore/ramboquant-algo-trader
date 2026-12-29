"""S8b (#135): when the close-time `daily_book` probe, the NAV compute, the close summary,
the strategy snapshot and the expiry-devolve backfill run, and with what arguments.
Written and first run against the legacy loops (`_task_daily_snapshot` every 30 s and
`_task_post_market_cron`); only the `server` adapter changed when the market cycle took
over."""
from __future__ import annotations

import copy
from contextlib import ExitStack
from datetime import date, datetime, time as dtime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import daily_snapshot, nav
from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_snapshots as snaps
from backend.api.algo.market_cycle_types import CLOSED, OPEN
from backend.api.algo import snapshot_failure_alert as sfa
from backend.api.background_tasks import post_market as pm
from backend.api.background_tasks import session_cycle as sc
from backend.api.helpers import exchange_clock as ec
from backend.api.helpers import post_market_markers as markers
from backend.shared.helpers import date_time_utils as dtu
from backend.shared.helpers import settings
from backend.tests.market_cycle_helpers import Clock, MemoryStore, make_engine, tick

pytestmark = pytest.mark.asyncio

IST = ZoneInfo("Asia/Kolkata")
# US daylight saving: MCX closes 23:30
SAT, MON, TUE = date(2026, 9, 26), date(2026, 9, 28), date(2026, 9, 29)
# winter: MCX closes 23:55, its snapshot time is 00:10 the next day
WMON, WTUE = date(2026, 12, 28), date(2026, 12, 29)


def at(day, h, m=0):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


class World:
    def __init__(self):
        self.now = at(MON, 12)
        self.nse_holidays: set = set()
        self.mcx_holidays: set = set()
        self.book: list = []            # (when, market_open, settled)
        self.book_errors: list = []
        self.preload: dict = {}         # sentinels a restart restores from daily_book
        self.navs: list = []            # (when, session, force)
        self.nav_understated = False
        self.sends: list = []           # close summaries
        self.send_error = False
        self.strategy: list = []
        self.devolve: list = []
        self.settings: dict = {}
        self.store = MemoryStore()

    async def market_day(self, d, exchange):
        return OPEN if self.open("MCX" if exchange == "MCX" else "NON-MCX", d) else CLOSED

    def open(self, gate, d):
        holidays = self.mcx_holidays if gate == "MCX" else self.nse_holidays
        return d.weekday() < 5 and d not in holidays

    def rows(self, gate, d):
        if gate not in ("NON-MCX", "MCX") or not self.open(gate, d):
            return []
        close = dtu.mcx_dst_rule_close_time(d) if gate == "MCX" else dtime(15, 30)
        return [SimpleNamespace(gate=gate, date=None, open_time=dtime(8, 0), close_time=close,
                                snapshot_time=None, session_name="regular", is_open=True,
                                exchanges=["MCX" if gate == "MCX" else "NSE"])]


class _Result:
    def scalars(self):
        return self

    def all(self):
        return []


class _Session:
    def __init__(self, world):
        self.world = world

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def execute(self, *_a, **_k):
        return _Result()

    async def commit(self):
        self.world.strategy.append(self.world.now)


@pytest.fixture
def world():
    w = World()
    saved = dict(sc._snapshot_fired_today)

    async def snapshot_daily_book(target_date=None, *, settled=False, market_open=True,
                                  accounts=None):
        w.book.append((w.now, market_open, settled))
        return {"accounts": ["A"], "holdings_rows": 1, "positions_rows": 1, "funds_rows": 0,
                "trades_rows": 0, "errors": list(w.book_errors)}

    async def write_nav_snapshot(target_date=None, force=False, kind="interim"):
        w.navs.append((w.now, target_date, force))
        assert kind == "final"
        skipped = w.nav_understated and not force
        return {"nav": 1.0, "skipped_write": skipped, "understated": ["x"] if skipped else []}

    async def devolve(target_date=None):
        w.devolve.append(w.now)
        return {}

    async def set_string(key, value, **_):
        w.settings[key] = value

    real_get = settings.get_string

    def get_string(key, default=""):
        return w.settings.get(key, default) if key.startswith("task_markers.") else real_get(key, default)

    def send_summary(*_a, **_k):
        w.sends.append(w.now)
        if w.send_error:
            raise RuntimeError("telegram down")

    async def market_status(_segment, when):
        return {"open": w.open("MCX", when.date())}

    async def no_override(_df):
        return None

    with ExitStack() as stack:
        for p in (patch.object(sc, "timestamp_indian", lambda: w.now),
                  patch.object(cal, "market_day", w.market_day),
                  patch.object(cal, "refresh_schedule", AsyncMock()),
                  patch.object(pm, "timestamp_indian", lambda: w.now),
                  patch.object(dtu, "timestamp_indian", lambda: w.now),
                  patch.object(ec, "_now_ist", lambda: w.now),
                  patch.object(ec, "_CACHE", [SimpleNamespace(gate="NON-MCX", date=None),
                                              SimpleNamespace(gate="MCX", date=None)]),
                  patch.object(ec, "_effective_gate_rows", lambda g: w.rows(g, w.now.date())),
                  patch.object(ec, "_effective_gate_rows_for_date", w.rows),
                  patch.object(daily_snapshot, "snapshot_daily_book", snapshot_daily_book),
                  patch.object(daily_snapshot, "run_expiry_devolve_backfill", devolve),
                  patch.object(nav, "write_nav_snapshot", write_nav_snapshot),
                  patch.object(sfa, "report_failure", lambda _label, _errors: True),       # True: retry
                  patch.object(settings, "get_string", get_string),
                  patch.object(settings, "set_string", set_string),
                  patch.object(markers, "_IO_IN_TESTS", True),
                  patch.object(pm, "is_trading_day_today",
                               lambda d: w.open("NON-MCX", d) or w.open("MCX", d)),
                  patch.object(pm, "_fetch_holdings_direct", lambda: (None, None)),
                  patch.object(pm, "_fetch_positions_direct", lambda: (None, None)),
                  patch.object(pm, "_fetch_margins_direct", lambda: None),
                  patch.object(pm, "_rebuild_positions_summary", lambda _df: None),
                  patch("backend.api.routes.positions._override_stale_close_from_snapshot",
                        no_override),
                  patch("backend.shared.helpers.summarise.summarise_holdings", lambda *a: None),
                  patch("backend.shared.helpers.summarise.summarise_positions", lambda *a: None),
                  patch("backend.shared.helpers.alert_utils.send_summary", send_summary),
                  patch("backend.shared.helpers.app_message.fire", lambda *_a: None),
                  patch("backend.api.algo.grammar_tokens.action_send_market_status."
                        "_market_status_for_segment", market_status),
                  patch("backend.api.database.async_session", lambda: _Session(w)),
                  patch("backend.shared.helpers.utils.is_enabled", lambda _cap: True),
                  patch("backend.shared.helpers.utils.is_engine_idle", lambda: False)):
            stack.enter_context(p)
        yield w
    sc._snapshot_fired_today.clear()
    sc._snapshot_fired_today.update(saved)


# -- adapter (the only part that changed at the cut-over) ------------------------
TASKS = ("nonmcx_snapshot", "mcx_snapshot", "devolve_backfill", "nav_final", "close_summary",
         "strategy_snapshot")


async def server(world, start, end):
    """One server process from `start` to `end`, one pass a minute."""
    sc._snapshot_fired_today.clear()
    sc._snapshot_fired_today.update({"NON-MCX": None, "MCX": None, **world.preload})
    snaps._STATE.clear()
    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {k: cycle.tasks[k] for k in TASKS}
    engine, now = make_engine(cycle, clock=Clock(), store=world.store), start
    while now <= end:
        world.now = now
        await tick(engine, now, boot=now == start)
        now += timedelta(minutes=1)


def when(records):
    return [r[0] if isinstance(r, tuple) else r for r in records]


# -- a whole day ------------------------------------------------------------------
async def test_a_summer_day(world):
    await server(world, at(MON, 12), at(TUE, 7, 59))
    assert world.book == [(at(MON, 15, 44), True, False), (at(MON, 23, 44), True, False)]
    assert world.navs == [(at(MON, 23, 45), MON, False)]
    assert world.sends == [at(MON, 23, 45)]
    assert world.strategy == [at(MON, 15, 45)]
    assert world.devolve == [at(TUE, 0, 0)]


async def test_a_winter_day_crosses_midnight(world):
    await server(world, at(WMON, 12), at(WTUE, 7, 59))
    assert when(world.book) == [at(WMON, 15, 44), at(WTUE, 0, 9)]
    assert world.navs == [(at(WTUE, 0, 10), WMON, False)]
    assert world.sends == [at(WMON, 23, 59)]
    assert world.devolve == [at(WTUE, 0, 25)]


async def test_a_saturday_writes_nav_only(world):
    await server(world, at(SAT, 9), at(SAT, 23, 59))
    assert world.book == [] and world.sends == [] and world.strategy == [] and world.devolve == []
    assert world.navs == [(at(SAT, 16, 0), SAT, False)]


async def test_an_nse_holiday_with_an_mcx_evening(world):
    world.nse_holidays = {MON}
    await server(world, at(MON, 9), at(TUE, 1))
    assert when(world.book) == [at(MON, 23, 44)]
    assert when(world.navs) == [at(MON, 23, 45)]
    assert world.strategy == [at(MON, 15, 45)]


# -- the probe: errors and restarts ------------------------------------------------
async def test_an_account_error_retries_inside_the_window_only(world):
    world.book_errors = ["Snapshot [A] failed"]
    await server(world, at(MON, 15, 30), at(MON, 16, 30))
    assert when(world.book) == [at(MON, 15, 44), at(MON, 15, 45), at(MON, 15, 46)]


async def test_a_restart_with_the_close_rows_stored_does_not_write_again(world):
    world.preload = {"NON-MCX": MON}
    await server(world, at(MON, 15, 40), at(MON, 16, 30))
    assert world.book == []


@pytest.mark.parametrize("h,m,fires", [(15, 45, True), (15, 46, True), (15, 47, False)])
async def test_a_restart_fires_only_inside_the_window(world, h, m, fires):
    await server(world, at(MON, h, m), at(MON, h, m))
    assert bool(world.book) is fires


@pytest.mark.parametrize("start", [at(TUE, 0, 30), at(TUE, 2), at(TUE, 7, 59), at(TUE, 8, 5)])
async def test_a_restart_never_writes_the_book_after_the_window(world, start):
    await server(world, start, start + timedelta(minutes=10))
    assert world.book == []


# -- NAV ------------------------------------------------------------------------------
async def test_an_understated_nav_retries_and_is_forced_after_ten_minutes(world):
    world.nav_understated = True
    await server(world, at(MON, 23), at(TUE, 0, 30))
    assert [(w, f) for w, _d, f in world.navs] == (
        [(at(MON, 23, m), False) for m in range(45, 55)] + [(at(MON, 23, 55), True)])


@pytest.mark.parametrize("start,session", [
    (at(TUE, 0, 5), MON), (at(TUE, 1, 59), MON), (at(TUE, 7, 59), MON), (at(TUE, 8, 0), None),
    (at(MON, 23, 50), MON)])
async def test_a_restart_writes_the_missed_nav_until_0800(world, start, session):
    await server(world, start, start)
    assert [d for _w, d, _f in world.navs] == ([session] if session else [])


async def test_nav_and_summary_are_not_repeated_after_a_restart(world):
    await server(world, at(MON, 23), at(MON, 23, 50))
    await server(world, at(MON, 23, 51), at(TUE, 1, 59))
    assert len(world.navs) == 1 and len(world.sends) == 1


# -- close summary --------------------------------------------------------------------
@pytest.mark.parametrize("start,sends", [
    (at(MON, 23, 44), 0), (at(MON, 23, 45), 1), (at(TUE, 0, 5), 1), (at(TUE, 0, 45), 0),
    (at(TUE, 1, 59), 0)])
async def test_the_summary_is_sent_only_inside_its_hour(world, start, sends):
    await server(world, start, start)
    assert len(world.sends) == sends


async def test_the_winter_summary_window_runs_past_midnight(world):
    await server(world, at(WTUE, 0, 30), at(WTUE, 0, 30))
    assert world.sends == [at(WTUE, 0, 30)]


async def test_a_send_that_raised_is_not_sent_again(world):
    world.send_error = True
    await server(world, at(MON, 23, 40), at(TUE, 0, 30))
    assert world.sends == [at(MON, 23, 45)]


# -- strategy and devolve -------------------------------------------------------------
@pytest.mark.parametrize("start,runs", [(at(MON, 23, 50), 1), (at(TUE, 0, 5), 0)])
async def test_the_strategy_snapshot_runs_until_midnight(world, start, runs):
    await server(world, start, start)
    assert len(world.strategy) == runs


@pytest.mark.parametrize("start,runs", [(at(TUE, 0, 5), 1), (at(TUE, 1, 59), 1),
                                        (at(TUE, 2, 0), 0)])
async def test_the_devolve_backfill_runs_until_0200(world, start, runs):
    await server(world, start, start)
    assert len(world.devolve) == runs


async def test_the_devolve_backfill_is_not_repeated_after_a_restart(world):
    await server(world, at(TUE, 0, 0), at(TUE, 0, 2))
    await server(world, at(TUE, 0, 3), at(TUE, 1, 59))
    assert world.devolve == [at(TUE, 0, 0)]
