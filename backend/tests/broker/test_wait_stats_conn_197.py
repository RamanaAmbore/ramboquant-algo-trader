"""#197 stage 2: limiter and conn-pool waits are counted per priority level."""
import asyncio

import pytest

from backend.brokers.priority import order_priority
from backend.brokers.rate_limiter import TokenBucketLimiter
from backend.brokers.service import perf
from backend.shared.helpers import wait_stats


@pytest.fixture(autouse=True)
def _reset():
    wait_stats.reset()
    perf._events.clear()
    yield
    wait_stats.reset()


def _rows():
    return {(r["resource"], r["level"]): r for r in wait_stats.snapshot()}


@pytest.mark.parametrize("priority_groups", [(), ("quote",)])
def test_limiter_counts_immediate_and_delayed_calls_per_level(priority_groups):
    lim = TokenBucketLimiter({"quote": (1, 0.1)}, priority_groups=priority_groups)
    lim.throttle("quote")
    with order_priority():
        lim.throttle("quote")
    lim.throttle("unknown")
    rows = _rows()
    assert set(rows) == {("limiter:quote", "normal"), ("limiter:quote", "order")}
    assert rows["limiter:quote", "normal"]["waited"] == 0
    assert rows["limiter:quote", "order"]["waited"] == 1
    assert rows["limiter:quote", "order"]["max_ms"] >= 50


def test_conn_pools_count_every_call_and_expose_it():
    async def go():
        assert await perf.run_call_as(None, "ACC", "quote", lambda: 1, [], {}) == 1
        assert await perf.run_call_as("order", "ACC", "quote", lambda: 2, [], {}) == 2
        assert await perf.offload_as(None, lambda: 3) == 3
        assert await perf.offload_as("order", lambda: 4) == 4

    asyncio.run(go())
    assert {k: r["n"] for k, r in _rows().items()} == {
        (res, lvl): 1 for res in ("conn-call-pool", "conn-book-pool")
        for lvl in ("normal", "order")}
    assert perf.snapshot()["waits"] == wait_stats.snapshot()
    assert not perf._events  # fast calls add no events
