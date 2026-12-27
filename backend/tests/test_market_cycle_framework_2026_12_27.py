"""Market cycle framework: declaration checks, states, dependencies, retry, single
flight, restart, orphan reaping, alerts, the log line and the market-day function."""
import asyncio
import logging
import re
from datetime import date, datetime, time as dtime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_eval as ev
from backend.api.algo import market_cycle_exec as ex
from backend.api.algo.market_cycle_log import fmt_activity
from backend.api.algo.market_cycle_store import reset_values
from backend.api.algo.market_cycle_types import (
    MARKET_OPEN_DAYS, Cycle, NotApplicableNow, Retry, at, end_of_day, next_day, offset)
from backend.tests.market_cycle_helpers import (
    DAY, Capture, Clock, cycle_with, drain, make_engine, row, tick, when)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _env():
    with patch.object(ev, "_is_prod", return_value=True), \
         patch.object(ev, "_engine_idle", return_value=False), \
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


def declare(c, key, job, *, bucket="b1", **kw):
    kw.setdefault("done", job.done)
    c.buckets[bucket].activity(key, **kw)(job.run)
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

    c.buckets["b1"].activity("slow")(run)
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
    assert row(eng, "slow").lease_owner is None and row(eng, "slow").lease_expires_at is None


async def test_claim_refuses_a_stale_attempt_count():
    c = cycle_with()
    declare(c, "a", Job(), retry=Retry(60, 3))
    eng = make_engine(c)
    await eng.store.ensure(DAY, [("a", "b1")])
    kw = dict(owner="x", max_attempts=3, trigger_at=when(5, 30), now=when(6))
    assert await eng.store.claim(DAY, "a", seen_attempts=1, **kw) is None
    assert await eng.store.claim(DAY, "a", seen_attempts=0, **kw) == 1
    assert await eng.store.claim(DAY, "a", seen_attempts=1, **kw) is None     # running


async def test_retry_interval_counts_from_the_end_and_terminal_failure_survives_restarts():
    c = cycle_with()
    job = declare(c, "a", Job(fail=99), retry=Retry(1800, 2))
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
    assert len(critical) == 1 and "activity=a" in critical[0] and "blocks=b" in critical[0]


async def test_hung_run_times_out_and_consumes_an_attempt():
    c = cycle_with()

    async def run(ctx):
        await asyncio.sleep(30)

    c.buckets["b1"].activity("hang", timeout_s=0.05)(run)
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
    job = declare(c, "a", Job(fail=1), retry=Retry(1800, 3))
    eng = make_engine(c)
    await tick(eng, when(6))
    job.marked = True                       # a CLI / subprocess wrote the marker
    await tick(eng, when(6, 5))
    assert row(eng, "a").status == "done" and job.calls == 1


@pytest.mark.parametrize("blocks,calls", [(True, 0), (False, 1)])
async def test_unreadable_marker(blocks, calls):
    c = cycle_with()
    job = Job()

    async def done(d):
        raise OSError("db down")

    declare(c, "a", job, done=done, unknown_blocks=blocks)
    eng = make_engine(c)
    with Capture() as log:
        await tick(eng, when(6))
        await tick(eng, when(6, 9))
        early = len(log.at(logging.CRITICAL))
        await tick(eng, when(6, 11))
        await tick(eng, when(6, 12))
    assert job.calls == calls
    if blocks:
        assert row(eng, "a").wait_reason == "unknown_marker"
        assert early == 0 and len(log.at(logging.CRITICAL)) == 1


async def test_not_applicable_consumes_no_attempt_never_alerts_and_propagates():
    c = cycle_with()
    a = declare(c, "a", Job(result=NotApplicableNow("quota"), sets_done=False), retry=Retry(1800, 3))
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
    with patch.object(ev, "_is_prod", return_value=False):
        await tick(eng, when(6))
    assert row(eng, "a").status == "skipped" and a.calls == 0 and b.calls == 1


async def test_missed_after_window_alerts_once_and_late_ok_starts_late_once():
    c = cycle_with()
    strict = declare(c, "strict", Job())
    late = declare(c, "late", Job(fail=9), late_ok=True, late_until=end_of_day(0), retry=Retry(1800, 5))
    eng = make_engine(c)
    with Capture() as log:
        await tick(eng, when(14), passes=3)
        await tick(eng, when(15), passes=2)
    assert strict.calls == 0 and row(eng, "strict").status == "missed"
    assert late.calls == 1 and row(eng, "late").status == "failed"   # no retry after the window
    assert len(log.at(logging.CRITICAL)) == 2


async def test_gate_and_idle_become_not_applicable_at_window_end():
    c = cycle_with()

    async def closed(ctx):
        return False

    g = declare(c, "gated", Job(), gate=closed)
    i = declare(c, "idle", Job(), idle_gate=True)
    eng = make_engine(c)
    with patch.object(ev, "_engine_idle", return_value=True):
        await tick(eng, when(6))
        assert row(eng, "gated").wait_reason == "gate" and row(eng, "idle").wait_reason == "idle"
        await tick(eng, when(9))
    assert row(eng, "gated").status == row(eng, "idle").status == "not_applicable"
    assert g.calls == i.calls == 0


async def test_capacity_and_resource_caps():
    c, gate, started = cycle_with(), asyncio.Event(), []

    def body(name):
        async def run(ctx):
            started.append(name)
            await gate.wait()
        return run

    for name, res in (("a", "nfo"), ("b", "nfo"), ("c", None), ("d", None), ("e", None)):
        c.buckets["b1"].activity(name, resource=res)(body(name))
    eng = make_engine(c)
    await eng.reconcile(when(6))
    await asyncio.sleep(0)
    assert sorted(started) == ["a", "c", "d"]
    assert row(eng, "b").wait_reason == row(eng, "e").wait_reason == "capacity"
    gate.set()
    await drain(eng)
    await tick(eng, when(6, 1))
    assert sorted(started) == ["a", "b", "c", "d", "e"]


@pytest.mark.parametrize("interrupt,attempts,status", [
    ("retry", 2, "waiting"), ("retry", 1, "waiting"), ("fail", 3, "failed")])
async def test_cancellation_honours_on_interrupt_and_clears_the_lease(interrupt, attempts, status):
    c = cycle_with()

    async def run(ctx):
        await asyncio.sleep(30)

    c.buckets["b1"].activity("a", on_interrupt=interrupt, retry=Retry(60, attempts))(run)
    eng = make_engine(c)
    await eng.reconcile(when(6))
    await asyncio.sleep(0)
    await eng.cancel_all()
    r = row(eng, "a")
    assert r.status == status and r.lease_owner is None and "shutdown" in r.last_error


@pytest.mark.parametrize("interrupt,done,status", [
    ("retry", False, "done"), ("fail", False, "failed"), ("fail", True, "done")])
async def test_orphaned_running_row_is_reaped_after_the_lease(interrupt, done, status):
    c = cycle_with()
    job = Job()
    job.marked = done
    declare(c, "a", job, on_interrupt=interrupt, retry=Retry(1800, 3))
    eng = make_engine(c)
    await eng.store.ensure(DAY, [("a", "b1")])
    eng.clock.now = when(6)
    await eng.store.claim(DAY, "a", owner="other:1:x", max_attempts=3, seen_attempts=0,
                          trigger_at=when(5, 30), now=when(6))
    await tick(eng, when(6, 1))
    assert row(eng, "a").status == "running"            # lease still valid: left alone
    await tick(eng, when(6, 3))
    # a retry activity is due at once, in the same pass
    ran = int(interrupt == "retry" and not done)
    assert row(eng, "a").status == status and job.calls == ran


async def test_boot_reaps_a_dead_pid_on_this_host_before_the_lease_lapses():
    c = cycle_with()
    declare(c, "a", Job(), retry=Retry(1800, 3))
    eng = make_engine(c)
    await eng.store.ensure(DAY, [("a", "b1")])
    eng.clock.now = when(6)
    host = ex.OWNER.split(":")[0]
    await eng.store.claim(DAY, "a", owner=f"{host}:999999:x", max_attempts=3, seen_attempts=0,
                          trigger_at=when(5, 30), now=when(6))
    await tick(eng, when(6), boot=True)
    r = row(eng, "a")
    assert (r.status, r.interruptions, r.attempts) == ("done", 1, 1)


async def test_self_heal_respects_limits_and_is_boot_only_once():
    c, seen = cycle_with(), []

    async def run(ctx):
        seen.append(ctx.boot)
        raise RuntimeError("x")

    c.buckets["b1"].activity("a", retry=Retry(60, 3))(run)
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
    c = Cycle("t")
    c.bucket("late", trigger=at(lambda: dtime(23, 55)), window=next_day(at(lambda: dtime(8, 0))))
    job = declare(c, "a", Job(), bucket="late")
    eng = make_engine(c)
    await tick(eng, when(0, 5, DAY + timedelta(days=1)))
    assert job.calls == 1 and row(eng, "a").status == "done"


async def test_since_date_is_never_materialised_earlier_and_off_is_ignored():
    c = cycle_with()
    job = declare(c, "a", Job())
    eng = make_engine(c, since=DAY)
    await tick(eng, when(6))
    assert all(d >= DAY for d, _ in eng.store.rows)
    off = make_engine(c, since=None)
    off.modes = {"b1": ("off", None)}
    await tick(off, when(6))
    assert off.store.rows == {} and job.calls == 1
    shadow = make_engine(c)
    shadow.modes = {"b1": ("shadow", None)}
    job.marked = False
    await tick(shadow, when(6))
    assert job.calls == 1 and row(shadow, "a").detail == "shadow: would start"


@pytest.mark.parametrize("verdict,status,reason", [
    ("open", "done", None), ("closed", "skipped", None), ("unknown", "waiting", "calendar")])
async def test_market_day_rule_is_tri_state(verdict, status, reason):
    c = Cycle("t")
    c.bucket("m", trigger=at(lambda: dtime(5, 30)), window=at(lambda: dtime(8, 0)),
             day_rule=MARKET_OPEN_DAYS)
    declare(c, "a", Job(), bucket="m")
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
        assert await cal.market_day(DAY, "NSE") == cal.OPEN


async def test_one_log_format_with_never_and_every_line_through_it():
    c = cycle_with()
    declare(c, "a", Job())
    eng = make_engine(c)
    with Capture() as log:
        await tick(eng, when(5))
        line = fmt_activity(row(eng, "a"))
        await tick(eng, when(6))
    assert re.match(r"^bucket=b1 trigger=05:30 activity=a state=pending last_run=never "
                    r"last_success=never attempts=0 detail=", line)
    keys = ["bucket", "trigger", "activity", "state", "last_run", "last_success", "attempts", "detail"]
    activity_lines = [m for m in log.at(logging.INFO) if "activity=" in m]
    assert activity_lines
    for m in activity_lines:
        assert m.startswith("[MARKET-CYCLE] bucket=")
        assert [m.index(f" {k}=") for k in keys] == sorted(m.index(f" {k}=") for k in keys)
    assert "last_run=2026-12-28T06:00:00+05:30" in activity_lines[-1]


async def test_finalize_rejects_a_broken_registry():
    def fresh():
        c = Cycle("t")
        c.bucket("x", trigger=at(lambda: dtime(5)), window=at(lambda: dtime(8)))
        c.bucket("y", trigger=at(lambda: dtime(9)), window=at(lambda: dtime(10)),
                 day_rule=MARKET_OPEN_DAYS)
        return c

    async def run(ctx):
        pass

    cases = [
        [("x", "a", dict(needs=["nope"]))],
        [("x", "a", dict(needs=["b"])), ("x", "b", dict(after=["a"]))],
        [("x", "a", dict(needs=["b"])), ("y", "b", {})],
        [("x", "a", dict(retry=Retry(1, 0)))],
    ]
    for case in cases:
        c = fresh()
        for bucket, key, kw in case:
            c.buckets[bucket].activity(key, **kw)(run)
        with pytest.raises(ValueError):
            c.finalize()
    c = fresh()
    c.bucket("z", trigger=at(lambda: dtime(11)), window=at(lambda: dtime(12)))
    c.buckets["y"].activity("p")(run)
    c.buckets["z"].activity("q", needs=["p"])(run)      # every-day child of an open-day parent
    with pytest.raises(ValueError, match="day rule"):
        c.finalize()
    with pytest.raises(ValueError):
        c.buckets["x"].activity("p")(run)
    with pytest.raises(TypeError):
        at(dtime(5))
    assert offset(at(lambda: dtime(5)), lambda: 5)(DAY) == when(5, 5)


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


def _rows(**by_gate):
    return lambda gate, d: by_gate.get(gate.replace("-", "_"), [])


def _sched(open_t, close_t, snapshot=None):
    return SimpleNamespace(open_time=open_t, close_time=close_t, snapshot_time=snapshot)


async def test_gate_close_moved_between_materialise_and_trigger():
    from backend.api.algo.market_cycle_types import gate_close, gate_open, gate_snapshot
    from backend.api.helpers import exchange_clock as ec
    c = Cycle("t")
    c.bucket("mcx", trigger=gate_close("MCX"), window=next_day(at(lambda: dtime(8, 0))))
    job = declare(c, "a", Job(), bucket="mcx")
    eng = make_engine(c)
    summer = _sched(dtime(9), dtime(23, 30), dtime(23, 45))
    with patch.object(ec, "_effective_gate_rows_for_date", _rows(MCX=[summer])):
        await tick(eng, when(12))
        assert row(eng, "a").trigger_at == when(23, 30)
        assert gate_open("MCX")(DAY) == when(9)
        assert gate_snapshot("MCX")(DAY) == when(23, 45)
    winter = _sched(dtime(9), dtime(23, 55))
    with patch.object(ec, "_effective_gate_rows_for_date", _rows(MCX=[winter])):
        await tick(eng, when(23, 40))
        assert job.calls == 0 and row(eng, "a").trigger_at == when(23, 55)
        assert gate_snapshot("MCX")(DAY) == when(0, 10, DAY + timedelta(days=1))
        await tick(eng, when(23, 56))
    assert job.calls == 1
    with patch.object(ec, "_effective_gate_rows_for_date", _rows()):
        with pytest.raises(LookupError):
            gate_close("MCX")(DAY)


async def test_nse_holiday_with_an_mcx_evening_session():
    from backend.api.helpers import exchange_clock as ec
    from backend.api.helpers import exchange_clock_holidays as ech
    c = Cycle("t")
    for key, exchange in (("nse", "NSE"), ("mcx", "MCX")):
        c.bucket(key, trigger=at(lambda: dtime(5, 30)), window=at(lambda: dtime(8, 0)),
                 day_rule=MARKET_OPEN_DAYS, exchanges=(exchange,))
    nse = declare(c, "n", Job(), bucket="nse")
    mcx = declare(c, "m", Job(), bucket="mcx")
    eng = make_engine(c)
    holiday, evening = _sched(None, None), _sched(dtime(8), dtime(23, 30))
    with patch.object(ec, "_CACHE", [1]), \
         patch.object(ech, "_HOLIDAYS", {"NSE": frozenset({DAY}), "MCX_FULL": frozenset()}), \
         patch.object(ec, "_effective_gate_rows_for_date", _rows(NON_MCX=[holiday], MCX=[evening])), \
         patch("backend.brokers.broker_apis._read_special_sessions_async", AsyncMock(return_value=[])):
        await tick(eng, when(6))
    assert row(eng, "n").status == "skipped" and nse.calls == 0
    assert row(eng, "m").status == "done" and mcx.calls == 1
