"""One owner (the market cycle): the first boot over legacy markers, the P&L marker it
writes for the 05:30 loop, the task wrapper, the admin route, DbStore and the table DDL."""
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException
from sqlalchemy.dialects import postgresql

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_start as ds
from backend.api.algo import market_cycle as ev
from backend.api.algo.market_cycle_store import DbStore
from backend.api.background_tasks import market_content
from backend.tests.market_cycle_helpers import (
    DAY, Clock, MemoryStore, drain, make_engine, no_real_sync, when)

pytestmark = pytest.mark.asyncio

async def _first_boot(hour, *, idle=False):
    """A first deploy at `hour`: every legacy marker of the day set, empty run table."""
    send, fetch, outlook, news, purge, cal_pass, giveup = (AsyncMock() for _ in range(7))
    eng = make_engine(mc.engine().cycle, clock=Clock(when(hour)))
    # the P&L chain has no done marker: on a first day it runs (the scripts skip what is
    # current); here it must never launch them for real
    with no_real_sync(), patch.object(ev, "_is_prod", return_value=True), \
         patch.object(cal, "refresh_schedule", AsyncMock()), \
         patch.object(cal, "market_day", AsyncMock(return_value="open")), \
         patch.object(ds, "marker_date", AsyncMock(return_value=DAY)), \
         patch.object(market_content, "_market_needs_refresh_today", AsyncMock(return_value=False)), \
         patch.object(market_content, "_outlook_needs_refresh_today", AsyncMock(return_value=False)), \
         patch.object(market_content, "_market_row_today_info", AsyncMock(return_value=(True, "ai"))), \
         patch("backend.api.routes.news._news_needs_reset_today", AsyncMock(return_value=False)), \
         patch("backend.api.background_tasks.holiday_calendar.calendar_refresh_pass", cal_pass), \
         patch("backend.api.algo.actions_live._action_live_send_market_status", send), \
         patch("backend.shared.helpers.utils.is_engine_idle", return_value=idle), \
         patch.object(market_content, "_perform_market_refresh_once", fetch), \
         patch.object(market_content, "_perform_outlook_refresh_once", outlook), \
         patch.object(market_content, "_perform_news_refresh_once", news), \
         patch.object(market_content, "_dc_retention_purge_step", purge), \
         patch.object(market_content, "_dc_giveup", giveup):
        for minute in (0, 1, 2, 3):   # the close-price tasks take slots too (#141)
            eng.clock.now = when(hour, minute)
            await eng.self_heal(eng.clock.now)
            await drain(eng)
    for body in (send, fetch, outlook, news, cal_pass, giveup):
        body.assert_not_awaited()
    return eng, purge


@pytest.mark.parametrize("hour,idle", [(6, False), (14, False), (23, False), (14, True)])
async def test_first_boot_over_legacy_markers_repeats_nothing_and_alerts_nothing(hour, idle):
    eng, purge = await _first_boot(hour, idle=idle)
    # after 22:00 the syncs are recorded missed, without an alert (#138)
    quiet = {"pnl_kite", "pnl_dhan"} if hour >= 22 else set()
    # #134: a start-up never warms the sparklines; a warm past its window is recorded
    # missed, without an alert
    quiet |= {"sparkline_warm_nonmcx", "sparkline_warm_mcx"}
    quiet |= {"nonmcx_snapshot"}     # #135: the probe fires only at its minute; no alert
    states = {k: r.status for (d, k), r in eng.store.rows.items() if d == DAY and k not in quiet}
    assert not {"failed", "missed"} & set(states.values()), states
    assert all(r.alerted_at is None for (_, k), r in eng.store.rows.items() if k not in quiet)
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

    eng = MagicMock(self_heal=heal, heartbeat=AsyncMock(), cycle=mc.engine().cycle)
    with patch.object(task.market_cycle, "engine", return_value=eng):
        hydration = asyncio.create_task(hydrate())
        await task.run_market_cycle({"market_hydration": hydration})
    assert order == ["hydrated", "healed"]


async def test_task_cancels_running_tasks_on_shutdown():
    from backend.api.background_tasks import market_cycle_task as task
    eng = MagicMock(self_heal=AsyncMock(), cancel_all=AsyncMock(),
                    heartbeat=AsyncMock(side_effect=asyncio.CancelledError),
                    cycle=mc.engine().cycle)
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
    await eng.store.ensure(DAY, [("content_market", "0530-all-start")])
    audit = MagicMock()
    ctl = route.MarketCycleController
    assert admin_guard in ctl.guards
    with patch.object(mc, "engine", return_value=eng), \
         patch.object(cal, "market_day", AsyncMock(return_value="open")), \
         patch.object(route, "write_audit_event", audit):
        body = await ctl.read.fn(None, cycle_date=DAY, days=1)
        act = body["days"][0]["stages"][0]["tasks"][0]
        assert act["key"] == "content_market"
        for task, code in (("nope", 404), ("content_market", 409)):
            with pytest.raises(HTTPException) as e:
                await ctl.reset.fn(None, request=MagicMock(), cycle_date=DAY, task=task)
            assert e.value.status_code == code
        row = eng.store.rows[(DAY, "content_market")]
        row.status, row.attempts = "failed", 3
        admin = MagicMock()
        admin.state.token_payload = {"sub": "boss", "role": "designated", "user_id": 7}
        assert (await ctl.reset.fn(None, request=admin, cycle_date=DAY, task="content_market"))["ok"]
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
        return res

    async def commit(self):
        pass


async def test_db_store_statements_are_conditional():
    sql: list = []
    store = DbStore(lambda: _Session(sql), code="IN")
    await store.ensure(DAY, [("a", "b")])
    assert "ON CONFLICT DO NOTHING" in sql[-1]
    await store.ensure(DAY, [])
    assert await store.load([DAY]) == {}
    await store.claim(DAY, "a", max_attempts=2, seen_attempts=0,
                      trigger_at=when(5), now=when(6))
    claim = sql[-1]
    for part in ("status IN", "attempts < ", "attempts = ", "RETURNING"):
        assert part in claim
    await store.update(DAY, "a", {"status": "done"}, expect_status="running")
    assert "market_cycle_runs.status = " in sql[-1]


async def test_the_table_is_built_complete_by_create_all():
    import inspect
    from sqlalchemy.schema import CreateIndex, CreateTable
    from backend.api import database
    from backend.api.models_market_cycle import MarketCycleRun
    table = MarketCycleRun.__table__
    ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
    assert "resume_at" in ddl and "interruptions" in ddl and "lease" not in ddl
    indexes = sorted(str(CreateIndex(i).compile(dialect=postgresql.dialect())) for i in table.indexes)
    assert "WHERE status IN" in indexes[0] and "cycle_date DESC" in indexes[1]
    assert "MarketCycleRun" in inspect.getsource(database._migrate_create_tables)


async def test_declared_stages_and_run_model():
    from backend.api.algo import market_cycle_stages as stages
    from backend.api.models_market_cycle import MarketCycleRun
    assert list(stages.CYCLE.stages) == ["0530-all-start", "0800-all-open", "1530-nse-close", "1545-nfo-close",
                                  "1700-cds-close",
                                         "2330-mcx-close", "0200-all-maint"]
    assert [c.name for c in MarketCycleRun.__table__.primary_key] == ["cycle_code", "cycle_date", "task"]
