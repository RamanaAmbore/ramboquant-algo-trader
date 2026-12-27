"""Cutover (section I correction 1): one owner per mode, the legacy entry points gated
on `market_cycle.day_start_mode`; plus the mode settings, the admin route, the
DbStore statements and the migration."""
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException
from sqlalchemy.dialects import postgresql

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_mode as mode
from backend.api.algo.market_cycle_store import DbStore, MemoryStore
from backend.api.background_tasks import data_refresh, market_content, session_cycle
from backend.tests.market_cycle_helpers import DAY, Clock, when

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _fresh_modes():
    mode._resolved.clear()
    yield
    mode._resolved.clear()


async def _run_holiday_task(owned: bool, marker):
    spies = {n: MagicMock() for n in ("content", "pnl")}
    resume, mark = AsyncMock(), AsyncMock()
    open_time = AsyncMock(side_effect=RuntimeError("no network in tests"))

    async def stop(_s):
        raise asyncio.CancelledError

    with patch.object(data_refresh, "cycle_owns", AsyncMock(return_value=owned)), \
         patch.object(data_refresh, "_spawn_daily_content_refresh", spies["content"]), \
         patch.object(data_refresh, "_spawn_daily_pnl_sync", spies["pnl"]), \
         patch.object(data_refresh, "_pnl_sync_resume_after_restart", resume), \
         patch.object(data_refresh, "_hr_marker_date", AsyncMock(return_value=marker)), \
         patch.object(data_refresh, "_hr_mark_done", mark), \
         patch.object(data_refresh, "timestamp_indian", return_value=when(6)), \
         patch.object(data_refresh.exchange_clock, "load_today_open_time", open_time), \
         patch.object(data_refresh, "_resolve_market_status_today", AsyncMock()), \
         patch.object(data_refresh, "conn_service_enabled", return_value=True), \
         patch("backend.brokers.broker_apis.warm_special_sessions_cache", AsyncMock()), \
         patch.object(data_refresh.asyncio, "sleep", stop):
        with pytest.raises(asyncio.CancelledError):
            await data_refresh._task_holiday_refresh()
    return spies, resume, mark, open_time


async def test_mode_on_keeps_the_pnl_sync_and_drops_content_and_calendar():
    spies, resume, mark, open_time = await _run_holiday_task(True, None)
    spies["pnl"].assert_called_once()
    spies["content"].assert_not_called()
    open_time.assert_not_awaited()
    mark.assert_not_awaited()
    resume.assert_not_awaited()


async def test_mode_on_after_the_calendar_activity_resumes_pnl_once():
    spies, resume, _, _ = await _run_holiday_task(True, when(6).date())
    resume.assert_awaited_once()
    spies["pnl"].assert_not_called()


async def test_mode_off_legacy_runs_as_before():
    spies, _, _, open_time = await _run_holiday_task(False, None)
    spies["pnl"].assert_called_once()
    spies["content"].assert_called_once()
    open_time.assert_awaited_once()


@pytest.mark.parametrize("owned", [True, False])
async def test_market_startup_spawn_is_gated(owned):
    spawn = MagicMock()
    with patch.object(market_content, "cycle_owns", AsyncMock(return_value=owned)), \
         patch.object(market_content, "_load_market_from_db", AsyncMock(return_value=None)), \
         patch.object(market_content, "timestamp_indian", return_value=when(6)), \
         patch.object(market_content, "_spawn_daily_content_refresh", spawn):
        await market_content._task_market({})
    assert spawn.call_count == (0 if owned else 1)


@pytest.mark.parametrize("owned", [True, False])
async def test_status_report_tick_is_gated(owned):
    marker = AsyncMock(return_value=when(6).date())
    with patch.object(session_cycle, "cycle_owns", AsyncMock(return_value=owned)), \
         patch.object(session_cycle, "_msr_marker_date", marker), \
         patch("backend.shared.helpers.utils.is_engine_idle", return_value=False):
        await session_cycle._ds_tick_market_status_report(when(6), when(6).date(), [None])
    assert marker.await_count == (0 if owned else 1)


@pytest.mark.parametrize("raw,want", [(None, "off"), ("ON", "on"), ("shadow", "shadow"), ("zz", "off")])
async def test_mode_is_read_once_and_defaults_off(raw, want):
    read = AsyncMock(return_value=raw)
    with patch.object(mode, "marker_fresh", read):
        assert await mode.mode_of("day_start") == want
        assert await mode.cycle_owns("day_start") == (want == "on")
    assert read.await_count == 1


async def test_unreadable_mode_stays_with_legacy():
    with patch.object(mode, "marker_fresh", AsyncMock(side_effect=OSError("db"))):
        assert not await mode.cycle_owns("day_start")


@pytest.mark.parametrize("hour,shift", [(4, 0), (14, 1)])
async def test_since_is_the_first_future_trigger_and_persisted(hour, shift):
    written = AsyncMock()
    with patch.object(mode, "marker_fresh", AsyncMock(return_value=None)), \
         patch("backend.shared.helpers.settings.set_string", written):
        got = await mode.since_of("day_start", lambda d: when(5, 30, d), when(hour))
    assert got == DAY + timedelta(days=shift)
    assert written.await_args.args[:2] == ("market_cycle.day_start_since", got.isoformat())


async def test_mode_rows_survive_the_retired_key_prune():
    from backend.shared.helpers import settings
    assert any("market_cycle.day_start_mode".startswith(p)
               for p in settings._OWNED_OUTSIDE_SEEDS_PREFIXES)


async def test_task_cancels_activity_tasks_and_loads_modes():
    from backend.api.background_tasks import market_cycle_task as task
    eng = MagicMock(self_heal=AsyncMock(), cancel_all=AsyncMock(),
                    heartbeat=AsyncMock(side_effect=asyncio.CancelledError))
    with patch.object(task.market_cycle, "engine", return_value=eng), \
         patch.object(task, "load_modes", AsyncMock(return_value={"day_start": ("off", None)})):
        with pytest.raises(asyncio.CancelledError):
            await task.run_market_cycle()
    eng.self_heal.assert_awaited_once()
    eng.cancel_all.assert_awaited_once()
    assert eng.modes == {"day_start": ("off", None)}


async def test_route_reads_rows_and_resets_only_hard_terminal():
    from backend.api.auth_guard import admin_guard
    from backend.api.routes import market_cycle as route
    cycle = mc.engine().cycle
    eng = mc.Engine(cycle, MemoryStore(Clock()))
    await eng.store.ensure(DAY, [("content_market", "day_start")])
    audit = MagicMock()
    ctl = route.MarketCycleController
    assert admin_guard in ctl.guards
    with patch.object(mc, "engine", return_value=eng), \
         patch.object(cal, "market_day", AsyncMock(return_value="open")), \
         patch.object(route, "write_audit_event", audit):
        body = await ctl.read.fn(None, cycle_date=DAY, days=1)
        act = body["days"][0]["buckets"][0]["activities"][0]
        assert act["key"] == "content_market" and "lease_owner" not in act
        for activity, code in (("nope", 404), ("content_market", 409)):
            with pytest.raises(HTTPException) as e:
                await ctl.reset.fn(None, cycle_date=DAY, activity=activity)
            assert e.value.status_code == code
        row = eng.store.rows[(DAY, "content_market")]
        row.status, row.attempts = "failed", 3
        assert (await ctl.reset.fn(None, cycle_date=DAY, activity="content_market"))["ok"]
    row = eng.store.rows[(DAY, "content_market")]
    assert row.status == "pending" and row.attempts == 0
    audit.assert_called_once()


class _Session:
    def __init__(self, log):
        self.log = log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt):
        self.log.append(str(stmt.compile(dialect=postgresql.dialect())))
        res = MagicMock(spec=["rowcount", "scalars", "scalar_one", "scalar_one_or_none"], rowcount=1)
        res.scalars.return_value.all.return_value = []
        res.scalar_one.return_value = when(6)
        return res

    async def commit(self):
        pass


async def test_db_store_statements_are_conditional():
    sql: list = []
    store = DbStore(lambda: _Session(sql))
    await store.ensure(DAY, [("a", "b")])
    assert "ON CONFLICT DO NOTHING" in sql[-1]
    await store.ensure(DAY, [])
    assert await store.load([DAY]) == {} and await store.now() == when(6)
    await store.claim(DAY, "a", owner="o", max_attempts=2, seen_attempts=0,
                      trigger_at=when(5), now=when(6))
    claim = sql[-1]
    for part in ("status IN", "attempts < ", "attempts = ", "lease_expires_at < now()", "RETURNING"):
        assert part in claim
    await store.update(DAY, "a", {"status": "done"}, expect_status="running", expect_owner="o")
    assert "status IN" in sql[-1] and "lease_owner = " in sql[-1]
    await store.renew([(DAY, "a")], "o")
    assert "lease_expires_at" in sql[-1]
    await store.prune(DAY)
    assert sql[-1].startswith("DELETE FROM market_cycle_runs")


async def test_migration_is_idempotent_ddl_and_wired_into_init_db():
    import inspect
    from backend.api import database
    from backend.api.database_migrations_market_cycle import _migrate_market_cycle_runs
    conn = MagicMock(execute=AsyncMock())
    await _migrate_market_cycle_runs(conn)
    assert all("IF NOT EXISTS" in str(c.args[0]) for c in conn.execute.await_args_list)
    assert "_migrate_market_cycle_runs(conn)" in inspect.getsource(database.init_db)
    assert "MarketCycleRun" in inspect.getsource(database._migrate_create_tables)


@pytest.mark.parametrize("ok", [True, False])
async def test_calendar_refresh_pass_marks_only_a_complete_refresh(ok):
    from backend.api.background_tasks import holiday_calendar as hc
    mark = AsyncMock()
    with patch.object(hc, "_exchanges_to_refresh", return_value=["NSE"]), \
         patch.object(hc, "_refresh_once", AsyncMock(return_value=(ok, 1))), \
         patch.object(hc, "_hr_mark_done", mark), \
         patch.object(hc.exchange_clock, "load_today_open_time", AsyncMock()), \
         patch.object(hc, "_resolve_market_status_today", AsyncMock()), \
         patch.object(hc, "conn_service_enabled", return_value=True), \
         patch("backend.brokers.broker_apis.warm_special_sessions_cache", AsyncMock()):
        assert await hc.calendar_refresh_pass(DAY) == {"NSE": (ok, 1)}
    assert mark.await_count == (1 if ok else 0)


async def test_declared_buckets_and_run_model():
    from backend.api.algo import market_cycle_buckets as buckets
    from backend.api.models_market_cycle import MarketCycleRun
    assert list(buckets.CYCLE.buckets) == ["day_start"]
    assert [c.name for c in MarketCycleRun.__table__.primary_key] == ["cycle_date", "activity"]
