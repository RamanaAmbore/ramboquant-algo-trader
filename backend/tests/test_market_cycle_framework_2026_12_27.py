"""Market cycle framework: declaration checks, states, dependencies, retry, single
flight, restart, orphan reaping, alerts, the log line and the market-day function."""
import asyncio
import logging
import re
from datetime import time as dtime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo.market_cycle_log import fmt_task
from backend.api.algo.market_cycle_store import reset_values
from backend.api.algo.market_cycle_stages import MCX_OPEN, NSE_OPEN
from backend.api.algo.market_cycle_types import (
    EVERY_DAY, ALWAYS, CATCHUPS, NEVER_REPEAT, IN_WINDOW, LATE_ONCE, Cycle, NotApplicableNow, next_day, offset)
from backend.tests.market_cycle_helpers import (at, in_cycle,
    DAY, Capture, cycle_with, declare_task, drain, catchup, make_engine, row, tick, when)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _env():
    with patch.object(mc, "_is_prod", return_value=True), \
         patch.object(cal, "refresh_schedule", AsyncMock()):
        yield


class Job:
    def __init__(self, fail=0, result=None, sets_done=True):
        self.calls, self.fail, self.result, self.sets_done = 0, fail, result, sets_done
        self.marked = False

    async def run(self, ctx):
        self.calls += 1
        if self.calls <= self.fail:
            raise RuntimeError("boom")
        self.marked = self.sets_done
        return self.result

    async def done(self, d):
        return self.marked


def declare(c, key, job, *, stage="b1", **kw):
    kw.setdefault("done", job.done)
    declare_task(c, key, stage=stage, **kw)(job.run)
    return job


async def test_pending_before_trigger_then_runs_once_in_dependency_order():
    c, order = cycle_with(), []

    def rec(name):
        j = Job()
        real = j.run

        async def run(ctx):
            order.append(name)
            return await real(ctx)
        j.run = run
        return j

    a, b = rec("a"), rec("b")
    declare(c, "a", a)
    declare(c, "b", b, needs=["a"])
    eng = make_engine(c)
    await tick(eng, when(5, 0))
    assert order == [] and row(eng, "a").status == "pending"
    await tick(eng, when(6), passes=3)
    await tick(eng, when(6, 1), passes=3)
    assert order == ["a", "b"] and row(eng, "b").status == "done"


async def test_reconcile_twice_and_racing_passes_start_a_long_run_once():
    c, gate = cycle_with(), asyncio.Event()
    calls = []

    async def run(ctx):
        calls.append(1)
        await gate.wait()

    declare_task(c, "slow")(run)
    eng = make_engine(c)
    other = make_engine(c, clock=eng.clock, store=eng.store)     # a second process
    await asyncio.gather(eng.reconcile(when(6)), eng.reconcile(when(6)), other.reconcile(when(6)))
    await asyncio.sleep(0)
    assert len(calls) == 1
    gate.set()
    await drain(eng)
    await drain(other)
    await tick(eng, when(6, 1))
    assert len(calls) == 1 and row(eng, "slow").status == "done"


async def test_claim_refuses_a_stale_attempt_count():
    c = cycle_with()
    declare(c, "a", Job(), of=catchup(attempts=3, interval_s=60))
    eng = make_engine(c)
    await eng.store.ensure(DAY, [("a", "b1")])
    kw = dict(max_attempts=3, trigger_at=when(5, 30), now=when(6))
    assert await eng.store.claim(DAY, "a", seen_attempts=1, **kw) is None
    assert await eng.store.claim(DAY, "a", seen_attempts=0, **kw) == 1
    assert await eng.store.claim(DAY, "a", seen_attempts=1, **kw) is None     # running


async def test_retry_interval_counts_from_the_end_and_terminal_failure_survives_restarts():
    c = cycle_with()
    job = declare(c, "a", Job(fail=99), of=catchup(attempts=2, interval_s=1800))
    child = declare(c, "b", Job(), needs=["a"])
    eng = make_engine(c)
    with Capture() as log:
        await tick(eng, when(6))
        assert row(eng, "a").status == "waiting" and row(eng, "a").wait_reason == "retry"
        await tick(eng, when(6, 29))
        assert job.calls == 1
        await tick(eng, when(6, 31))
        assert job.calls == 2 and row(eng, "a").status == "failed"
        for minute in (32, 40, 50):       # three restarts
            restarted = make_engine(c, clock=eng.clock, store=eng.store)
            await tick(restarted, when(6, minute), passes=2, boot=True)
    assert job.calls == 2 and child.calls == 0
    assert row(eng, "b").status == "blocked" and row(eng, "b").blocked_by == "a"
    critical = log.at(logging.CRITICAL)
    assert len(critical) == 1 and "task=a" in critical[0] and "blocks=b" in critical[0]


async def test_hung_run_times_out_and_consumes_an_attempt():
    c = cycle_with()

    async def run(ctx):
        await asyncio.sleep(30)

    declare_task(c, "hang", of=catchup(timeout_s=0.05))(run)
    eng = make_engine(c)
    await tick(eng, when(6))
    r = row(eng, "hang")
    assert r.status == "failed" and r.attempts == 1 and "timeout" in r.last_error


async def test_run_without_marker_is_a_failure():
    c = cycle_with()
    declare(c, "a", Job(sets_done=False))
    eng = make_engine(c)
    await tick(eng, when(6))
    assert "done marker is not set" in row(eng, "a").last_error


async def test_marker_written_elsewhere_wins_over_the_row():
    c = cycle_with()
    job = declare(c, "a", Job(fail=1), of=catchup(attempts=3, interval_s=1800))
    eng = make_engine(c)
    await tick(eng, when(6))
    job.marked = True                       # a CLI / subprocess wrote the marker
    await tick(eng, when(6, 5))
    assert row(eng, "a").status == "done" and job.calls == 1


async def test_unreadable_marker_blocks_the_run_and_alerts_after_ten_minutes():
    c = cycle_with()
    job = Job()

    async def done(d):
        raise OSError("db down")

    declare(c, "a", job, done=done)
    eng = make_engine(c)
    with Capture() as log:
        await tick(eng, when(6))
        await tick(eng, when(6, 9))
        early = len(log.at(logging.CRITICAL))
        await tick(eng, when(6, 11))
        await tick(eng, when(6, 12))
    assert job.calls == 0 and row(eng, "a").wait_reason == "unknown_marker"
    assert early == 0 and len(log.at(logging.CRITICAL)) == 1


async def test_not_applicable_consumes_no_attempt_never_alerts_and_propagates():
    c = cycle_with()
    a = declare(c, "a", Job(result=NotApplicableNow("quota"), sets_done=False),
                of=catchup(attempts=3, interval_s=1800))
    b = declare(c, "b", Job(), needs=["a"])
    d = declare(c, "d", Job(), after=["a", "b"])
    eng = make_engine(c)
    with Capture() as log:
        await tick(eng, when(6), passes=3)
        await tick(eng, when(6, 10), passes=2)
    assert row(eng, "a").status == "not_applicable" and row(eng, "a").attempts == 0
    assert row(eng, "b").status == "not_applicable" and b.calls == 0
    assert d.calls == 1 and a.calls == 1 and log.at(logging.CRITICAL) == []
    await tick(eng, when(9))
    assert row(eng, "a").status == "not_applicable"


async def test_skipped_parent_does_not_strand_its_child_on_dev():
    c = cycle_with()
    a = declare(c, "a", Job(), prod_only=True)
    b = declare(c, "b", Job(), needs=["a"])
    eng = make_engine(c)
    with patch.object(mc, "_is_prod", return_value=False):
        await tick(eng, when(6))
    assert row(eng, "a").status == "skipped" and a.calls == 0 and b.calls == 1


async def test_missed_after_window_alerts_once_and_late_ok_starts_late_once():
    c = cycle_with()
    strict = declare(c, "strict", Job())
    late = declare(c, "late", Job(fail=9), of=catchup(LATE_ONCE, 5, interval_s=1800))
    eng = make_engine(c)
    with Capture() as log:
        await tick(eng, when(14), passes=3)
        await tick(eng, when(15), passes=2)
    assert strict.calls == 0 and row(eng, "strict").status == "missed"
    assert late.calls == 1 and row(eng, "late").status == "failed"   # no retry after the window
    assert len(log.at(logging.CRITICAL)) == 2


async def test_a_closed_gate_becomes_not_applicable_at_window_end():
    c = cycle_with()

    async def closed(ctx):
        return False

    g = declare(c, "gated", Job(), gate=closed)
    eng = make_engine(c)
    await tick(eng, when(6))
    assert row(eng, "gated").wait_reason == "gate"
    await tick(eng, when(9))
    assert row(eng, "gated").status == "not_applicable"
    assert g.calls == 0


async def test_capacity_cap():
    c, gate, started = cycle_with(), asyncio.Event(), []

    def body(name):
        async def run(ctx):
            started.append(name)
            await gate.wait()
        return run

    for name in "abcde":
        declare_task(c, name)(body(name))
    eng = make_engine(c)
    await eng.reconcile(when(6))
    await asyncio.sleep(0)
    assert sorted(started) == ["a", "b", "c"]
    assert row(eng, "d").wait_reason == row(eng, "e").wait_reason == "capacity"
    gate.set()
    await drain(eng)
    await tick(eng, when(6, 1))
    assert sorted(started) == ["a", "b", "c", "d", "e"]


@pytest.mark.parametrize("interrupt,attempts,status", [
    ("retry", 2, "waiting"), ("retry", 1, "waiting"), ("fail", 3, "failed")])
async def test_cancellation_honours_on_interrupt(interrupt, attempts, status):
    c = cycle_with()

    async def run(ctx):
        await asyncio.sleep(30)

    declare_task(c, "a", of=catchup(attempts=attempts, interval_s=60, on_interrupt=interrupt))(run)
    eng = make_engine(c)
    await eng.reconcile(when(6))
    await asyncio.sleep(0)
    await eng.cancel_all()
    r = row(eng, "a")
    assert r.status == status and "shutdown" in r.last_error


@pytest.mark.parametrize("interrupt,done,status", [
    ("retry", False, "done"), ("fail", False, "failed"), ("fail", True, "done")])
async def test_a_running_row_left_behind_is_reaped_at_start(interrupt, done, status):
    c = cycle_with()
    job = Job()
    job.marked = done
    declare(c, "a", job, of=catchup(attempts=3, interval_s=1800, on_interrupt=interrupt))
    eng = make_engine(c)
    await eng.store.ensure(DAY, [("a", "b1")])
    await eng.store.claim(DAY, "a", max_attempts=3, seen_attempts=0, trigger_at=when(5, 30),
                          now=when(6))
    await tick(eng, when(6, 1))
    assert row(eng, "a").status == "running"            # only the start pass takes foreign rows
    await tick(eng, when(6, 3), boot=True)
    # a retrying task is due at once, in the same pass
    assert row(eng, "a").status == status and job.calls == int(interrupt == "retry" and not done)


async def test_a_lost_final_write_is_reaped_by_the_next_pass(monkeypatch):
    c = cycle_with()
    job = declare(c, "a", Job(), of=catchup(attempts=3))
    eng = make_engine(c)
    write = AsyncMock()
    monkeypatch.setattr(mc, "_write_final", write)
    await tick(eng, when(6))
    assert write.await_count == 1 and row(eng, "a").status == "running"
    monkeypatch.undo()
    with patch.object(cal, "refresh_schedule", AsyncMock()), patch.object(mc, "_is_prod", return_value=True):
        await tick(eng, when(6, 1))
    assert row(eng, "a").status == "done" and job.calls == 1      # its marker is set


async def test_self_heal_respects_limits_and_is_boot_only_once():
    c, seen = cycle_with(), []

    async def run(ctx):
        seen.append(ctx.boot)
        raise RuntimeError("x")

    declare_task(c, "a", of=catchup(attempts=3, interval_s=60))(run)
    eng = make_engine(c)
    await tick(eng, when(6), boot=True)
    await tick(eng, when(6), boot=True)      # supervisor restart: interval still applies
    assert seen == [True]
    await tick(eng, when(6, 2), boot=True)
    assert seen == [True, False]


async def test_operator_reset_reopens_only_through_reset_values():
    c = cycle_with()
    job = declare(c, "a", Job(fail=1))
    eng = make_engine(c)
    await tick(eng, when(6))
    assert not await eng.store.update(DAY, "a", reset_values(when(6)), expect_status="done")
    assert await eng.store.update(DAY, "a", reset_values(when(6)), expect_status="failed")
    await tick(eng, when(6, 1))
    assert job.calls == 2 and row(eng, "a").status == "done"


async def test_post_midnight_bucket_of_yesterday_is_reached():
    c = in_cycle("t")
    c.stage("late", at=at(lambda: dtime(23, 55)), until=next_day(at(lambda: dtime(8, 0))))
    job = declare(c, "a", Job(), stage="late")
    eng = make_engine(c)
    await tick(eng, when(0, 5, DAY + timedelta(days=1)))
    assert job.calls == 1 and row(eng, "a").status == "done"


@pytest.mark.parametrize("verdict,status,reason", [
    ("open", "done", None), ("closed", "skipped", None), ("unknown", "waiting", "calendar")])
async def test_market_day_rule_is_tri_state(verdict, status, reason):
    c = cycle_with()
    declare(c, "a", Job(), days=NSE_OPEN)
    eng = make_engine(c)
    with patch.object(cal, "market_day", AsyncMock(return_value=verdict)):
        await tick(eng, when(6))
    assert (row(eng, "a").status, row(eng, "a").wait_reason) == (status, reason)


async def test_market_day_reads_schedule_holidays_and_special_sessions():
    from backend.api.helpers import exchange_clock as ec
    from backend.api.helpers import exchange_clock_holidays as ech
    with patch.object(ec, "_CACHE", []):
        assert await cal.market_day(DAY, "NSE") == cal.UNKNOWN
    with patch.object(ec, "_CACHE", [1]), patch.object(ech, "_HOLIDAYS", {}):
        assert await cal.market_day(DAY, "NSE") == cal.UNKNOWN
    special = AsyncMock(return_value=[])
    with patch.object(ec, "_CACHE", [1]), \
         patch.object(ech, "_HOLIDAYS", {"NSE": frozenset()}), \
         patch("backend.brokers.broker_apis._read_special_sessions_async", special), \
         patch.object(ec, "_effective_gate_rows_for_date", return_value=[]) as rows:
        assert await cal.market_day(DAY, "NSE") == cal.CLOSED
        rows.assert_called_with("NON-MCX", DAY)
        special.return_value = [{"date": DAY, "start": dtime(18), "end": dtime(19)}]
        assert await cal.market_day(DAY, "NSE") == cal.OPEN
        special.return_value = [{"date": DAY, "start": dtime(18), "end": dtime(18)}]
        assert await cal.market_day(DAY, "NSE") == cal.CLOSED
        rows.return_value = [SimpleNamespace(open_time=dtime(9, 15))]
        # #142: a zero-width special row (level 2) closes a default-open day (level 4)
        assert await cal.market_day(DAY, "NSE") == cal.CLOSED
        special.return_value = []
        assert await cal.market_day(DAY, "NSE") == cal.OPEN


async def test_one_log_format_with_never_and_every_line_through_it():
    c = cycle_with()
    declare(c, "a", Job())
    eng = make_engine(c)
    with Capture() as log:
        await tick(eng, when(5))
        line = fmt_task(row(eng, "a"))
        await tick(eng, when(6))
    assert re.match(r"^cycle=IN stage=b1 at=05:30 task=a state=pending last_run=never "
                    r"last_success=never attempts=0 detail=", line)
    keys = ["stage", "at", "task", "state", "last_run", "last_success", "attempts", "detail"]
    task_lines = [m for m in log.at(logging.INFO) if "task=" in m]
    assert task_lines
    for m in task_lines:
        assert m.startswith("[MARKET-CYCLE] cycle=IN stage=")
        assert [m.index(f" {k}=") for k in keys] == sorted(m.index(f" {k}=") for k in keys)
    assert "last_run=2026-12-28T06:00:00+05:30" in task_lines[-1]


async def test_finalize_rejects_a_broken_registry():
    def fresh():
        c = in_cycle("t")
        c.stage("x", at=at(lambda: dtime(5)), until=at(lambda: dtime(8)))
        c.stage("y", at=at(lambda: dtime(9)), until=at(lambda: dtime(10)))
        return c

    async def run(ctx):
        pass

    cases = [
        [("x", "a", dict(needs=["nope"]))],
        [("x", "a", dict(after=["nope"]))],
        [("x", "a", dict(needs=["b"])), ("x", "b", dict(after=["a"]))],
        [("x", "a", dict(needs=["b"])), ("y", "b", {})],
        [("x", "a", dict(of=catchup(attempts=0)))],
        [("x", "p", dict(days=NSE_OPEN)), ("y", "q", dict(needs=["p"]))],     # every-day child
        [("x", "p", dict(days=NSE_OPEN)), ("y", "q", dict(needs=["p"], days=MCX_OPEN))],
    ]
    for case in cases:
        c = fresh()
        for stage, key, kw in case:
            declare_task(c, key, stage=stage, **kw)(run)
        with pytest.raises(ValueError):
            c.finalize()
    c = fresh()
    declare_task(c, "p", stage="x", days=EVERY_DAY)(run)
    declare_task(c, "q", stage="y", days=NSE_OPEN, needs=["p"])(run)
    c.finalize()
    with pytest.raises(ValueError):
        declare_task(c, "p", stage="x")(run)
    with pytest.raises(TypeError):
        at(dtime(5))
    assert offset(at(lambda: dtime(5)), lambda: 5)(DAY) == when(5, 5)


@pytest.mark.parametrize("kw,error", [
    ({"catchup": ALWAYS, "uses": ()}, TypeError), ({"days": EVERY_DAY, "uses": ()}, TypeError),
    ({"days": EVERY_DAY, "catchup": ALWAYS}, TypeError),                       # uses omitted
    ({"days": "tuesdays", "catchup": ALWAYS, "uses": ()}, ValueError),
    ({"days": EVERY_DAY, "catchup": "always", "uses": ()}, ValueError),
    ({"days": EVERY_DAY, "catchup": ALWAYS, "uses": "polling.slow_ms"}, ValueError),
    ({"days": EVERY_DAY, "catchup": ALWAYS, "uses": (), "retry": 3}, TypeError)])
async def test_a_task_without_days_or_catchup_cannot_be_declared(kw, error):
    c = cycle_with()

    async def run(ctx):
        pass

    with pytest.raises(error):
        c.stages["b1"].task("a", **kw)(run)


async def test_catchup_values_carry_the_retry_boot_interrupt_and_late_rules():
    got = {k.name: (k.late, k.boot, k.on_interrupt) for k in CATCHUPS}
    assert got == {"always": (True, True, "retry"), "never_repeat": (False, False, "fail"),
                   "in_window": (False, False, "retry"), "late_once": (True, False, "retry"),
                   "five_tries": (False, False, "retry"), "once": (False, False, "retry"),
                   "connect": (False, False, "retry"), "poll": (False, False, "retry"),
                   "send": (False, False, "fail")}
    assert ALWAYS.timeout_s is None          # the legacy content and calendar loops had none
    assert all(t.catchup in CATCHUPS for t in mc.engine().cycle.tasks.values())


async def test_a_strict_task_cut_by_a_restart_does_not_resume_after_its_window():
    c, calls = cycle_with(), []

    async def run(ctx):
        calls.append(1)
        await asyncio.sleep(30)

    c.stages["b1"].task("a", days=EVERY_DAY, catchup=IN_WINDOW, uses=())(run)
    eng = make_engine(c)
    await eng.reconcile(when(7, 59))
    await asyncio.sleep(0)
    await eng.cancel_all()
    await tick(make_engine(c, clock=eng.clock, store=eng.store), when(8, 30), boot=True)
    assert len(calls) == 1 and row(eng, "a").status == "failed"


async def test_real_registry_finalizes():
    mc.engine().cycle.finalize()


async def test_heartbeat_keeps_reconciling():
    eng = make_engine(cycle_with())
    calls = []

    async def rec(*a, **k):
        calls.append(1)
        return []

    eng.reconcile = rec
    task = asyncio.create_task(eng.heartbeat(0.01))
    await asyncio.sleep(0.05)
    task.cancel()
    assert len(calls) >= 2


async def test_a_failing_pass_is_logged_not_raised():
    eng = make_engine(cycle_with())
    eng.store.load = AsyncMock(side_effect=OSError("db down"))
    assert await eng.reconcile(when(6)) == []


async def test_a_time_moved_before_the_start_is_followed():
    time = [dtime(23, 30)]
    c = in_cycle("t")
    c.stage("mcx", at=at(lambda: time[0]), until=next_day(at(lambda: dtime(8, 0))))
    job = declare(c, "a", Job(), stage="mcx")
    eng = make_engine(c)
    await tick(eng, when(12))
    assert row(eng, "a").trigger_at == when(23, 30)
    time[0] = dtime(23, 55)
    await tick(eng, when(23, 40))
    assert job.calls == 0 and row(eng, "a").trigger_at == when(23, 55)
    await tick(eng, when(23, 56))
    assert job.calls == 1


def _rows(**by_gate):
    return lambda gate, d: by_gate.get(gate.replace("-", "_"), [])


def _sched(open_t, close_t, snapshot=None):
    return SimpleNamespace(open_time=open_t, close_time=close_t, snapshot_time=snapshot)


async def test_nse_holiday_with_an_mcx_evening_session():
    from backend.api.helpers import exchange_clock as ec
    from backend.api.helpers import exchange_clock_holidays as ech
    c = cycle_with()
    nse = declare(c, "n", Job(), days=NSE_OPEN)
    mcx = declare(c, "m", Job(), days=MCX_OPEN)
    eng = make_engine(c)
    holiday, evening = _sched(None, None), _sched(dtime(8), dtime(23, 30))
    with patch.object(ec, "_CACHE", [1]), \
         patch.object(ech, "_HOLIDAYS", {"NSE": frozenset({DAY}), "MCX_FULL": frozenset()}), \
         patch.object(ec, "_effective_gate_rows_for_date", _rows(NON_MCX=[holiday], MCX=[evening])), \
         patch("backend.brokers.broker_apis._read_special_sessions_async", AsyncMock(return_value=[])):
        await tick(eng, when(6))
    assert row(eng, "n").status == "skipped" and nse.calls == 0
    assert row(eng, "m").status == "done" and mcx.calls == 1
