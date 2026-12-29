"""#136: the `0200-all-maint` stage over the real engine and the real task declarations.
The bodies are replaced by recorders; a restart is a new engine over the same run table.
`DAY` (Monday 28 Dec) is the cycle date, so its maintenance is due from 02:00 on the 29th."""
import asyncio
import copy
from dataclasses import replace
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api import database
from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo.market_cycle_types import ALWAYS
from backend.api.background_tasks import (
    data_refresh, market_content, ops_tasks, perf_snapshot, post_market, retention)
from backend.api.routes import news
from backend.tests.market_cycle_helpers import (
    DAY, IST, Clock, MemoryStore, make_engine, minutes, row, tick, when)

pytestmark = pytest.mark.asyncio

NEXT, AFTER = DAY + timedelta(days=1), DAY + timedelta(days=2)
# task -> (module, function it calls, minutes after 02:00)
TASKS = {
    "monthly_statement": (post_market, "_run_monthly_statement_once", 0),
    "app_messages_prune": (post_market, "_prune_app_messages_once", 30),
    "hedge_proxy_regression": (data_refresh, "_hedge_proxy_regression_once", 30),
    "sim_cleanup": (ops_tasks, "_sim_cleanup_once", 60),
    "purge_persistence": (retention, "_purge_persistence_caches_once", 70),
    "mcp_audit_cleanup": (ops_tasks, "_mcp_audit_cleanup_once", 75),
    "purge_audit_log": (retention, "_purge_audit_log_once", 80),
    "purge_visitor_log": (retention, "_purge_visitor_log_once", 85),
    "purge_impersonation_events": (retention, "_purge_impersonation_events_once", 90),
    "purge_admin_email_events": (retention, "_purge_admin_email_events_once", 95),
    "purge_sparkline_rows": (retention, "_purge_sparkline_rows_once", 100),
    "news_retention_purge": (market_content, "_dc_retention_purge_step", 105),
    "market_cycle_prune": (retention, "_purge_market_cycle_runs_once", 110),
    "perf_snapshot": (perf_snapshot, "_perf_snapshot_once", 120),
    "purge_perf_snapshots": (perf_snapshot, "_purge_perf_snapshots_once", 125),
}
IDLE_GATED = {"monthly_statement", "app_messages_prune"}


def maint_cycle():
    """The process cycle reduced to the maintenance tasks (the night sparkline warm in the
    same stage is a session task, tested in test_market_cycle_session_2026_12_29.py)."""
    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {k: t for k, t in cycle.tasks.items()
                   if t.stage == "0200-all-maint" and k != "sparkline_warm_night"}
    return cycle


class Bodies:
    def __init__(self):
        self.runs, self.alerts, self.fail, self.hang = Counter(), Counter(), set(), set()
        self.idle, self.news_done = False, False

    def fake(self, key):
        async def body(*args):
            self.runs[key] += 1
            if key in self.hang:
                await asyncio.Event().wait()
            if key in self.fail:
                raise RuntimeError("down")
            if key == "monthly_statement":
                args[0]["monthly_done"] = True
            if key == "news_retention_purge":
                self.news_done = True
        return body


@pytest.fixture
def bodies():
    b = Bodies()

    async def news_needed():
        return not b.news_done

    patches = [patch.object(mod, fn, b.fake(key)) for key, (mod, fn, _) in TASKS.items()]
    patches += [
        patch.object(news, "_news_retention_purge_needed", news_needed),
        patch.object(cal, "refresh_schedule", AsyncMock()),
        patch.object(mc, "_is_prod", return_value=True),
        patch("backend.shared.helpers.utils.is_engine_idle", lambda: b.idle),
        patch.object(mc, "MAX_CONCURRENT", 20),
        patch.object(mc.mlog, "alert", lambda row, **k: b.alerts.update([row.task])),
    ]
    for p in patches:
        p.start()
    yield b
    for p in reversed(patches):
        p.stop()


def boot_engine(store=None):
    return make_engine(maint_cycle(), clock=Clock(), store=store)


def at(day, h, m=0):
    return when(h, m, day)


async def test_the_stage_declares_every_replaced_loop_and_none_waits_for_another():
    tasks = maint_cycle().tasks
    assert set(tasks) == set(TASKS)
    for key, task in tasks.items():
        assert not task.needs and not task.after and task.catchup is ALWAYS, key
        assert task.at(DAY) == at(NEXT, 2) + timedelta(minutes=TASKS[key][2]), key
    assert [k for k, t in tasks.items() if t.gate] == sorted(IDLE_GATED, key=list(tasks).index)
    mc.engine().cycle.finalize()


async def test_a_running_server_starts_each_task_at_its_old_clock_time(bodies):
    eng = boot_engine()
    seen = {}
    await tick(eng, at(NEXT, 1, 55), boot=True)
    before = Counter(bodies.runs)                      # yesterday's catch-up
    for now in minutes(at(NEXT, 1, 56), at(NEXT, 4, 30)):
        for key in await tick(eng, now):
            seen[key] = now
    assert seen == {k: at(NEXT, 2) + timedelta(minutes=v[2]) for k, v in TASKS.items()}
    assert all(bodies.runs[k] - before[k] == 1 for k in TASKS) and not bodies.alerts


@pytest.mark.parametrize("day,hour,minute,missed", [
    (NEXT, 5, 0, set()), (NEXT, 5, 31, set()), (NEXT, 7, 59, set()),
    (NEXT, 10, 0, {"perf_snapshot"}), (NEXT, 23, 59, {"perf_snapshot"}),
])
async def test_a_restart_after_a_missed_night_runs_each_task_once(bodies, day, hour, minute,
                                                                  missed):
    eng = boot_engine()
    await tick(eng, at(day, hour, minute), boot=True, passes=3)
    for key in TASKS:
        cycle_day_row = eng.store.rows.get((DAY, key))
        ran = cycle_day_row is not None and cycle_day_row.status == "done"
        due = TASKS[key][2] <= (hour - 2) * 60 + minute
        assert ran == (due and key not in missed), key
    ran = Counter(bodies.runs)
    again = boot_engine(eng.store)                      # a second restart runs nothing
    await tick(again, at(day, hour, minute), boot=True, passes=3)
    assert bodies.runs == ran and not bodies.alerts


@pytest.mark.parametrize("hour,minute,done", [(1, 59, 0), (2, 0, 1), (3, 10, 5)])
async def test_a_restart_inside_the_night_runs_only_what_is_due(bodies, hour, minute, done):
    eng = boot_engine()
    await tick(eng, at(NEXT, hour, minute), boot=True, passes=3)
    ran = {k for k in TASKS if (r := eng.store.rows.get((DAY, k))) and r.status == "done"}
    assert ran == {k for k, v in TASKS.items() if v[2] <= (hour - 2) * 60 + minute}
    assert len(ran) == done
    await tick(boot_engine(eng.store), at(NEXT, 4, 30), boot=True, passes=3)
    assert all(row(eng, k).status == "done" and row(eng, k).attempts == 1 for k in TASKS)


async def test_after_midnight_two_days_later_the_old_night_is_dropped_quietly(bodies):
    eng = boot_engine()
    await tick(eng, at(AFTER, 0, 30), boot=True, passes=3)
    assert not [k for k in TASKS if (DAY, k) in eng.store.rows]
    assert not bodies.runs and not bodies.alerts


async def test_a_task_cut_by_a_restart_runs_once_more_and_the_others_do_not(bodies):
    bodies.hang.add("purge_audit_log")
    eng = boot_engine()
    eng.clock.now = at(NEXT, 4, 30)
    await eng.self_heal(eng.clock.now)
    for _ in range(5):
        await asyncio.sleep(0)
    assert row(eng, "purge_audit_log").status == "running"
    before = Counter(bodies.runs)
    await eng.cancel_all()
    bodies.hang.clear()
    await tick(boot_engine(eng.store), at(NEXT, 4, 31), boot=True, passes=3)
    assert row(eng, "purge_audit_log").status == "done"
    assert bodies.runs - before == Counter({"purge_audit_log": 1})


async def test_a_failing_purge_retries_and_holds_nothing_else(bodies):
    bodies.fail.add("purge_persistence")
    eng = boot_engine()
    await tick(eng, at(NEXT, 4, 30), boot=True, passes=3)
    assert row(eng, "purge_persistence").status == "waiting"
    assert all(row(eng, k).status == "done" for k in TASKS if k != "purge_persistence")
    bodies.fail.clear()
    await tick(eng, at(NEXT, 5, 1))
    assert row(eng, "purge_persistence").status == "done" and not bodies.alerts


async def test_an_idle_dev_engine_holds_only_the_two_former_cron_tasks(bodies):
    bodies.idle = True
    eng = boot_engine()
    await tick(eng, at(NEXT, 4, 30), boot=True, passes=3)
    assert {k for k in TASKS if row(eng, k).status == "waiting"} == IDLE_GATED
    assert all(row(eng, k).status == "done" for k in set(TASKS) - IDLE_GATED)
    bodies.idle = False
    await tick(eng, at(NEXT, 6))
    assert all(row(eng, k).status == "done" for k in TASKS) and not bodies.alerts


async def test_a_news_purge_that_left_no_marker_is_not_done(bodies):
    async def swallowed():
        bodies.runs["news_retention_purge"] += 1        # failure logged inside, no marker

    eng = boot_engine()
    with patch.object(market_content, "_dc_retention_purge_step", swallowed):
        await tick(eng, at(NEXT, 4, 30), boot=True, passes=3)
    assert row(eng, "news_retention_purge").status == "waiting"
    await tick(eng, at(NEXT, 5, 1))
    assert row(eng, "news_retention_purge").status == "done"


async def test_the_statement_of_a_month_end_night_is_for_the_month_that_ended():
    """Cycle date 31 December runs at 02:00 on 1 January: the period is December."""
    day = datetime(2026, 12, 31).date()
    now = datetime(2027, 1, 1, 2, 0, tzinfo=IST)
    users, sent = [MagicMock(id=7)], []
    results = [users, []]

    @asynccontextmanager
    async def session():
        s = MagicMock()

        async def execute(*a):
            found = MagicMock()
            found.scalars.return_value.all.return_value = results.pop(0)
            return found

        s.execute = execute
        yield s

    async def send(user, year, month):
        sent.append((user.id, year, month))

    cycle = maint_cycle()
    cycle.tasks = {"monthly_statement": cycle.tasks["monthly_statement"]}
    eng = make_engine(cycle, clock=Clock())
    with patch.object(cal, "refresh_schedule", AsyncMock()), \
            patch.object(database, "async_session", session), \
            patch.object(post_market, "timestamp_indian", lambda: now), \
            patch.object(post_market, "_send_one_monthly_statement", send), \
            patch("backend.shared.helpers.utils.is_engine_idle", lambda: False), \
            patch("backend.shared.helpers.utils.is_enabled", lambda *a: True), \
            patch("backend.shared.helpers.settings.get_bool", lambda *a, **k: True):
        await tick(eng, now, boot=True)
    assert sent == [(7, 2026, 12)] and row(eng, "monthly_statement", day).status == "done"


@pytest.mark.parametrize("hour,minute", [(5, 36), (8, 50)])
async def test_after_a_missed_night_todays_tasks_start_before_the_catch_up(hour, minute):
    """Full registry, the real cap of 3: the night's catch-up never delays the morning."""
    started = []

    def body(key):
        async def run(ctx):
            started.append(key)
        return run

    full = mc.engine().cycle
    cycle = copy.copy(full)
    cycle.tasks = {k: replace(t, run=body(k), done=None, gate=None, covered=None, prod_only=False)
                   for k, t in full.tasks.items()}
    eng = make_engine(cycle, clock=Clock())
    with patch.object(cal, "refresh_schedule", AsyncMock()), \
            patch.object(cal, "market_day", AsyncMock(return_value="open")):
        await tick(eng, at(NEXT, hour, minute), boot=True, passes=30)
    morning = ["calendar_refresh", "content_market", "content_news", "market_status_report",
               "price_fill"]
    first_maint = min(started.index(k) for k in TASKS if k in started)
    assert max(started.index(k) for k in morning) < first_maint, started
    assert set(TASKS) - {"perf_snapshot"} <= set(started)
