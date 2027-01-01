"""#197 stage 2: queue waits are counted per resource and priority level,
without changing what runs or what it returns."""
import asyncio
import contextvars
import threading
import time

import pytest

from backend.api.algo import chase
from backend.api.background_tasks import _common
from backend.api.helpers import latency_log, quote_gateway
from backend.brokers.priority import order_priority
from backend.shared.helpers import wait_stats


@pytest.fixture(autouse=True)
def _reset():
    wait_stats.reset()
    yield
    wait_stats.reset()


def _row(resource, level):
    return next(r for r in wait_stats.snapshot()
                if (r["resource"], r["level"]) == (resource, level))


def test_zero_waits_are_counted_and_levels_are_separate():
    wait_stats.record("x", 0.0)
    with order_priority():
        wait_stats.record("x", 0.5)
    assert (_row("x", "normal")["n"], _row("x", "normal")["waited"]) == (1, 0)
    order = _row("x", "order")
    assert (order["n"], order["waited"], order["max_ms"], order["le_1s"]) == (1, 1, 500.0, 1)


def test_executor_records_queue_wait_not_run_time():
    pool = wait_stats.TimedExecutor(max_workers=1, resource="p")
    first = pool.submit(time.sleep, 0.2)
    second = pool.submit(lambda a, b=0: a + b, 1, b=2)
    assert (first.result(), second.result()) == (None, 3)
    pool.shutdown()
    row = _row("p", "normal")
    assert row["n"] == 2 and row["waited"] == 1 and 150 < row["max_ms"] < 1000
    assert row["le_10ms"] == 1  # the 200 ms run itself is not a wait


def test_executor_keeps_context_exceptions_and_submitter_level():
    var = contextvars.ContextVar("v", default="none")

    async def go():
        pool = wait_stats.TimedExecutor(max_workers=1, resource="d")
        asyncio.get_running_loop().set_default_executor(pool)
        var.set("here")
        assert await asyncio.to_thread(var.get) == "here"
        with order_priority():
            await asyncio.to_thread(int, "1")
        with pytest.raises(ValueError):
            await asyncio.to_thread(int, "no")

    asyncio.run(go())
    assert _row("d", "normal")["n"] == 2 and _row("d", "order")["n"] == 1


def test_a_broken_recorder_does_not_break_the_call(monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(wait_stats, "_stats", None)
        pool = wait_stats.TimedExecutor(max_workers=1, resource="p")
        assert pool.submit(int, "7").result() == 7
        pool.shutdown()


def test_api_pools_report_under_their_own_name():
    for pool in (quote_gateway.QUOTE_EXECUTOR, quote_gateway.ORDER_EXECUTOR,
                 chase._executor, _common._executor):
        pool.submit(threading.get_ident).result()
    assert {(r["resource"], r["level"]) for r in wait_stats.snapshot()} >= {
        ("quote-pool", "normal"), ("order-quote-pool", "order"),
        ("chase-pool", "order"), ("bg-pool", "normal")}


def test_admin_perf_payload_carries_waits():
    wait_stats.record("x", 0.0)
    assert latency_log.recent()["waits"][0]["resource"] == "x"


def test_summary_is_logged_when_due(monkeypatch):
    lines = []
    monkeypatch.setattr(wait_stats.logger, "info", lambda msg, *a: lines.append(msg % a))
    wait_stats.record("x", 0.0)
    assert lines == []
    monkeypatch.setattr(wait_stats, "SUMMARY_EVERY_S", 0.0)
    wait_stats.record("x", 0.0)
    assert len(lines) == 1 and lines[0].startswith("PERF kind=WAITS resource=x level=normal n=2")
