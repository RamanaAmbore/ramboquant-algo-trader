"""Order priority on the broker throttles and across the conn-service wire."""
from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.testing import TestClient

from backend.brokers import rate_limiter
from backend.brokers.priority import (
    bind_priority,
    is_order_priority,
    order_priority,
)
from backend.brokers.rate_limiter import TokenBucketLimiter

PERIOD = 0.06          # one token per 60 ms; contended slots 66 ms apart


def _limiter() -> TokenBucketLimiter:
    try:
        return TokenBucketLimiter({"quote": (1, PERIOD)}, priority_groups=("quote",))
    except TypeError:          # limiter without lanes (pre-change)
        return TokenBucketLimiter({"quote": (1, PERIOD)})


def _until(cond, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "limiter did not reach the expected state"
        time.sleep(0.001)


def _run_queue(plan) -> list[tuple[str, float]]:
    """Drain the bucket, queue one waiter per (name, is_high) in `plan`, then
    release one slot at a time. Returns (name, grant time) in grant order.

    The limiter's clock is virtual and only this function moves it, so arrival
    order and grant times do not depend on how busy the machine is."""
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=time.sleep)
    out: list[tuple[str, float]] = []

    def work(name, high):
        with order_priority(high):
            lim.throttle("quote")
        out.append((name, now[0]))

    with patch.object(rate_limiter, "time", clock):
        lim = _limiter()
        lim.throttle("quote")
        lane = lim._lanes["quote"]
        queued = lambda: sum(len(q) for q in lane.levels.values())
        threads = []
        for i, (name, high) in enumerate(plan):
            threads.append(threading.Thread(target=work, args=(name, high), daemon=True))
            threads[-1].start()
            _until(lambda: queued() == i + 1)

        def advance(to):
            with lane.cond:
                now[0] = to
                lane.cond.notify_all()

        for granted in range(len(plan)):
            due = lane.slots[0]
            advance(due - 0.001)
            time.sleep(0.005)
            assert len(out) == granted, "a token was handed out before its slot"
            advance(due)
            _until(lambda: len(out) == granted + 1)
        for t in threads:
            t.join(timeout=10)
            assert not t.is_alive(), "a waiter was never released"
    return out


# -- limiter ------------------------------------------------------------------


def test_high_waiter_takes_the_next_slot_ahead_of_queued_normals():
    plan = [("n1", False), ("n2", False), ("n3", False), ("n4", False), ("h", True)]
    order = [n for n, _ in _run_queue(plan)]
    assert order == ["h", "n1", "n2", "n3", "n4"]


def test_normal_only_waiters_stay_fifo():
    plan = [(f"n{i}", False) for i in range(5)]
    order = [n for n, _ in _run_queue(plan)]
    assert order == [f"n{i}" for i in range(5)]


def test_rate_is_not_raised_by_high_waiters():
    plan = [(f"w{i}", i % 2 == 1) for i in range(8)]
    start = 1000.0  # the virtual clock's value when the bucket is drained
    stamps = [t for _, t in _run_queue(plan)]
    # Token k (after the drained one) is never handed out before k periods.
    for k, t in enumerate(stamps, start=1):
        assert t - start >= k * PERIOD - 0.005
    # ...and contended grants keep the padded 1.1x spacing overall.
    assert stamps[-1] - stamps[0] >= 7 * PERIOD


def test_normal_is_not_starved_by_a_stream_of_high_waiters():
    limit = rate_limiter.MAX_HIGH_STREAK
    total = limit * 2 + 1
    plan = [("n", False)] + [(f"h{i}", True) for i in range(total)]
    order = [n for n, _ in _run_queue(plan)]
    assert order.index("n") == limit
    assert [n for n in order if n != "n"] == [f"h{i}" for i in range(total)]


def test_new_normal_arrival_does_not_overtake_a_queued_high():
    order = [n for n, _ in _run_queue([("n1", False), ("h", True), ("late", False)])]
    assert order == ["h", "n1", "late"]


def test_interrupted_waiter_leaves_no_ticket_behind():
    lim = _limiter()
    lim.throttle("quote")
    lane = lim._lanes["quote"]
    with patch.object(lane.cond, "wait", side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            lim.throttle("quote")
    assert not any(lane.levels.values()) and not lane.slots
    lim.throttle("quote")          # still serves


def test_shared_order_path_buckets_have_lanes():
    from backend.brokers.adapters.dhan import _DHAN_RATE_LIMITER
    from backend.brokers.adapters.groww import _GROWW_RATE_LIMITER
    from backend.brokers.adapters.kite import _KITE_RATE_LIMITER
    assert set(_KITE_RATE_LIMITER._lanes) == {"quote", "orders", "history"}
    assert set(_DHAN_RATE_LIMITER._lanes) == {"orders", "margins", "history"}
    assert set(_GROWW_RATE_LIMITER._lanes) == {"orders", "data"}


def test_observer_gets_the_real_wait(monkeypatch):
    seen: list[tuple[str, float]] = []
    monkeypatch.setattr(rate_limiter, "_wait_observer", lambda g, s: seen.append((g, s)))
    lim = _limiter()
    lim.throttle("quote")
    lim.throttle("quote")
    assert len(seen) == 1 and seen[0][0] == "quote" and seen[0][1] >= PERIOD - 0.01


# -- context carriage ---------------------------------------------------------


def test_context_manager_resets_and_nests():
    assert not is_order_priority()
    with order_priority():
        with order_priority(False):
            assert is_order_priority()
        assert is_order_priority()
    assert not is_order_priority()
    with pytest.raises(ValueError), order_priority():
        raise ValueError
    assert not is_order_priority()


def test_to_thread_carries_run_in_executor_needs_bind():
    async def go():
        loop = asyncio.get_running_loop()
        with ThreadPoolExecutor(max_workers=1) as ex, order_priority():
            a = await asyncio.to_thread(is_order_priority)
            b = await loop.run_in_executor(ex, is_order_priority)
            c = await loop.run_in_executor(ex, bind_priority(is_order_priority))
            d = await loop.run_in_executor(ex, is_order_priority)   # no leak
        return a, b, c, d

    assert asyncio.run(go()) == (True, False, True, False)


def test_bind_priority_is_identity_without_priority():
    fn = MagicMock()
    assert bind_priority(fn) is fn
    with order_priority():
        bound = bind_priority(time.sleep)
    assert bound.__name__ == "sleep"


# -- wire ---------------------------------------------------------------------


def _remote_body(high: bool) -> dict:
    from backend.brokers.client import remote_broker
    resp = MagicMock(is_success=True)
    resp.json.return_value = {"ok": True, "result": {}}
    client = MagicMock()
    client.post.return_value = resp
    with patch.object(remote_broker, "_get_client", return_value=client), \
            patch.object(remote_broker, "_deploy_branch", return_value="main"), \
            order_priority(high):
        remote_broker.RemoteBroker("ZG0790").quote(["NSE:X"])
    return client.post.call_args.kwargs["json"]


def test_remote_broker_body_unchanged_without_priority():
    assert _remote_body(False) == {"args": [["NSE:X"]], "kwargs": {}}


def test_remote_broker_sends_priority_outside_kwargs():
    assert _remote_body(True) == {
        "args": [["NSE:X"]], "kwargs": {}, "priority": "order", "level": 2}


@pytest.mark.parametrize("high", [False, True])
def test_book_clients_send_header_only_with_priority(high):
    from backend.brokers.client import api, sync
    expected = ({"headers": {"X-Ramboq-Level": "2", "X-Ramboq-Priority": "order"}}
                if high else {})
    s_client, a_client = MagicMock(), MagicMock()
    a_client.get = AsyncMock()
    with patch.object(sync, "_get_client", return_value=s_client), \
            patch.object(api, "get_client", return_value=a_client), \
            order_priority(high):
        sync._fetch_per_account("/internal/positions")
        asyncio.run(api._fetch_per_account("/internal/margins"))
    s_client.get.assert_called_once_with("/internal/positions", **expected)
    a_client.get.assert_called_once_with("/internal/margins", **expected)


@pytest.fixture
def conn_app():
    with patch("backend.brokers.service.app._init_connections_on_startup", new_callable=AsyncMock), \
         patch("backend.brokers.service.app._start_kite_ticker", new_callable=AsyncMock):
        from backend.brokers.service.app import create_app
        yield create_app()


@pytest.mark.parametrize("extra,expected", [
    ({}, False),                        # old API process: no field
    ({"priority": "order"}, True),
    ({"priority": "something"}, False),
])
def test_conn_service_applies_priority_in_the_worker(conn_app, extra, expected):
    seen: list[tuple[bool, str]] = []
    broker = MagicMock()
    broker.quote.side_effect = lambda *a, **k: seen.append(
        (is_order_priority(), threading.current_thread().name)) or {}
    with TestClient(app=conn_app) as client, \
         patch("backend.brokers.registry.get_broker", return_value=broker):
        r = client.post("/internal/broker/ZG0790/call/quote",
                        json={"args": [["NSE:X"]], "kwargs": {}, **extra})
    assert r.json()["ok"] is True
    assert seen[0][0] is expected
    assert seen[0][1].startswith("conn-prio" if expected else "conn-call")
    broker.quote.assert_called_once_with(["NSE:X"])


@pytest.mark.parametrize("kind", ["positions", "holdings", "margins"])
@pytest.mark.parametrize("high", [False, True])
def test_conn_book_routes_apply_priority(conn_app, kind, high):
    seen: list[tuple[bool, str]] = []

    def fake(**_):
        seen.append((is_order_priority(), threading.current_thread().name))
        return []

    headers = {"X-Ramboq-Priority": "order"} if high else {}
    with TestClient(app=conn_app) as client, \
         patch(f"backend.brokers.broker_apis.fetch_{kind}", side_effect=fake):
        r = client.get(f"/internal/{kind}", headers=headers)
    assert r.status_code == 200
    assert seen[0][0] is high
    assert seen[0][1].startswith("conn-prio") is high


def test_high_call_is_not_queued_behind_a_full_normal_pool(monkeypatch):
    from backend.brokers.service import perf
    monkeypatch.setattr(perf, "_executor", ThreadPoolExecutor(max_workers=1))
    monkeypatch.setattr(perf, "_workers", 1)
    release = threading.Event()

    async def go():
        parked = [asyncio.ensure_future(
            perf.run_call("ZG0790", "quote", lambda: release.wait(5), [], {}))
            for _ in range(3)]
        await asyncio.sleep(0.02)
        with order_priority():
            got = await asyncio.wait_for(
                perf.run_call("ZG0790", "quote", is_order_priority, [], {}), 1)
        counts = (perf._busy, perf._queued)
        release.set()
        await asyncio.gather(*parked)
        return got, counts

    try:
        assert asyncio.run(go()) == (True, (1, 2))   # high call not counted
    finally:
        release.set()
        perf._executor.shutdown()


def test_throttle_wait_log_names_the_order_lane():
    from backend.brokers.service import perf
    perf._events.clear()
    with order_priority():
        perf._on_throttle_wait("quote", 1.0)
    perf._on_throttle_wait("quote", 1.0)
    assert [e.get("lane") for e in perf._events] == ["order", None]
    perf._events.clear()
