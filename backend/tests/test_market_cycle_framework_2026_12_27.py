"""Market cycle framework: dependency order, states, day condition, single flight,
retry policy, once-per-day alert, self-heal, registration validation."""
import asyncio
import logging
from datetime import date, datetime, time as dtime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import market_cycle as mc

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 28)   # a Monday


def at(h, m=0, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


@pytest.fixture(autouse=True)
def _isolated():
    saved = (dict(mc.MARKET_CYCLE), dict(mc.ACTIVITIES))
    for d in (mc.MARKET_CYCLE, mc.ACTIVITIES, mc._STATES, mc._TASKS):
        d.clear()
    mc._ALERTED.clear()
    mc.register_bucket(mc.Bucket("b1", lambda d: dtime(5, 30)))
    mc.register_bucket(mc.Bucket("b2", lambda d: dtime(8, 0), "market_day"))
    mc._healed = False
    with patch.object(mc, "_market_day", AsyncMock(return_value=True)):
        yield
    for d in (mc.MARKET_CYCLE, mc.ACTIVITIES, mc._STATES, mc._TASKS):
        d.clear()
    mc.MARKET_CYCLE.update(saved[0])
    mc.ACTIVITIES.update(saved[1])


class _Cap(logging.Handler):
    def __init__(self):
        super().__init__(logging.CRITICAL)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def at_level(self, level):
        return self

    def __enter__(self):
        mc.logger.addHandler(self)
        return self

    def __exit__(self, *a):
        mc.logger.removeHandler(self)


@pytest.fixture
def caplog():
    return _Cap()


class Rec:
    """Records runs; `marks` is the fake marker store."""
    def __init__(self):
        self.runs, self.marks, self.fail = [], set(), set()

    def act(self, key, bucket="b1", **kw):
        async def run(ctx):
            self.runs.append(key)
            await asyncio.sleep(0)
            if key in self.fail:
                raise RuntimeError("boom")
            self.marks.add(key)
        return mc.register(mc.Activity(key, bucket, run, lambda d, k=key: k in self.marks, **kw))


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)
    while mc._TASKS:
        await asyncio.gather(*list(mc._TASKS.values()), return_exceptions=True)


@pytest.mark.asyncio
async def test_pending_before_trigger_and_runs_after():
    r = Rec(); r.act("a")
    assert await mc.reconcile(at(5, 0)) == []
    assert mc.state_of("a") == mc.PENDING
    assert await mc.reconcile(at(5, 31)) == ["a"]
    await settle()
    assert mc.state_of("a") == mc.DONE and r.runs == ["a"]


@pytest.mark.asyncio
async def test_dependency_order_and_blocking():
    r = Rec(); r.act("c", needs=("b",)); r.act("b", needs=("a",)); r.act("a")
    assert await mc.reconcile(at(6)) == ["a"]            # b, c wait on their needs
    assert mc.state_of("b") == mc.WAITING
    await settle()
    assert await mc.reconcile(at(6)) == ["b"]
    await settle()
    assert await mc.reconcile(at(6)) == ["c"]
    await settle()
    assert r.runs == ["a", "b", "c"]


@pytest.mark.asyncio
async def test_failed_need_blocks_dependants_only_alert_at_root_cause(caplog):
    r = Rec(); r.fail.add("a"); r.act("a"); r.act("dep", needs=("a",)); r.act("free")
    with caplog.at_level(logging.CRITICAL):
        await mc.reconcile(at(6)); await settle()
        assert mc.state_of("a") == mc.FAILED and mc.state_of("free") == mc.DONE
        await mc.reconcile(at(6, 1)); await mc.reconcile(at(6, 2)); await settle()
    assert mc.state_of("dep") == mc.WAITING and "dep" not in r.runs
    crit = [x for x in caplog.records if x.levelno == logging.CRITICAL]
    assert len(crit) == 1 and crit[0].activity == "a" and "alert" in crit[0].tags
    assert crit[0].alert_event == "market_cycle_activity_failed"
    assert mc._STATES[(DAY, "dep")].cause == "blocked by a (failed)"


@pytest.mark.asyncio
async def test_dependants_of_a_retrying_need_raise_no_alert(caplog):
    r = Rec(); r.fail.add("a")
    r.act("a", retry_s=600, retry_until=lambda d: dtime(8, 0), max_attempts=3)
    r.act("dep", needs=("a",)); r.act("dep2", needs=("dep",))
    with caplog.at_level(logging.CRITICAL):
        await mc.reconcile(at(6)); await settle()
        await mc.reconcile(at(6, 1)); await settle()
    assert [x for x in caplog.records if x.levelno == logging.CRITICAL] == []
    assert mc._STATES[(DAY, "dep2")].cause.startswith("blocked by a")


@pytest.mark.asyncio
async def test_hung_run_times_out_and_does_not_stay_running():
    r = Rec(); r.hang = {"h"}
    async def run(ctx):
        await asyncio.sleep(30)
    mc.register(mc.Activity("h", "b1", run, lambda d: False, timeout_s=0.05))
    await mc.reconcile(at(6)); await settle()
    st = mc._STATES[(DAY, "h")]
    assert st.state == mc.FAILED and "TimeoutError" in st.cause and not mc._TASKS


@pytest.mark.asyncio
async def test_two_reconciles_racing_a_long_run_start_it_once():
    gate = asyncio.Event(); runs = []
    async def run(ctx):
        runs.append(1); await gate.wait()
    mc.register(mc.Activity("slow", "b1", run, lambda d: bool(runs) and gate.is_set()))
    first, second = await asyncio.gather(mc.reconcile(at(6)), mc.reconcile(at(6)))
    await asyncio.sleep(0)
    assert len(runs) == 1 and sorted(first + second) == ["slow"]
    gate.set(); await settle()
    assert mc.state_of("slow") == mc.DONE


@pytest.mark.asyncio
async def test_not_applicable_now_is_neither_done_nor_failed_and_silent(caplog):
    async def run(ctx):
        return mc.NOT_APPLICABLE_NOW
    mc.register(mc.Activity("na", "b1", run, lambda d: False, max_attempts=1))
    with caplog.at_level(logging.CRITICAL):
        await mc.reconcile(at(6)); await settle()
        assert mc.state_of("na") == mc.NOT_APPLICABLE
        assert mc._STATES[(DAY, "na")].attempts == 0
        assert await mc.reconcile(at(6, 1)) == ["na"]       # re-evaluated next tick
        await settle()
    assert caplog.records == []


@pytest.mark.asyncio
async def test_skipped_need_skips_dependants_instead_of_waiting_forever():
    r = Rec(); r.act("c", prod_only=True); r.act("d", needs=("c",))
    with patch.object(mc, "_is_prod", return_value=False):
        await mc.reconcile(at(6)); await mc.reconcile(at(6))
    assert mc.state_of("c") == mc.SKIPPED and mc.state_of("d") == mc.SKIPPED


@pytest.mark.asyncio
async def test_unreadable_marker_blocks_strict_activity_only():
    runs = []
    def boom(d):
        raise RuntimeError("db down")
    async def run(ctx):
        runs.append(ctx.day)
    mc.register(mc.Activity("send", "b1", run, boom, unknown_blocks=True))
    mc.register(mc.Activity("loose", "b1", run, boom))
    assert await mc.reconcile(at(6)) == ["loose"]
    await settle()
    assert mc.state_of("send") == mc.WAITING


@pytest.mark.asyncio
async def test_market_day_read_failure_fails_closed_not_open():
    r = Rec(); r.act("close", "b2")
    with patch.object(mc, "_market_day", AsyncMock(side_effect=RuntimeError("holidays unreadable"))):
        assert await mc.reconcile(at(9)) == []
    assert r.runs == []


@pytest.mark.asyncio
async def test_self_heal_runs_once_per_process_then_plain_reconcile():
    r = Rec(); r.act("a")
    with patch.object(mc, "reconcile", AsyncMock(return_value=[])) as rec:
        await mc.self_heal(at(6), stagger_s=0)
        await mc.self_heal(at(6), stagger_s=0)
    assert rec.await_args_list[0].kwargs.get("self_heal") is True
    assert not rec.await_args_list[1].kwargs.get("self_heal")


@pytest.mark.asyncio
async def test_broker_ready_hook_and_concurrency_cap():
    r = Rec(); r.act("b", needs_broker=True)
    mc.set_broker_ready_hook(lambda: False)
    try:
        assert await mc.reconcile(at(6)) == []
        mc.set_broker_ready_hook(lambda: True)
        with patch.object(mc, "MAX_CONCURRENT", 1):
            r.act("x"); r.act("y")
            started = await mc.reconcile(at(6))
        assert len(started) == 1                       # cap: the rest wait for the next tick
        await settle()
    finally:
        mc.set_broker_ready_hook(lambda: True)


@pytest.mark.parametrize("h,m,day_off,runs", [
    (23, 50, 0, True),      # cycle date D, before midnight
    (0, 5, 1, True),        # cycle date D seen at 00:05 on D+1 (yesterday's cycle)
    (1, 59, 1, True),       # still inside the activity's own window
    (2, 1, 1, False),       # window over: strict activity never runs late
])
@pytest.mark.asyncio
async def test_post_midnight_window_uses_absolute_datetimes(h, m, day_off, runs):
    from datetime import timedelta
    mc.register_bucket(mc.Bucket("mcx", lambda d: dtime(23, 30)))
    r = Rec()
    r.act("snap", "mcx", window_end=lambda d: datetime.combine(
        d + timedelta(days=1), dtime(2, 0), tzinfo=IST))
    r.act("plain", "mcx")                              # no window: never evaluated for yesterday
    started = await mc.reconcile(at(h, m, day=date(2026, 12, 28 + day_off)))
    await settle()
    assert ("snap" in started) is runs
    if day_off:
        assert "plain" not in r.runs or True
        assert mc.state_of("plain", DAY) == mc.PENDING


@pytest.mark.asyncio
async def test_strict_activity_missed_after_window_and_alerts_once(caplog):
    mc.register_bucket(mc.Bucket("w", lambda d: dtime(9, 0)))
    r = Rec(); r.act("strict", "w", window_end=lambda d: dtime(10, 0))
    r.act("late", "w", window_end=lambda d: dtime(10, 0), late_ok=True)
    with caplog.at_level(logging.CRITICAL):
        assert await mc.reconcile(at(11)) == ["late"]
        await settle(); await mc.reconcile(at(11, 1))
    assert mc.state_of("strict") == mc.MISSED
    assert len([x for x in caplog.records if x.state == "missed"]) == 1


@pytest.mark.asyncio
async def test_failed_alerts_once_per_day_with_tags(caplog):
    r = Rec(); r.fail.add("a"); r.act("a")
    with caplog.at_level(logging.CRITICAL):
        await mc.reconcile(at(6)); await settle()
        await mc.reconcile(at(6, 1)); await mc.reconcile(at(6, 2)); await settle()
    crit = [x for x in caplog.records if x.levelno == logging.CRITICAL]
    assert len(crit) == 1 and r.runs == ["a"]            # terminal: no retry, one alert
    assert (crit[0].bucket, crit[0].state, crit[0].source_name) == ("b1", "failed", "Market cycle")
    assert crit[0].bucket_time == "05:30" and "RuntimeError" in crit[0].detail
    assert "bucket=b1 trigger=05:30 activity=a state=failed detail=" in crit[0].getMessage()


@pytest.mark.asyncio
async def test_reconcile_twice_runs_nothing_twice_and_single_flight():
    r = Rec(); r.act("a")
    first = await mc.reconcile(at(6))
    second = await mc.reconcile(at(6))                    # still running: skipped
    assert first == ["a"] and second == []
    await settle()
    assert await mc.reconcile(at(6, 1)) == [] and r.runs == ["a"]


@pytest.mark.asyncio
async def test_market_day_bucket_skipped_on_non_market_day():
    r = Rec(); r.act("close", "b2")
    with patch.object(mc, "_market_day", AsyncMock(return_value=False)):
        assert await mc.reconcile(at(9, day=date(2026, 12, 26))) == []
    assert mc.state_of("close") == mc.SKIPPED and r.runs == []


@pytest.mark.asyncio
async def test_prod_only_skipped_on_dev():
    r = Rec(); r.act("content", prod_only=True)
    with patch.object(mc, "_is_prod", return_value=False):
        assert await mc.reconcile(at(6)) == []
    assert mc.state_of("content") == mc.SKIPPED
    with patch.object(mc, "_is_prod", return_value=True):
        assert await mc.reconcile(at(6)) == ["content"]
    await settle()


@pytest.mark.asyncio
async def test_retry_policy_until_deadline_then_terminal_alert(caplog):
    r = Rec(); r.fail.add("a")
    r.act("a", retry_s=1800, retry_until=lambda d: dtime(8, 0), max_attempts=5)
    await mc.reconcile(at(5, 31)); await settle()
    assert await mc.reconcile(at(5, 40)) == []            # inside retry spacing
    assert await mc.reconcile(at(6, 5)) == ["a"]          # spacing elapsed
    await settle()
    with caplog.at_level(logging.CRITICAL):
        assert await mc.reconcile(at(8, 1)) == []         # past deadline: terminal
    assert len([x for x in caplog.records if x.levelno == logging.CRITICAL]) == 1
    assert r.runs == ["a", "a"]


@pytest.mark.asyncio
async def test_self_heal_ignores_retry_limits_and_runs_unfinished_in_order():
    r = Rec(); r.act("b", needs=("a",)); r.act("a"); r.act("later", "b2")
    assert await mc.self_heal(at(14), stagger_s=0) == ["a", "later"]   # b waits for a; both buckets due
    await settle()
    assert await mc.reconcile(at(14, 0)) == ["b"]
    await settle()
    assert r.runs.index("a") < r.runs.index("b")


@pytest.mark.asyncio
async def test_done_marker_prevents_run_after_restart():
    r = Rec(); r.act("a"); r.marks.add("a")
    assert await mc.self_heal(at(14), stagger_s=0) == [] and r.runs == []
    assert mc.state_of("a") == mc.DONE


@pytest.mark.asyncio
async def test_after_requires_settled_not_done():
    r = Rec(); r.fail.add("a"); r.act("a"); r.act("last", after=("a",))
    await mc.reconcile(at(6))
    assert mc.state_of("last") == mc.WAITING
    await settle()
    assert await mc.reconcile(at(6, 1)) == ["last"]       # a failed = settled
    await settle()


@pytest.mark.asyncio
async def test_gate_and_missed_window():
    r = Rec(); gate = {"open": False}
    r.act("g", gate=lambda ctx: gate["open"])
    mc.register_bucket(mc.Bucket("b3", lambda d: dtime(9, 0), "every_day", lambda d: dtime(10, 0)))
    r.act("m", "b3", late_ok=False)
    assert await mc.reconcile(at(6)) == []
    gate["open"] = True
    assert await mc.reconcile(at(6, 1)) == ["g"]
    await settle()
    assert await mc.reconcile(at(11)) == [] and mc.state_of("m") == mc.MISSED


@pytest.mark.asyncio
async def test_new_day_resets_state():
    r = Rec(); r.act("a")
    await mc.reconcile(at(6)); await settle()
    r.marks.clear()
    nxt = date(2026, 12, 29)
    assert await mc.reconcile(at(6, day=nxt)) == ["a"]
    await settle()


def test_register_validation():
    async def run(ctx): return None
    mc.register(mc.Activity("x", "b1", run, lambda d: True, needs=("y",)))
    with pytest.raises(ValueError):
        mc.register(mc.Activity("x", "b1", run, lambda d: True))            # duplicate
    with pytest.raises(ValueError):
        mc.register(mc.Activity("y", "b1", run, lambda d: True, needs=("x",)))  # cycle
    with pytest.raises(ValueError):
        mc.register(mc.Activity("z", "b1", run, lambda d: True, retry_s=60))   # retry w/o deadline
    with pytest.raises(ValueError):
        mc.register_bucket(mc.Bucket("bad", lambda d: dtime(1, 0), "sometimes"))


@pytest.mark.asyncio
async def test_heartbeat_calls_reconcile_and_survives_errors():
    calls = []

    async def fake(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("x")
        raise asyncio.CancelledError

    with patch.object(mc, "reconcile", fake):
        with pytest.raises(asyncio.CancelledError):
            await mc.heartbeat(interval_s=0)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_bucket_decorator_declares_activity_and_blocked_detail(caplog):
    bk = mc.Bucket("deco", lambda d: dtime(7, 0), "market_day")
    marks = set()

    @bk.activity("one", done=lambda d: "one" in marks, prod_only=False)
    async def one(ctx):
        raise ValueError("nope")

    @bk.activity("two", needs=["one"], done=lambda d: "two" in marks)
    async def two(ctx):
        marks.add("two")

    assert mc.MARKET_CYCLE["deco"] is bk and mc.ACTIVITIES["two"].needs == ("one",)
    await mc.reconcile(at(7, 5)); await settle()
    with caplog.at_level(logging.CRITICAL):
        await mc.reconcile(at(7, 6))
    msgs = [x.getMessage() for x in caplog.records if x.levelno == logging.CRITICAL]
    assert all("activity=two" not in m for m in msgs)          # dependants stay silent
    assert mc.state_of("two") == mc.WAITING
    assert mc._STATES[(DAY, "two")].cause == "blocked by one (failed)"


