"""The market cycle is country qualified (#131). A synthetic second cycle in another time
zone runs beside IN over one run table without crossing records, and a run table built
with the old (cycle_date, task) key is upgraded in place. The database tests use a
throwaway local PostgreSQL (own data directory, unix socket only)."""
import asyncio
import getpass
import shutil
import subprocess
import tempfile
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from backend.api import database
from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as in_cal
from backend.api.algo import market_cycle_stages as stages
from backend.api.algo.market_cycle_store import DbStore, reset_values
from backend.api.algo.market_cycle_types import EVERY_DAY, ALWAYS, UNKNOWN_HOURS, Cycle, Hours, zone_of
from backend.api.models_market_cycle import MarketCycleRun, upgrade_run_table
from backend.api.models_sys import ExchangeSchedule
from backend.tests.market_cycle_helpers import Capture, MemoryStore, at, drain, end_of_day, in_cycle, catchup, when

NY = ZoneInfo("America/New_York")
IN_DAY, US_DAY = date(2026, 12, 28), date(2026, 12, 27)
NOW = when(10, day=IN_DAY)          # 23:30 on the 27th in New York
PG_BIN = shutil.which("initdb")


class Calendar:
    """A synthetic country calendar: the three methods of `CycleCalendar`."""

    def __init__(self):
        self.asked: list = []
        self.refreshed = 0
        self.known = True

    def hours(self, d, market, *, regular=False):
        if not (self.known or regular):
            return UNKNOWN_HOURS
        return Hours(dtime(9, 30), dtime(16, 0), "default")

    async def refresh_schedule(self):
        self.refreshed += 1

    async def market_day(self, d, exchange):
        self.asked.append((d, exchange))
        return "open"


def _cycle(code, tz, calendar, rules, runs, *, fail=False):
    c = Cycle(f"c-{code}", code=code, tz=tz, calendar=calendar,
              day_starts_at=timedelta(hours=4), day_rules={EVERY_DAY: (), **rules})
    s = c.stage("b1", at=c.at(lambda: dtime(4, 0)), until=c.end_of_day(0))

    async def body(ctx):
        runs.append((code, ctx.cycle_date, ctx.now.utcoffset()))
        if fail:
            raise RuntimeError("boom")

    s.task("a", days=next(iter(rules)), catchup=catchup(), uses=())(body)
    c.finalize()
    return c


def _pair(maker, **us_kw):
    runs: list = []
    cals = {"IN": Calendar(), "US": Calendar()}
    cycles = (_cycle("IN", ZoneInfo("Asia/Kolkata"), cals["IN"], {"in_open": ("NSE",)}, runs),
              _cycle("US", NY, cals["US"], {"us_open": ("XNYS",)}, runs, **us_kw))
    engines = [mc.Engine(c, DbStore(maker, code=c.code), spacing_s=0) for c in cycles]
    return engines, runs, cals


@pytest.fixture(scope="module")
def pg_url():
    assert PG_BIN, "these tests need the local PostgreSQL binaries (initdb on PATH)"
    ctl = str(Path(PG_BIN).with_name("pg_ctl"))
    root = Path(tempfile.mkdtemp(prefix="rbqpg", dir="/tmp"))     # short: socket path limit
    data = str(root / "data")
    try:
        subprocess.run([PG_BIN, "-D", data, "-A", "trust", "-U", getpass.getuser()],
                       check=True, capture_output=True)
        subprocess.run([ctl, "-D", data, "-w", "-l", str(root / "log"), "-o",
                        f"-k {root} -c listen_addresses=''", "start"],
                       check=True, capture_output=True)
        try:
            yield f"postgresql+asyncpg://{getpass.getuser()}@/postgres?host={root}"
        finally:
            subprocess.run([ctl, "-D", data, "-m", "immediate", "stop"], capture_output=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
async def db(pg_url):
    engine = create_async_engine(pg_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE IF EXISTS market_cycle_runs"))
        await conn.run_sync(MarketCycleRun.__table__.create)
    yield engine
    await engine.dispose()


async def _sql(db, statement, **params):
    async with db.begin() as conn:
        res = await conn.execute(text(statement), params)
        return res.fetchall() if res.returns_rows else []


async def _key(db):
    return [r[0] for r in await _sql(db, """
        SELECT a.attname FROM pg_constraint c
        CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY k(num, n)
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.num
        WHERE c.conrelid = 'market_cycle_runs'::regclass AND c.contype = 'p' ORDER BY k.n""")]


async def _upgrade(db):
    async with db.begin() as conn:
        await upgrade_run_table(conn)


async def _startup(db):
    """The real boot step: create_all, then the upgrade."""
    async with db.begin() as conn:
        await database._migrate_create_tables(conn)


async def _rows(db):
    return await _sql(db, "SELECT cycle_code, cycle_date, task, status, attempts "
                          "FROM market_cycle_runs ORDER BY 1, 2, 3")


# -- migration -------------------------------------------------------------------
@pytest.mark.parametrize("column_left", [False, True], ids=["old table", "column, old key"])
async def test_the_old_key_is_upgraded_without_losing_rows(db, column_left):
    await _sql(db, "ALTER TABLE market_cycle_runs DROP COLUMN cycle_code")
    await _sql(db, "ALTER TABLE market_cycle_runs ADD PRIMARY KEY (cycle_date, task)")
    if column_left:
        await _sql(db, "ALTER TABLE market_cycle_runs ADD COLUMN cycle_code "
                       "VARCHAR(2) NOT NULL DEFAULT 'IN'")
    insert = ("INSERT INTO market_cycle_runs (cycle_date, task, stage, status, attempts) "
              "VALUES (:d, :t, 'b1', :s, :a)")
    await _sql(db, insert, d=US_DAY, t="a", s="done", a=1)
    await _sql(db, insert, d=IN_DAY, t="a", s="failed", a=3)
    for upgrade in (_startup, _upgrade):                 # a second start changes nothing
        await upgrade(db)
        assert await _key(db) == ["cycle_code", "cycle_date", "task"]
        assert await _rows(db) == [("IN", US_DAY, "a", "done", 1), ("IN", IN_DAY, "a", "failed", 3)]
    await DbStore(async_sessionmaker(db), code="US").ensure(IN_DAY, [("a", "b1")])
    assert len(await _rows(db)) == 3


async def test_a_new_table_needs_no_upgrade(db):
    before = await _key(db)
    await _upgrade(db)
    assert before == await _key(db) == ["cycle_code", "cycle_date", "task"]


# -- two cycles, one table --------------------------------------------------------
async def test_a_second_cycle_runs_beside_in_without_crossing(db):
    maker = async_sessionmaker(db, expire_on_commit=False)
    (ind, us), runs, cals = _pair(maker, fail=True)
    with patch.object(mc, "_is_prod", return_value=True), Capture() as log:
        for engine in (ind, us):
            await engine.self_heal(NOW)          # one IST instant for both
            await drain(engine)
        await us.reconcile(NOW)                  # raises the US failure alert
    # each on its own cycle date, clock and calendar
    assert sorted((c, d) for c, d, _ in runs) == [("IN", IN_DAY), ("US", US_DAY)]
    assert {c: off for c, _, off in runs} == {"IN": timedelta(hours=5, minutes=30),
                                              "US": timedelta(hours=-5)}
    assert {x for _, x in cals["IN"].asked} == {"NSE"}
    assert {x for _, x in cals["US"].asked} == {"XNYS"}
    assert cals["IN"].refreshed and cals["US"].refreshed
    assert await _rows(db) == [("IN", IN_DAY, "a", "done", 1), ("US", US_DAY, "a", "failed", 1)]
    lines = [r.getMessage() for r in log.records]
    assert any("cycle=IN stage=b1 at=04:00 task=a state=done" in m for m in lines)
    assert any("cycle=US stage=b1 at=04:00 task=a state=failed" in m for m in lines)
    assert any("-05:00" in m for m in lines if "cycle=US" in m)


async def test_one_cycle_never_touches_the_other_cycles_rows(db):
    maker = async_sessionmaker(db, expire_on_commit=False)
    (ind, us), _, _ = _pair(maker)
    for store in (ind.store, us.store):
        await store.ensure(IN_DAY, [("a", "b1")])
    await ind.store.claim(IN_DAY, "a", max_attempts=2, seen_attempts=0,
                          trigger_at=NOW, now=NOW)
    await us.self_heal(NOW)              # a restart pass: orphan reap and grants
    await drain(us)
    assert (await ind.store.load([IN_DAY]))[(IN_DAY, "a")].status == "running"
    assert {r.cycle_code for r in (await us.store.load([IN_DAY, US_DAY])).values()} == {"US"}
    assert not await us.store.update(IN_DAY, "a", reset_values(NOW), expect_status="running")


# -- the seam -------------------------------------------------------------------
def test_in_is_the_only_declared_cycle():
    assert list(stages.CYCLES) == ["IN"]
    c = stages.CYCLE
    assert (c.code, str(c.tz)) == ("IN", "Asia/Kolkata")
    assert c.calendar.__name__.endswith("market_cycle_calendar")


def test_a_trigger_outside_the_cycle_time_zone_is_refused():
    mc.engine()                                      # the engine sets IN's log zone
    c = in_cycle(tz=NY)
    assert str(zone_of("IN")) == "Asia/Kolkata"      # declaring alone changes no log zone
    c.stage("b1", at=at(lambda: dtime(4, 0)), until=end_of_day(0))     # IN's builders
    with pytest.raises(ValueError, match="time zone"):
        c.finalize()


def test_the_code_is_iso_alpha_2():
    with pytest.raises(ValueError, match="alpha-2"):
        in_cycle(code="india")


async def test_each_cycle_has_its_own_task_and_heartbeat(monkeypatch):
    from backend.api.background_tasks import market_cycle_task as task
    us = _cycle("US", NY, Calendar(), {"us_open": ("XNYS",)}, [])
    monkeypatch.setitem(stages.CYCLES, "US", us)
    monkeypatch.setattr(mc, "_ENGINES", {})
    run = AsyncMock()
    monkeypatch.setattr(task, "run_market_cycle", run)
    startup = {"market_hydration": object()}
    started = task.start_tasks(lambda fn, *, name: fn(), startup)
    assert [t.get_name() for t in started] == ["bg-market-cycle", "bg-market-cycle-US"]
    for t in started:
        await t
    assert [c.args for c in run.await_args_list] == [(startup, "IN"), (startup, "US")]
    assert mc.heartbeat_ages() == {"IN": None, "US": None} and mc.heartbeat_age() is None
    mc.engine("IN").last_pass_at = datetime.now(NY) - timedelta(seconds=10)
    assert mc.heartbeat_age() is None                 # US has not passed yet
    mc.engine("US").last_pass_at = datetime.now(NY) - timedelta(seconds=90)
    assert 89 < mc.heartbeat_age() < 120 and 9 < mc.heartbeat_ages()["IN"] < 40


async def test_the_route_reads_one_cycle_and_refuses_an_unknown_code(monkeypatch):
    from litestar.exceptions import HTTPException
    from backend.api.routes.market_cycle import MarketCycleController as C
    engine = mc.engine()
    monkeypatch.setattr(engine.store, "load", AsyncMock(return_value={}))
    got = await C.read.fn(object(), cycle_date=IN_DAY, days=1, cycle="IN")
    assert got["cycle"] == "IN" and got["now"].endswith("+05:30")
    with pytest.raises(HTTPException) as err:
        await C.read.fn(object(), cycle="US")
    assert err.value.status_code == 404


# -- calendar hours ---------------------------------------------------------------
def _hours_cycle(calendar):
    c = Cycle("c-US", code="US", tz=NY, calendar=calendar, day_starts_at=timedelta(hours=4),
              day_rules={EVERY_DAY: ()})
    s = c.stage("b1", at=c.open_of("XNYS"), until=c.close_of("XNYS"))

    async def body(ctx):
        pass

    s.task("a", days=EVERY_DAY, catchup=catchup(ALWAYS, attempts=3), uses=())(body)
    s.task("b", days=EVERY_DAY, catchup=catchup(), uses=(), at=c.at(lambda: dtime(5, 0)),
           until=c.end_of_day(0))(body)
    return c


def test_stage_times_come_from_the_cycle_calendar_across_its_dst_change():
    c = _hours_cycle(Calendar())
    c.finalize()
    before, after = c.stages["b1"].at(date(2027, 3, 12)), c.stages["b1"].at(date(2027, 3, 15))
    assert before.time() == after.time() == dtime(9, 30)
    assert (before.utcoffset(), after.utcoffset()) == (timedelta(hours=-5), timedelta(hours=-4))
    assert c.stages["b1"].until(IN_DAY).time() == dtime(16, 0)


async def test_unknown_hours_wait_and_never_stop_a_boot_pass(db):
    cal = Calendar()
    cal.known = False
    c = _hours_cycle(cal)
    c.finalize()                                     # hours not loaded yet is not a violation
    store = DbStore(async_sessionmaker(db, expire_on_commit=False), code="US")
    await store.ensure(US_DAY, [("a", "b1"), ("b", "b1")])
    seen = datetime(2026, 12, 27, 10, tzinfo=NY)
    await store.update(US_DAY, "a", {"status": "failed", "attempts": 1, "trigger_at": seen,
                                     "first_started_at": seen, "last_started_at": seen})
    engine = mc.Engine(c, store, spacing_s=0)
    with patch.object(mc, "_is_prod", return_value=True):
        await engine.self_heal(seen)
        await drain(engine)
    rows = await store.load([US_DAY])
    assert engine.last_pass_at is not None
    assert (rows[(US_DAY, "a")].status, rows[(US_DAY, "a")].wait_reason) == ("waiting", "calendar")
    assert rows[(US_DAY, "b")].status == "done"


# -- done markers -----------------------------------------------------------------
def test_markers_are_qualified_by_cycle_code_and_in_keeps_its_keys():
    from backend.api.background_tasks.holiday_calendar import _MARKER_KEY
    from backend.api.background_tasks.market_content import _GIVEUP_MARKER_KEY
    us = _cycle("US", NY, Calendar(), {"us_open": ("XNYS",)}, [])
    kept = {"calendar_refresh": _MARKER_KEY, "content_giveup": _GIVEUP_MARKER_KEY,
            "market_status_report": "task_markers.market_status_report_date"}
    for name, key in kept.items():
        assert stages.CYCLE.marker(name) == key
        assert us.marker(name) == f"task_markers.us.{name}"
    assert stages.CYCLE.marker("new_task") == "task_markers.in.new_task"


async def test_in_done_probes_read_the_declared_markers(monkeypatch):
    from backend.api.algo import market_cycle_start as ds
    read: list = []

    async def marker(key):
        read.append(key)

    monkeypatch.setattr(ds, "marker_date", marker)
    await ds._calendar_done(IN_DAY)
    await ds._status_report_done(IN_DAY)
    assert read == ["task_markers.holiday_refresh_date",
                    "task_markers.market_status_report_date"]


@pytest.mark.parametrize("marked", ["IN", "US"])
async def test_one_cycles_marker_never_settles_the_others_task(marked):
    settings: dict = {}
    ran: list = []
    engines = {}
    for code, tz in (("IN", ZoneInfo("Asia/Kolkata")), ("US", NY)):
        c = Cycle(f"c-{code}", code=code, tz=tz, calendar=Calendar(),
                  day_starts_at=timedelta(hours=4), day_rules={EVERY_DAY: ()},
                  markers=stages.MARKERS if code == "IN" else None)

        async def done(d, c=c):
            return settings.get(c.marker("calendar_refresh")) == d.isoformat()

        async def body(ctx, c=c):
            ran.append(c.code)
            settings[c.marker("calendar_refresh")] = ctx.cycle_date.isoformat()

        c.stage("b1", at=c.at(lambda: dtime(4, 0)), until=c.end_of_day(0)).task(
            "calendar_refresh", days=EVERY_DAY, catchup=catchup(), uses=(), done=done)(body)
        engines[code] = mc.Engine(c, MemoryStore(), spacing_s=0)
    cycle = engines[marked].cycle
    settings[cycle.marker("calendar_refresh")] = cycle.cycle_date(NOW).isoformat()
    for engine in engines.values():
        await engine.self_heal(NOW)
        await drain(engine)
    assert ran == [c for c in ("IN", "US") if c != marked]


async def test_the_status_report_writer_uses_the_declared_marker(monkeypatch):
    from backend.api.background_tasks.session_cycle import _msr_mark_done
    from backend.shared.helpers import settings
    write = AsyncMock()
    monkeypatch.setattr(settings, "set_string", write)
    await _msr_mark_done(IN_DAY)
    assert write.await_args.args[0] == stages.CYCLE.marker("market_status_report")


# -- start wait -------------------------------------------------------------------
async def test_only_the_cycle_that_declares_a_start_wait_waits(monkeypatch):
    from backend.api.background_tasks import market_cycle_task as task
    assert (stages.CYCLE.waits_for, stages.CYCLE.wait_s) == ("market_hydration", 60)
    us = _cycle("US", NY, Calendar(), {"us_open": ("XNYS",)}, [])
    assert us.waits_for is None
    engines = {"US": AsyncMock(cycle=us), "IN": AsyncMock(cycle=stages.CYCLE)}
    monkeypatch.setattr(mc, "engine", engines.__getitem__)
    hydration = asyncio.create_task(asyncio.sleep(30))
    startup = {"market_hydration": hydration}
    ind = asyncio.create_task(task.run_market_cycle(startup, "IN"))
    await asyncio.wait_for(task.run_market_cycle(startup, "US"), 2)
    engines["US"].self_heal.assert_awaited_once()
    engines["IN"].self_heal.assert_not_awaited()
    hydration.cancel()
    await ind
    engines["IN"].self_heal.assert_awaited_once()


def test_a_missing_startup_task_is_refused():
    from backend.api.background_tasks import market_cycle_task as task
    with pytest.raises(KeyError, match="market_hydration"):
        task.start_tasks(lambda fn, *, name: fn(), {})


# -- IN's calendar ----------------------------------------------------------------
def _row(gate, exchanges, day=None, o=dtime(8, 0), c=dtime(23, 30), **kw):
    return ExchangeSchedule(**{"gate": gate, "exchanges": exchanges, "date": day, "open_time": o,
                               "close_time": c, "is_open": o is not None, "reason": None,
                               "session_name": "regular", "source": "operator", **kw})


DEFAULT_ROWS = [_row("NON-MCX", ["NSE"]), _row("MCX", ["MCX"])]
SUMMER, WINTER = date(2026, 7, 1), date(2026, 12, 28)


@pytest.fixture
def schedule(monkeypatch):
    from backend.api.helpers import exchange_clock as ec
    from backend.brokers import broker_apis as ba
    specials: list = []
    rows = list(DEFAULT_ROWS)
    monkeypatch.setattr(ec, "_CACHE", rows)
    monkeypatch.setattr(ba, "fetch_special_sessions", lambda exchange="NSE": specials)
    return SimpleNamespace(rows=rows, specials=specials)


def test_in_usual_hours_per_exchange(schedule):
    assert in_cal.hours(WINTER, "NSE") == Hours(dtime(9, 15), dtime(15, 30), "default")
    assert in_cal.hours(WINTER, "CDS") == Hours(dtime(9, 0), dtime(17, 0), "default")
    assert in_cal.hours(SUMMER, "MCX") == Hours(dtime(9, 0), dtime(23, 30), "default")
    assert in_cal.hours(WINTER, "MCX") == Hours(dtime(9, 0), dtime(23, 55), "default")


def test_in_hours_follow_date_rows_and_special_sessions(schedule):
    day = date(2026, 12, 26)                                   # a Saturday
    schedule.specials.append({"date": day, "start": dtime(18, 0), "end": dtime(19, 0)})
    assert in_cal.hours(day, "NSE") == Hours(dtime(18, 0), dtime(19, 0), "special_session")
    assert in_cal.hours(day, "NSE", regular=True).source == "default"
    schedule.rows.append(_row("NON-MCX", ["NSE"], day, dtime(8, 0), dtime(13, 0)))
    assert in_cal.hours(day, "NSE") == Hours(dtime(9, 15), dtime(13, 0), "schedule")
    schedule.rows[-1] = _row("NON-MCX", ["NSE"], day, source="system", reason="pinned: today")
    assert in_cal.hours(day, "NSE").source == "special_session"


def test_in_hours_are_unknown_until_the_schedule_is_loaded(schedule):
    schedule.rows.clear()
    assert in_cal.hours(WINTER, "NSE") == UNKNOWN_HOURS
    assert in_cal.hours(WINTER, "NSE", regular=True).open == dtime(9, 15)


@pytest.mark.parametrize("day, extra", [
    (IN_DAY, []), (date(2026, 12, 26), []), (date(2026, 12, 25), []),
    (IN_DAY, [_row("MCX", ["MCX"], IN_DAY, dtime(17, 0), dtime(23, 55))]),
    (IN_DAY, None),
], ids=["weekday", "saturday", "holiday", "evening-only date row", "cold schedule"])
def test_the_status_report_window_is_the_same_as_before(schedule, day, extra):
    from backend.api.algo import market_cycle_start as ds
    from backend.api.background_tasks.session_cycle import _market_status_window_end
    if extra is None:
        schedule.rows.clear()
    else:
        schedule.rows.extend(extra)
    until = ds.CYCLE.tasks["market_status_report"].until(day)
    before = datetime.combine(day, _market_status_window_end(), tzinfo=ds.CYCLE.tz)
    assert until == before - timedelta(seconds=1)
