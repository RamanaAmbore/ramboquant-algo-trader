"""S8a (#139): when the non-MCX unsubscribe, the MCX ticker stop, the broker daily rollup
and the visitor report run. Written and first run against the legacy schedulers
(SessionGuard, the 30 s tick and the two sleep-until loops); only the adapters at the top
(`ticker_server`, `broker_run`, `visitor_run`) changed when the market cycle took over."""
from __future__ import annotations

import asyncio
import copy
from contextlib import ExitStack
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo.market_cycle_types import CLOSED, OPEN
from backend.api.background_tasks import ops_tasks, session_cycle as sc, visitor_weekly
from backend.api.helpers import exchange_clock as ec
from backend.scripts import visitor_report
from backend.shared.helpers import date_time_utils as dtu
from backend.shared.helpers import settings
from backend.tests.market_cycle_helpers import Clock, MemoryStore, make_engine, tick

pytestmark = pytest.mark.asyncio

IST = ZoneInfo("Asia/Kolkata")
# US daylight saving: MCX closes 23:30
SAT, SUN, MON, TUE = (date(2026, 9, 26), date(2026, 9, 27), date(2026, 9, 28), date(2026, 9, 29))
# winter: MCX closes 23:55
WSUN, WMON, WTUE = date(2026, 12, 27), date(2026, 12, 28), date(2026, 12, 29)


def at(day, h, m=0):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


class World:
    def __init__(self):
        self.now = at(MON, 12)
        self.nse_holidays: set = set()
        self.mcx_holidays: set = set()
        self.unsubs: list = []
        self.stops: list = []
        self.broker: list = []          # (when, aggregated day)
        self.reports: list = []         # (when, report day)
        self.sends: list = []           # report days sent to Telegram
        self.report_time = "auto"
        self.store = MemoryStore()

    def open(self, exchange, d):
        holidays = self.mcx_holidays if exchange == "MCX" else self.nse_holidays
        return d.weekday() < 5 and d not in holidays

    def rows(self, gate, d):
        exchange = "MCX" if gate == "MCX" else "NSE"
        if not self.open(exchange, d):
            return []
        close = dtu.mcx_dst_rule_close_time(d) if gate == "MCX" else at(d, 15, 30).time()
        return [SimpleNamespace(gate=gate, date=None, session_name="regular", snapshot_time=None,
                                open_time=at(d, 9).time(), close_time=close)]

    async def market_day(self, d, exchange):
        return OPEN if self.open(exchange, d) else CLOSED


class _Ticker:
    def __init__(self, world):
        self.world = world

    async def unsubscribe_non_mcx(self):
        self.world.unsubs.append(self.world.now)

    def stop(self):
        self.world.stops.append(self.world.now)


class _Session:
    def __init__(self, world):
        self.world = world

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def execute(self, _sql, params=None):
        self.world.broker.append((self.world.now, params["target_date"]))
        return SimpleNamespace(fetchall=lambda: [])

    async def commit(self):
        pass


@pytest.fixture
def world():
    w = World()
    saved = (sc._unsub_nonmcx_done_global, sc._ticker_stop_done_global,
             sc._TICKER_CALENDAR_STATE, sc._ticker_restart_done_global)
    real_get = settings.get_string

    def get_string(key, default=""):
        if key == "visitors.report_time_ist":
            return w.report_time
        if key == visitor_weekly.MARKER_KEY:
            return max((d.isoformat() for d in w.sends), default="")
        return real_get(key, default)

    async def arun_daily(day=None, **_):
        w.reports.append((w.now, day or w.now.date()))
        return "report.md"

    async def mark_sent(day):
        w.sends.append(day)

    ticker = _Ticker(w)
    with ExitStack() as stack:
        for p in (patch("backend.brokers.kite_ticker.get_ticker", lambda: ticker),
                  patch.object(sc, "is_cutover_on", lambda: False),
                  patch.object(sc, "timestamp_indian", lambda: w.now),
                  patch.object(dtu, "timestamp_indian", lambda: w.now),
                  patch.object(ec, "_effective_gate_rows", lambda g: w.rows(g, w.now.date())),
                  patch.object(ec, "_effective_gate_rows_for_date", w.rows),
                  patch.object(cal, "market_day", w.market_day),
                  patch.object(cal, "refresh_schedule", AsyncMock()),
                  patch.object(ops_tasks, "async_session", lambda: _Session(w)),
                  patch.object(visitor_report, "arun_daily", arun_daily),
                  patch.object(visitor_report, "_summary_text", lambda _p: "text"),
                  patch.object(visitor_weekly, "mark_sent", mark_sent),
                  patch.object(settings, "get_string", get_string),
                  patch("backend.shared.helpers.utils.is_enabled", lambda _cap: True)):
            stack.enter_context(p)
        yield w
    (sc._unsub_nonmcx_done_global, sc._ticker_stop_done_global,
     sc._TICKER_CALENDAR_STATE, sc._ticker_restart_done_global) = saved


# -- adapters (the only part that changed at the cut-over) -----------------------
def engine_of(world, *keys):
    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {k: cycle.tasks[k] for k in keys}
    return make_engine(cycle, clock=Clock(), store=world.store)


async def drive(world, keys, start, end):
    """One server process from `start` to `end`, one pass a minute."""
    engine, now = engine_of(world, *keys), start
    while now <= end:
        world.now = now
        await tick(engine, now, boot=now == start, passes=2)
        now += timedelta(minutes=1)


def _after_start_up(runs, start):
    """What a start runs itself (the catch-up) is covered elsewhere."""
    return [r for r in runs if r[0] > start + timedelta(minutes=2)]


async def ticker_server(world, start, end):
    """One server process from `start` to `end`: the unsubscribe and the stop."""
    sc._unsub_nonmcx_done_global = sc._ticker_stop_done_global = None
    await drive(world, ("nonmcx_unsub", "mcx_ticker_stop"), start, end)


async def broker_run(world, start, end):
    await drive(world, ("broker_daily",), start, end)
    world.broker = _after_start_up(world.broker, start)


async def visitor_run(world, start, end):
    await drive(world, ("visitor_log",), start, end)
    world.reports = _after_start_up(world.reports, start)


# -- ticker ------------------------------------------------------------------------
@pytest.mark.parametrize("day,stop", [(MON, (23, 31)), (WMON, (23, 56))])
async def test_unsubscribe_at_nse_close_and_stop_after_the_mcx_close(world, day, stop):
    await ticker_server(world, at(day, 12), at(day, 23, 59))
    assert world.unsubs == [at(day, 15, 31)]
    assert world.stops == [at(day, *stop)]
    assert sc._TICKER_CALENDAR_STATE["connected"] is False
    assert sc._TICKER_CALENDAR_STATE["idle"] is True


async def test_the_stop_runs_once_across_midnight(world):
    await ticker_server(world, at(WMON, 23), at(WTUE, 3))
    assert world.stops == [at(WMON, 23, 56)]


@pytest.mark.parametrize("day,h,m,session,stopped", [
    (MON, 23, 50, MON, True), (TUE, 0, 5, MON, True), (TUE, 1, 59, MON, True),
    (TUE, 2, 0, MON, False), (TUE, 8, 5, MON, False),
    (WMON, 23, 50, WMON, False), (WTUE, 0, 5, WMON, True), (WTUE, 1, 59, WMON, True),
])
async def test_a_restart_stops_the_ticker_until_0200(world, day, h, m, session, stopped):
    await ticker_server(world, at(session, 12), at(session, 23, 59))
    world.stops.clear()
    await ticker_server(world, at(day, h, m), at(day, h, m) + timedelta(minutes=2))
    assert bool(world.stops) is stopped
    if stopped:
        assert world.stops[0] <= at(day, h, m) + timedelta(minutes=1)


async def test_a_restart_in_the_evening_unsubscribes_again_but_not_after_midnight(world):
    await ticker_server(world, at(MON, 18), at(MON, 18, 2))
    await ticker_server(world, at(MON, 20), at(MON, 20, 2))
    assert [u.hour for u in world.unsubs] == [18, 20]
    world.unsubs.clear()
    await ticker_server(world, at(TUE, 0, 5), at(TUE, 0, 10))
    assert world.unsubs == []


async def test_an_nse_holiday_keeps_the_mcx_evening_stop_only(world):
    world.nse_holidays = {MON}
    await ticker_server(world, at(MON, 12), at(TUE, 1))
    assert world.unsubs == [] and world.stops == [at(MON, 23, 31)]


@pytest.mark.parametrize("day", [SAT, SUN])
async def test_a_weekend_does_neither(world, day):
    await ticker_server(world, at(day, 12), at(day, 23, 59))
    assert world.unsubs == [] and world.stops == []


@pytest.mark.parametrize("cutover", [True, False])
async def test_under_the_conn_service_the_shared_ticker_is_never_touched(world, cutover):
    """Prod and dev share the conn service: neither job may reach its ticker."""
    with patch.object(sc, "is_cutover_on", lambda: cutover):
        await ticker_server(world, at(MON, 15), at(MON, 23, 59))
    assert bool(world.unsubs) is not cutover and bool(world.stops) is not cutover
    assert sc._TICKER_CALENDAR_STATE["idle"] is True


# -- broker daily ------------------------------------------------------------------
@pytest.mark.parametrize("day", [MON, SAT, SUN])
async def test_broker_daily_at_close_plus_15_every_day(world, day):
    await broker_run(world, at(day, 12), at(day, 23, 59))
    assert world.broker == [(at(day, 23, 45), day), (at(day, 23, 45), day - timedelta(days=1))]


async def test_broker_daily_in_winter_runs_after_midnight_for_the_closed_session(world):
    await broker_run(world, at(WMON, 12), at(WTUE, 3))
    assert world.broker == [(at(WTUE, 0, 10), WMON), (at(WTUE, 0, 10), WSUN)]


# -- visitor report ----------------------------------------------------------------
@pytest.mark.parametrize("day,sent", [(SAT, False), (SUN, True), (MON, False)])
async def test_visitor_report_every_day_and_telegram_on_sunday(world, day, sent):
    await visitor_run(world, at(day, 12), at(day, 23, 59))
    assert world.reports == [(at(day, 23, 35), day)]
    assert (world.sends == [day]) is sent


async def test_visitor_report_in_winter_fires_at_midnight_for_the_closed_day(world):
    await visitor_run(world, at(WSUN, 12), at(WMON, 3))
    assert world.reports == [(at(WMON, 0, 0), WSUN)]
    assert world.sends == [WSUN]


@pytest.mark.parametrize("time_str,h,m", [("17:00", 17, 0), ("03:30", 3, 30)])
async def test_a_configured_report_time_reports_that_calendar_day(world, time_str, h, m):
    world.report_time = time_str
    await visitor_run(world, at(SAT, 23), at(SUN, 23, 59))
    assert world.reports == [(at(SUN, h, m), SUN)]
    assert world.sends == [SUN]


async def test_a_00_30_report_time_reports_the_day_before(world):
    world.report_time = "00:30"
    await visitor_run(world, at(SUN, 12), at(MON, 3))
    assert world.reports == [(at(MON, 0, 30), SUN)]
    assert world.sends == [SUN]


async def test_a_disabled_visitor_report_does_nothing(world):
    with patch("backend.shared.helpers.utils.is_enabled", lambda _cap: False):
        await visitor_run(world, at(SUN, 12), at(SUN, 23, 59))
    assert world.reports == [] and world.sends == []


# -- the cycle's own rules (added with the cut-over) --------------------------------
def test_the_declaration():
    cycle = mc.engine().cycle
    keys = ("nonmcx_unsub", "mcx_ticker_stop", "broker_daily", "visitor_log")
    tasks = {k: cycle.tasks[k] for k in keys}
    assert all(t.slotless and t.limit_s and not t.prod_only for t in tasks.values())
    assert [k for k, t in tasks.items() if t.per_process] == ["nonmcx_unsub", "mcx_ticker_stop"]
    assert [t.days for t in tasks.values()] == ["every_day"] * 4
    assert tasks["visitor_log"].uses == ("visitors.report_time_ist",)
    cycle.finalize()


async def test_a_full_mcx_holiday_stops_nothing(world):
    world.mcx_holidays = world.nse_holidays = {MON}
    await ticker_server(world, at(MON, 12), at(TUE, 1))
    assert world.unsubs == [] and world.stops == []


async def test_a_missed_report_is_made_up_inside_the_window_and_sent_once(world):
    """A server down at 23:35 Sunday, back before 08:00: the Sunday report goes out, and a
    further restart does not repeat it."""
    await drive(world, ("visitor_log",), at(MON, 6), at(MON, 6, 5))
    await drive(world, ("visitor_log",), at(MON, 7), at(MON, 7, 5))
    assert world.reports == [(at(MON, 6), SUN)] and world.sends == [SUN]


async def test_after_the_window_a_missed_report_stays_missed(world):
    await drive(world, ("visitor_log", "broker_daily"), at(MON, 9), at(MON, 9, 5))
    assert world.reports == [] and world.broker == []


async def test_a_failing_report_raises_and_raises_no_engine_alert(world):
    raised = []
    with patch.object(visitor_report, "arun_daily", AsyncMock(side_effect=OSError("disk"))), \
         patch.object(mc.mlog, "alert", lambda r, **k: raised.append(r.task)):
        await drive(world, ("visitor_log",), at(SUN, 23, 30), at(SUN, 23, 45))
    row = world.store.rows[(SUN, "visitor_log")]
    assert row.status == "failed" and "disk" in row.last_error
    assert raised == [] and world.sends == []


@pytest.mark.parametrize("day,close", [(MON, (16, 0)), (MON, (9, 45))])
async def test_a_date_override_moves_the_unsubscribe(world, day, close):
    dated = SimpleNamespace(gate="NON-MCX", date=day, open_time=at(day, 9).time(),
                            close_time=at(day, *close).time())
    real = world.rows
    with patch.object(ec, "_effective_gate_rows_for_date",
                      lambda g, d: [dated] if (g, d) == ("NON-MCX", day) else real(g, d)):
        await ticker_server(world, at(day, 9, 30), at(day, 17))
    assert world.unsubs == [at(day, *close) + timedelta(minutes=1)]


# -- which days: the real `session_close` over a seeded schedule ---------------------
SAT, SUN_S = SAT, SUN


def _row(gate, close, day=None, open_=True):
    from datetime import time as dtime
    return SimpleNamespace(gate=gate, date=day, is_open=open_, session_name="regular",
                           weekdays=[0, 1, 2, 3, 4], exchanges=["MCX"] if gate == "MCX" else ["NSE"],
                           open_time=dtime(9, 0) if open_ else None,
                           close_time=dtime(*close) if open_ else None, snapshot_time=None)


def _special(exchange, day, start, end):
    from datetime import time as dtime
    return {"date": day, "exchange": exchange, "start": dtime(*start), "end": dtime(*end)}


SCHEDULES = {
    "weekday": (MON, {}, [], True, True),
    "weekend": (SAT, {}, [], False, False),
    "nse holiday": (MON, {"NSE": {MON}}, [], False, True),
    "full mcx holiday": (MON, {"NSE": {MON}, "MCX": {MON}}, [], False, True),
    "zero-width mcx row": (MON, {}, [("MCX", _special("MCX", MON, (17, 0), (17, 0)))], True, True),
}


@pytest.mark.parametrize("name", list(SCHEDULES) + ["closed date rows", "open date rows"])
async def test_the_tasks_run_exactly_where_the_old_code_found_a_close(name):
    """The old condition was `session_close(gate rows) is not None`; `market_day` is a
    different question and is not asked."""
    from backend.api.helpers import exchange_clock_holidays as ech
    from backend.api.helpers import market_status_resolver as msr
    day, holidays, specials = MON, {}, []
    rows = [_row("NON-MCX", (15, 30)), _row("MCX", (23, 30))]
    if name in SCHEDULES:
        day, holidays, specials, _, _ = SCHEDULES[name]
    elif name == "closed date rows":
        rows += [_row("NON-MCX", (15, 30), MON, False), _row("MCX", (23, 30), MON, False)]
    else:
        day = SAT
        rows += [_row("NON-MCX", (15, 30), SAT), _row("MCX", (23, 30), SAT)]
    unsubs, stops = [], []
    with patch.object(ec, "_CACHE", rows), \
         patch.dict(ech._HOLIDAYS, {"NSE": holidays.get("NSE", set()),
                                    "MCX": holidays.get("MCX", set())}, clear=True), \
         patch.object(msr, "specials_on", lambda x, d: [s for e, s in specials if e == x and s["date"] == d]), \
         patch.object(sc, "_snapshot_unsub_nonmcx", AsyncMock(side_effect=lambda: unsubs.append(1))), \
         patch.object(sc, "_snapshot_stop_ticker", lambda: stops.append(1)), \
         patch.object(cal, "refresh_schedule", AsyncMock()):
        had_nse = msr.session_close(ec._effective_gate_rows_for_date("NON-MCX", day), "NSE", day)
        had_mcx = msr.session_close(ec._effective_gate_rows_for_date("MCX", day), "MCX", day)
        sc._unsub_nonmcx_done_global = sc._ticker_stop_done_global = None
        engine = engine_of(World(), "nonmcx_unsub", "mcx_ticker_stop")
        await tick(engine, at(day, 23, 45), boot=True, passes=2)
    assert bool(unsubs) is (had_nse is not None), (name, had_nse)
    assert bool(stops) is (had_mcx is not None), (name, had_mcx)


# -- restart at every minute, and mid-run --------------------------------------------
def _every_minute(start, end):
    while start <= end:
        yield start
        start += timedelta(minutes=1)


async def _restarting_every_minute(world, keys, start, end):
    for now in _every_minute(start, end):
        sc._unsub_nonmcx_done_global = sc._ticker_stop_done_global = None
        world.now = now
        await tick(engine_of(world, *keys), now, boot=True, passes=2)


async def test_a_restart_every_minute_sends_one_report_and_one_rollup(world):
    await _restarting_every_minute(world, ("broker_daily", "visitor_log"),
                                   at(SUN, 15, 25), at(MON, 8, 5))
    assert world.reports == [(at(SUN, 23, 35), SUN)] and world.sends == [SUN]
    assert world.broker == [(at(SUN, 23, 45), SUN), (at(SUN, 23, 45), SAT)]


async def test_a_restart_every_minute_touches_the_ticker_only_inside_its_windows(world):
    await _restarting_every_minute(world, ("nonmcx_unsub", "mcx_ticker_stop"),
                                   at(MON, 15, 25), at(TUE, 8, 5))
    assert world.unsubs == list(_every_minute(at(MON, 15, 31), at(MON, 23, 59)))
    assert world.stops == list(_every_minute(at(MON, 23, 31), at(TUE, 1, 59)))


@pytest.mark.parametrize("how", ["shutdown", "crash"])
@pytest.mark.parametrize("key", ["visitor_log", "broker_daily"])
async def test_a_run_cut_by_a_restart_is_run_again_and_sends_once(world, how, key):
    started, hang = asyncio.Event(), asyncio.Event()

    async def parked(*_a, **_k):
        started.set()
        await hang.wait()

    now = at(SUN, 23, 50)
    body = "_visitor_log_once" if key == "visitor_log" else "_broker_issue_daily_once"
    old = engine_of(world, key)
    world.now = old.clock.now = now
    with patch.object(ops_tasks, body, parked):
        await old.self_heal(now)
        await started.wait()
        if how == "crash":                    # the row stays `running`
            world.store = copy.deepcopy(world.store)
        await old.cancel_all()
    for minute in (51, 52):
        await drive(world, (key,), at(SUN, 23, minute), at(SUN, 23, minute))
    row = world.store.rows[(SUN, key)]
    assert (row.status, row.interruptions) == ("done", 1)
    if key == "visitor_log":
        assert world.sends == [SUN] and len(world.reports) == 1
    else:
        assert [d for _, d in world.broker] == [SUN, SAT]
