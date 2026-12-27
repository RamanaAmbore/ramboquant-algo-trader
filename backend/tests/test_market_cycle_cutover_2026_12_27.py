"""One owner (the market cycle): the first boot over legacy markers, the P&L marker it
writes for the 05:30 loop, the task wrapper, the admin route, DbStore and the migration."""
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException
from sqlalchemy.dialects import postgresql

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_day_start as ds
from backend.api.algo import market_cycle_eval as ev
from backend.api.algo.market_cycle_store import DbStore, MemoryStore
from backend.api.background_tasks import market_content, session_cycle
from backend.tests.market_cycle_helpers import DAY, Clock, drain, make_engine, when

pytestmark = pytest.mark.asyncio

async def _first_boot(hour, *, idle=False):
    """A first deploy at `hour`: every legacy marker of the day set, empty run table."""
    send, fetch, outlook, news, purge, cal_pass, giveup = (AsyncMock() for _ in range(7))
    eng = make_engine(mc.engine().cycle, clock=Clock(when(hour)))
    with patch.object(ev, "_is_prod", return_value=True), \
         patch.object(cal, "refresh_schedule", AsyncMock()), \
         patch.object(cal, "market_day", AsyncMock(return_value="open")), \
         patch.object(ds, "marker_date", AsyncMock(return_value=DAY)), \
         patch.object(ds, "_row_date", AsyncMock(return_value=(DAY, "ai"))), \
         patch("backend.api.background_tasks.holiday_calendar.calendar_refresh_pass", cal_pass), \
         patch("backend.api.algo.actions_live._action_live_send_market_status", send), \
         patch("backend.shared.helpers.utils.is_engine_idle", return_value=idle), \
         patch.object(market_content, "_perform_market_refresh_once", fetch), \
         patch.object(market_content, "_perform_outlook_refresh_once", outlook), \
         patch.object(market_content, "_dc_news_step", news), \
         patch.object(market_content, "_dc_retention_purge_step", purge), \
         patch.object(market_content, "_dc_giveup", giveup):
        for minute in (0, 1, 2):
            eng.clock.now = when(hour, minute)
            await eng.self_heal(eng.clock.now)
            await drain(eng)
    for body in (send, fetch, outlook, news, cal_pass, giveup):
        body.assert_not_awaited()
    return eng, purge


@pytest.mark.parametrize("hour,idle", [(6, False), (14, False), (23, False), (14, True)])
async def test_first_boot_over_legacy_markers_repeats_nothing_and_alerts_nothing(hour, idle):
    eng, purge = await _first_boot(hour, idle=idle)
    states = {k: r.status for (d, k), r in eng.store.rows.items() if d == DAY}
    assert not {"failed", "missed"} & set(states.values()), states
    assert all(r.alerted_at is None for r in eng.store.rows.values())
    assert (DAY - timedelta(days=1), "calendar_refresh") not in eng.store.rows
    purge.assert_awaited_once()          # no done probe: its own marker makes it a no-op


async def test_self_heal_waits_for_hydration_even_when_it_failed():
    from backend.api.background_tasks import market_cycle_task as task
    order = []

    async def hydrate():
        await asyncio.sleep(0.02)
        order.append("hydrated")
        raise RuntimeError("no db")

    async def heal():
        order.append("healed")

    eng = MagicMock(self_heal=heal, heartbeat=AsyncMock())
    with patch.object(task.market_cycle, "engine", return_value=eng):
        hydration = asyncio.create_task(hydrate())
        await task.run_market_cycle(hydration)
    assert order == ["hydrated", "healed"]


async def test_task_cancels_activity_tasks_on_shutdown():
    from backend.api.background_tasks import market_cycle_task as task
    eng = MagicMock(self_heal=AsyncMock(), cancel_all=AsyncMock(),
                    heartbeat=AsyncMock(side_effect=asyncio.CancelledError))
    with patch.object(task.market_cycle, "engine", return_value=eng):
        with pytest.raises(asyncio.CancelledError):
            await task.run_market_cycle()
    eng.self_heal.assert_awaited_once()
    eng.cancel_all.assert_awaited_once()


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
                await ctl.reset.fn(None, request=MagicMock(), cycle_date=DAY, activity=activity)
            assert e.value.status_code == code
        row = eng.store.rows[(DAY, "content_market")]
        row.status, row.attempts = "failed", 3
        admin = MagicMock()
        admin.state.token_payload = {"sub": "boss", "role": "designated", "user_id": 7}
        assert (await ctl.reset.fn(None, request=admin, cycle_date=DAY, activity="content_market"))["ok"]
    row = eng.store.rows[(DAY, "content_market")]
    assert row.status == "pending" and row.attempts == 0
    audit.assert_called_once()
    actor = audit.call_args.kwargs
    assert (actor["actor_username"], actor["actor_role"], actor["actor_user_id"]) == ("boss", "designated", 7)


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


async def test_declared_buckets_and_run_model():
    from backend.api.algo import market_cycle_buckets as buckets
    from backend.api.models_market_cycle import MarketCycleRun
    assert list(buckets.CYCLE.buckets) == ["day_start"]
    assert [c.name for c in MarketCycleRun.__table__.primary_key] == ["cycle_date", "activity"]
