"""S8a (#139): when the non-MCX unsubscribe, the MCX ticker stop, the broker daily rollup
and the visitor report run. Written and first run against the legacy schedulers
(SessionGuard, the 30 s tick and the two sleep-until loops); only the adapters at the top
(`ticker_server`, `broker_run`, `visitor_run`) changed when the market cycle took over."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo.market_cycle_types import CLOSED, OPEN
from backend.api.background_tasks import ops_tasks, session_cycle as sc, visitor_weekly
from backend.api.helpers import exchange_clock as ec
from backend.scripts import visitor_report
from backend.shared.helpers import date_time_utils as dtu
from backend.shared.helpers import settings, settings_live

pytestmark = pytest.mark.asyncio

IST = ZoneInfo("Asia/Kolkata")
# US daylight saving: MCX closes 23:30
SAT, SUN, MON, TUE = (date(2026, 9, 26), date(2026, 9, 27), date(2026, 9, 28), date(2026, 9, 29))
# winter: MCX closes 23:55
WSUN, WMON, WTUE = date(2026, 12, 27), date(2026, 12, 28), date(2026, 12, 29)
_REAL_SLEEP = asyncio.sleep


def at(day, h, m=0):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


class _Stop(BaseException):
    pass


class World:
    def __init__(self):
        self.now, self.end = at(MON, 12), None
        self.nse_holidays: set = set()
        self.mcx_holidays: set = set()
        self.unsubs: list = []
        self.stops: list = []
        self.broker: list = []          # (when, aggregated day)
        self.reports: list = []         # (when, report day)
        self.sends: list = []           # report days sent to Telegram
        self.report_time = "auto"

    def open(self, exchange, d):
        holidays = self.mcx_holidays if exchange == "MCX" else self.nse_holidays
        return d.weekday() < 5 and d not in holidays

    def rows(self, gate, d):
        exchange = "MCX" if gate == "MCX" else "NSE"
        if not self.open(exchange, d):
            return []
        close = dtu.mcx_dst_rule_close_time(d) if gate == "MCX" else at(d, 15, 30).time()
        return [SimpleNamespace(gate=gate, date=None, open_time=at(d, 9).time(), close_time=close)]

    async def market_day(self, d, exchange):
        return OPEN if self.open(exchange, d) else CLOSED

    async def sleep(self, s, *_a, **_k):
        if self.end is not None and self.now + timedelta(seconds=s) > self.end:
            raise _Stop()
        self.now += timedelta(seconds=s)
        await _REAL_SLEEP(0)

    async def run_loop(self, start, end, body):
        self.now, self.end = start, end
        with patch("asyncio.sleep", self.sleep):
            try:
                await body()
            except _Stop:
                pass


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

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return w.now.astimezone(tz or timezone.utc)

    async def arun_daily(day=None, **_):
        w.reports.append((w.now, day or w.now.date()))
        return "report.md"

    async def mark_sent(day):
        w.sends.append(day)

    async def wait_or_change(s, *_):
        await w.sleep(s)
        return False

    ticker = _Ticker(w)
    with ExitStack() as stack:
        for p in (patch("backend.brokers.kite_ticker.get_ticker", lambda: ticker),
                  patch.object(sc, "is_cutover_on", lambda: False),
                  patch.object(sc, "timestamp_indian", lambda: w.now),
                  patch.object(dtu, "timestamp_indian", lambda: w.now),
                  patch.object(ec, "_effective_gate_rows", lambda g: w.rows(g, w.now.date())),
                  patch.object(ec, "_effective_gate_rows_for_date", w.rows),
                  patch.object(ec, "_is_market_day_today", lambda: True),
                  patch.object(cal, "market_day", w.market_day),
                  patch.object(cal, "refresh_schedule", AsyncMock()),
                  patch.object(ops_tasks, "async_session", lambda: _Session(w)),
                  patch.object(ops_tasks, "datetime", Now),
                  patch.object(ops_tasks, "timestamp_indian", lambda: w.now),
                  patch.object(visitor_report, "arun_daily", arun_daily),
                  patch.object(visitor_report, "_summary_text", lambda _p: "text"),
                  patch.object(visitor_weekly, "mark_sent", mark_sent),
                  patch.object(settings, "get_string", get_string),
                  patch.object(settings_live, "wait_or_change", wait_or_change),
                  patch("backend.shared.helpers.utils.is_enabled", lambda _cap: True)):
            stack.enter_context(p)
        yield w
    (sc._unsub_nonmcx_done_global, sc._ticker_stop_done_global,
     sc._TICKER_CALENDAR_STATE, sc._ticker_restart_done_global) = saved


# -- adapters (the only part that changed at the cut-over) -----------------------
async def ticker_server(world, start, end):
    """One server process from `start` to `end`: the unsubscribe and the stop."""
    sc._unsub_nonmcx_done_global = sc._ticker_stop_done_global = None
    world.now = start
    await sc._session_guard()
    while world.now < end:
        world.now += timedelta(minutes=1)
        await sc._ds_tick_nonmcx_unsub(world.now, world.now.date())
        sc._ds_tick_mcx_stop(world.now, world.now.date())


async def broker_run(world, start, end):
    await world.run_loop(start, end, ops_tasks._task_broker_issue_daily)
    world.broker = [b for b in world.broker if b[0] > start + timedelta(minutes=2)]


async def visitor_run(world, start, end):
    await world.run_loop(start, end, ops_tasks._task_visitor_log_daily)
    world.reports = [r for r in world.reports if r[0] > start + timedelta(minutes=2)]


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
