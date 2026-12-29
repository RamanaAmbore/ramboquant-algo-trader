"""S6 (#138): what the daily P&L sync does, when. Written and first run against the legacy
scheduler (the 05:30 spawn and its session-roll gate); only the adapter (`drive`, `fakes`,
`pnl_cycle`) and the expectations marked CHANGED differ after the market cycle took over."""
from __future__ import annotations

import asyncio
import copy
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import entry_baseline_reconcile as ebr
from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo.market_cycle_types import CLOSED, OPEN
from backend.api.background_tasks import pnl_sync as ps
from backend.tests.market_cycle_helpers import make_engine, tick

pytestmark = pytest.mark.asyncio

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 28)                       # a Monday


def at(h, m=0, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


@dataclass
class Day:
    """What one day did. `script` maps a step to the results of its successive runs."""
    script: dict = field(default_factory=dict)
    marker_at: "datetime | None" = field(default_factory=lambda: at(8))
    events: list = field(default_factory=list)          # (datetime, step)
    now: datetime = None
    prod: bool = True
    hang: set = field(default_factory=set)              # steps whose next run never returns
    eng: object = None

    def record(self, name: str) -> bool:
        self.events.append((self.now, name))
        left = self.script.get(name)
        return left.pop(0) if left else True

    def names(self):
        return [n for _, n in self.events]

    def times(self, name):
        return [t.strftime("%H:%M") for t, n in self.events if n == name]

    def first(self, name):
        return self.names().index(name)


def step_name(argv):
    line = " ".join(argv)
    if "kite_console_pnl_sync" in line:
        return "kite"
    return "derive" if "derive-pnl" in line else "dhan"


def fakes(world: Day, stack: ExitStack):
    async def step(label, argv, *, root, timeout_s=None):
        name = step_name(argv)
        ok = world.record(name)
        if name in world.hang:
            world.hang.discard(name)
            await asyncio.Event().wait()
        return ok

    async def baseline():
        world.record("baseline")

    async def gap():
        world.record("gap")

    async def stale():
        world.record("stale")

    async def market_day(d, _exchange):
        return CLOSED if d.weekday() > 4 else OPEN

    for p in (patch.object(ps, "_run_pnl_sync_step", step),
              patch.object(ebr, "run_entry_baseline_reconciliation", baseline),
              patch.object(ps, "_check_tradebook_month_coverage_gap", gap),
              patch.object(ps, "_check_pnl_sync_staleness", stale),
              patch.object(mc, "_is_prod", lambda: world.prod),
              patch.object(cal, "market_day", market_day),
              patch.object(cal, "refresh_schedule", AsyncMock())):
        stack.enter_context(p)


def pnl_cycle(world: Day):
    """The process cycle reduced to the 08:00 stage. The marker lands at `marker_at`
    (its own body and probe are covered by the 0800 tests)."""
    async def open_gate(ctx):
        return world.marker_at is not None and ctx.now >= world.marker_at

    async def nothing(ctx):
        return None

    cycle = copy.copy(mc.engine().cycle)
    cycle.tasks = {k: t for k, t in cycle.tasks.items() if t.stage == "0800-all-open"}
    cycle.tasks["prev_close_marker"] = replace(
        cycle.tasks["prev_close_marker"], run=nothing, done=None, gate=open_gate)
    cycle.tasks["draft_sweep"] = replace(cycle.tasks["draft_sweep"], run=nothing)
    return cycle


async def drive(world: Day, start: datetime, *, until: "datetime | None" = None,
                eng=None) -> Day:
    """One engine pass a minute (a restart when no engine is handed in)."""
    until = until or at(23, 59, start.date())
    with ExitStack() as stack:
        fakes(world, stack)
        boot, eng = eng is None, eng or make_engine(pnl_cycle(world))
        world.eng = eng
        world.now = start
        while world.now <= until:
            await tick(eng, world.now, passes=4, boot=boot)
            boot = False
            world.now += timedelta(minutes=1)
    return world


def restarted(world: Day):
    """A new process over the same run table."""
    return make_engine(pnl_cycle(world), store=world.eng.store)


def half_hours_apart(w: Day, name: str, count: int) -> bool:
    """`count` runs, 30 min apart (one minute of pass spacing allowed)."""
    ran = [t for t, n in w.events if n == name]
    gaps = [(b - a) for a, b in zip(ran, ran[1:])]
    return len(ran) == count and all(timedelta(minutes=30) <= g <= timedelta(minutes=31)
                                     for g in gaps)


ALL = {"kite", "baseline", "gap", "dhan", "derive", "stale"}


async def test_a_healthy_day_runs_every_step_once_in_dependency_order():
    w = await drive(Day(), at(5, 30))
    assert sorted(w.names()) == sorted(ALL)
    assert w.first("kite") < w.first("baseline") and w.first("kite") < w.first("gap")
    assert w.first("dhan") < w.first("derive")
    assert w.first("stale") > max(w.first("kite"), w.first("dhan"))


async def test_nothing_starts_before_the_previous_close_marker():
    w = await drive(Day(marker_at=at(9, 40)), at(5, 30))
    assert min(t for t, _ in w.events) >= at(9, 40) and set(w.names()) == ALL


async def test_a_day_without_a_close_reset_runs_nothing():
    w = await drive(Day(marker_at=None), at(5, 30))
    assert w.events == []


async def test_a_start_after_the_deadline_syncs_nothing():
    w = await drive(Day(), at(22, 5))
    # CHANGED: the baseline reconcile and the two checks still run, with no source sync
    # (the legacy cycle ran nothing at all)
    assert sorted(w.names()) == ["baseline", "gap", "stale"]


async def test_kite_is_tried_five_times_half_an_hour_apart():
    w = await drive(Day(script={"kite": [False] * 9}), at(5, 30))
    assert half_hours_apart(w, "kite", 5) and w.times("kite")[0] == "08:00"
    # the other sources never wait for the retries
    assert w.times("dhan") == ["08:00"] and w.times("derive") == ["08:00"]
    # gap check and staleness watchdog still happen when Kite failed
    assert w.names().count("gap") == 1 and w.names().count("stale") == 1
    assert w.first("stale") > max(i for i, n in enumerate(w.names()) if n == "kite")
    assert w.names().count("baseline") == 1


async def test_a_late_kite_success_stops_the_retries():
    w = await drive(Day(script={"kite": [False, False, True]}), at(5, 30))
    assert half_hours_apart(w, "kite", 3)
    # CHANGED: once, after the success (the legacy cycle also ran it after attempt 1)
    assert w.names().count("baseline") == 1 and w.names().count("gap") == 1
    assert w.names().count("stale") == 1


async def test_a_failed_dhan_sync_is_not_retried():
    w = await drive(Day(script={"dhan": [False] * 9}), at(5, 30))
    # CHANGED: derive-pnl needs a successful Dhan sync (it used to run best-effort)
    assert w.names().count("dhan") == 1 and w.names().count("derive") == 0
    assert w.names().count("kite") == 1 and w.names().count("stale") == 1


# -- restart and day rules (market cycle only) -----------------------------------
async def test_dev_and_closed_days_run_nothing():
    assert (await drive(Day(prod=False), at(5, 30))).events == []
    saturday = date(2026, 12, 26)
    assert (await drive(Day(marker_at=at(8, day=saturday)), at(8, day=saturday))).events == []


async def test_a_terminally_failed_kite_login_is_never_repeated_by_a_restart():
    w = await drive(Day(script={"kite": [False] * 99}), at(7, 55), until=at(10, 30))
    assert w.names().count("kite") == 5 and w.eng.store.rows[(DAY, "pnl_kite")].status == "failed"
    for h in (11, 14, 21):
        await drive(w, at(h), until=at(h, 3), eng=restarted(w))
    assert w.names().count("kite") == 5 and w.names().count("stale") == 1


async def test_a_restart_between_retries_keeps_the_attempt_count():
    w = await drive(Day(script={"kite": [False] * 99}), at(7, 55), until=at(8, 45))
    assert half_hours_apart(w, "kite", 2)
    await drive(w, at(8, 46), until=at(12), eng=restarted(w))
    assert half_hours_apart(w, "kite", 5), w.times("kite")
    assert w.names().count("dhan") == 1 and w.names().count("derive") == 1


@pytest.mark.parametrize("cut", [at(7, 30), at(8, 0), at(8, 1), at(8, 2), at(9, 0),
                                 at(12, 0), at(21, 59), at(23, 0)])
async def test_a_restart_never_runs_a_finished_step_again(cut):
    w = await drive(Day(), at(5, 30), until=cut)
    await drive(w, cut + timedelta(minutes=1), until=at(23, 30), eng=restarted(w))
    if cut < at(22):
        assert sorted(w.names()) == sorted(ALL), w.names()


async def test_no_retry_and_no_late_start_at_or_after_the_deadline():
    w = await drive(Day(marker_at=at(20, 50), script={"kite": [False] * 99}), at(20, 45))
    assert half_hours_apart(w, "kite", 3) and w.times("kite")[0] == "20:50"
    late = await drive(Day(marker_at=at(22, 1)), at(22, 0))
    assert not {"kite", "dhan", "derive"} & set(late.names()), late.names()


async def test_yesterdays_unrun_sync_is_not_caught_up_today():
    w = await drive(Day(marker_at=None), at(5, 30))
    tue = DAY + timedelta(days=1)
    w.marker_at = at(8, day=tue)
    await drive(w, at(6, day=tue), until=at(9, day=tue), eng=restarted(w))
    assert [t.date() for t, n in w.events if n == "kite"] == [tue]


async def test_a_step_that_failed_alerts_once_and_an_exhausted_kite_alerts_once():
    raised = []
    with patch.object(mc.mlog, "alert", lambda row, **k: raised.append(row.task)):
        await drive(Day(script={"kite": [False] * 99, "dhan": [False]}), at(7, 55),
                    until=at(11))
    # dhan's own step already logged its CRITICAL
    assert raised == ["pnl_kite"]


async def test_pnl_only_failures_still_reconcile_the_entry_baseline():
    """The script exits non-zero when only the pnl report failed, with the tradebook marker
    advanced; the baseline gates itself on that marker and must still run."""
    w = await drive(Day(script={"kite": [False] * 99}), at(7, 55), until=at(11))
    assert w.eng.store.rows[(DAY, "pnl_kite")].status == "failed"
    assert w.names().count("baseline") == 1


async def test_a_restart_in_the_middle_of_the_kite_step_resumes_it():
    w = Day(hang={"kite"}, now=at(8))
    with ExitStack() as stack:
        fakes(w, stack)
        w.eng = make_engine(pnl_cycle(w))
        await tick(w.eng, at(8), boot=True)                 # the marker
        w.now = w.eng.clock.now = at(8, 1)
        await w.eng.reconcile(w.now)                        # kite and dhan start
        await asyncio.sleep(0.05)
        assert w.names().count("kite") == 1 and "dhan" in w.names()
        await w.eng.cancel_all()                            # shutdown cuts the Kite step
    cut = w.eng.store.rows[(DAY, "pnl_kite")]
    assert (cut.status, cut.attempts, cut.interruptions) == ("waiting", 0, 1), cut
    await drive(w, at(8, 2), until=at(8, 20), eng=restarted(w))
    row = w.eng.store.rows[(DAY, "pnl_kite")]
    assert (row.status, row.attempts) == ("done", 1) and w.names().count("kite") == 2
    assert w.names().count("dhan") == 1 and w.names().count("derive") == 1


async def test_a_dhan_step_cut_until_it_fails_is_alerted():
    raised = []
    w = Day(now=at(8))
    with ExitStack() as stack, patch.object(mc.mlog, "alert",
                                            lambda row, **k: raised.append(row.task)):
        fakes(w, stack)
        eng = w.eng = make_engine(pnl_cycle(w))
        await tick(eng, at(8), boot=True)
        for minute in (1, 2, 3):                            # three interrupted attempts
            w.hang.add("dhan")
            w.now = eng.clock.now = at(8, minute)
            await eng.self_heal(w.now) if minute == 1 else await eng.reconcile(w.now)
            await asyncio.sleep(0.05)
            await eng.cancel_all()
            eng = w.eng = restarted(w)
        await tick(eng, at(8, 4), boot=True, passes=4)
    assert eng.store.rows[(DAY, "pnl_dhan")].status == "failed"
    assert raised == ["pnl_dhan"], raised


async def test_a_sync_that_never_started_raises_no_alert():
    raised = []
    with patch.object(mc.mlog, "alert", lambda row, **k: raised.append(row.task)):
        await drive(Day(), at(22, 5))
        await drive(Day(marker_at=None), at(21, 55))
    assert raised == []


def test_every_pnl_task_is_prod_only_on_nse_days_with_a_time_limit():
    tasks = mc.engine().cycle.tasks
    names = ["pnl_kite", "entry_baseline", "pnl_dhan", "pnl_dhan_derive",
             "tradebook_gap_check", "pnl_sync_done"]
    for n in names:
        t = tasks[n]
        assert t.prod_only and t.days == "nse_open" and t.limit_s and not t.catchup.boot, n
        assert t.needs, n
    assert tasks["pnl_kite"].limit_s > ps._PNL_SYNC_KITE_STEP_TIMEOUT_S
    assert tasks["pnl_dhan"].limit_s > ps._PNL_SYNC_STEP_TIMEOUT_S
