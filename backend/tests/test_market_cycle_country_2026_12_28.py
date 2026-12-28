"""The market cycle is country qualified (#131). A synthetic second cycle in another time
zone runs beside IN over one run table without crossing records, and a run table built
with the old (cycle_date, task) key is upgraded in place. The database tests use a
throwaway local PostgreSQL (own data directory, unix socket only)."""
import getpass
import shutil
import subprocess
import tempfile
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from backend.api import database
from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_stages as stages
from backend.api.algo.market_cycle_store import DbStore, reset_values
from backend.api.algo.market_cycle_types import EVERY_DAY, Cycle, at, end_of_day, zone_of
from backend.api.models_market_cycle import MarketCycleRun, upgrade_run_table
from backend.tests.market_cycle_helpers import Capture, drain, in_cycle, kind, when

NY = ZoneInfo("America/New_York")
IN_DAY, US_DAY = date(2026, 12, 28), date(2026, 12, 27)
NOW = when(10, day=IN_DAY)          # 23:30 on the 27th in New York
PG_BIN = shutil.which("initdb")


class Calendar:
    def __init__(self):
        self.asked: list = []
        self.refreshed = 0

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

    s.task("a", days=next(iter(rules)), kind=kind())(body)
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
    started = task.start_tasks(lambda fn, *, name: fn(), "hydration")
    assert [t.get_name() for t in started] == ["bg-market-cycle", "bg-market-cycle-US"]
    for t in started:
        await t
    assert [c.args for c in run.await_args_list] == [("hydration", "IN"), ("hydration", "US")]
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
