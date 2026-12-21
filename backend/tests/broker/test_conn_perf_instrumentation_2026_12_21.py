"""conn-service latency instrumentation + dedicated call executor (2026-12-21)."""
from __future__ import annotations

import logging
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.testing import TestClient

from backend.brokers.service import perf


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    perf._events.clear()
    monkeypatch.setattr(perf, "_last_saturated_log", 0.0)
    yield
    perf._events.clear()


@pytest.fixture
def conn_app():
    with patch('backend.brokers.service.app._init_connections_on_startup', new_callable=AsyncMock), \
         patch('backend.brokers.service.app._start_kite_ticker', new_callable=AsyncMock):
        from backend.brokers.service.app import create_app
        yield create_app()


def _call(client, method="quote", account="ZG0790"):
    return client.post(f"/internal/broker/{account}/call/{method}",
                       json={"args": [["NSE:X"]], "kwargs": {}})


def test_slow_call_emits_masked_conn_perf(conn_app, monkeypatch):
    monkeypatch.setenv("RAMBOQ_CONN_SLOW_CALL_MS", "50")
    broker = MagicMock()
    broker.quote.side_effect = lambda *a, **k: (time.sleep(0.12), {"ok": 1})[1]
    msgs: list[str] = []

    class _H(logging.Handler):
        def emit(self, record):
            msgs.append(record.getMessage())
    h = _H()
    perf.logger.addHandler(h)
    with TestClient(app=conn_app) as client, \
         patch('backend.brokers.registry.get_broker', return_value=broker):
        r = _call(client)
    assert r.json()["ok"] is True
    ev = [e for e in perf._events if e["kind"] == "SLOW-CALL"]
    assert len(ev) == 1 and ev[0]["method"] == "quote"
    assert "ZG0790" not in str(ev[0])
    assert ev[0]["exec_ms"] >= 100 and ev[0]["wait_ms"] < ev[0]["exec_ms"]
    perf.logger.removeHandler(h)
    assert len(msgs) == 1 and msgs[0].startswith("CONN-PERF kind=SLOW-CALL method=quote account=")
    assert "ZG0790" not in msgs[0]


def test_fast_call_is_silent(conn_app, monkeypatch):
    monkeypatch.setenv("RAMBOQ_CONN_SLOW_CALL_MS", "5000")
    broker = MagicMock()
    broker.quote.return_value = {}
    with TestClient(app=conn_app) as client, \
         patch('backend.brokers.registry.get_broker', return_value=broker):
        _call(client)
    assert not perf._events


def test_wait_vs_exec_split_when_pool_is_full(monkeypatch):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(perf, "_executor", ThreadPoolExecutor(max_workers=1))
    monkeypatch.setattr(perf, "_workers", 1)
    monkeypatch.setenv("RAMBOQ_CONN_SLOW_CALL_MS", "50")

    async def go():
        fn = lambda: time.sleep(0.15)
        await asyncio.gather(*[perf.run_call("ZG0790", "quote", fn, [], {}) for _ in range(2)])
    asyncio.run(go())
    evs = sorted((e for e in perf._events if e["kind"] == "SLOW-CALL"), key=lambda e: e["wait_ms"])
    assert len(evs) == 2
    assert evs[0]["wait_ms"] < 50 and evs[1]["wait_ms"] >= 100
    assert all(e["exec_ms"] >= 140 for e in evs)
    perf._executor.shutdown()


def test_saturation_logged_once_per_window(monkeypatch):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(perf, "_executor", ThreadPoolExecutor(max_workers=1))
    monkeypatch.setattr(perf, "_workers", 1)
    monkeypatch.setenv("RAMBOQ_CONN_SLOW_CALL_MS", "100000")

    async def go():
        fn = lambda: time.sleep(0.1)
        tasks = [asyncio.ensure_future(perf.run_call("ZG0790", "quote", fn, [], {})) for _ in range(5)]
        for _ in range(4):          # later submits see busy>=workers and queued>0
            await asyncio.sleep(0.01)
            perf._maybe_log_saturated()
        await asyncio.gather(*tasks)
    asyncio.run(go())
    sat = [e for e in perf._events if e["kind"] == "QUEUE-SATURATED"]
    assert len(sat) == 1 and sat[0]["queued"] > 0 and sat[0]["workers"] == 1
    perf._executor.shutdown()


def test_dedicated_executor_thread_and_env_size(conn_app, monkeypatch):
    monkeypatch.setattr(perf, "_executor", None)
    monkeypatch.setenv("RAMBOQ_CONN_CALL_WORKERS", "3")
    names = []
    broker = MagicMock()
    broker.quote.side_effect = lambda *a, **k: names.append(threading.current_thread().name) or {}
    with TestClient(app=conn_app) as client, \
         patch('backend.brokers.registry.get_broker', return_value=broker):
        _call(client)
    assert names and names[0].startswith("conn-call")
    assert perf._workers == 3
    perf._executor.shutdown()
    perf._executor = None


def test_exception_semantics_preserved(conn_app):
    broker = MagicMock()
    broker.quote.side_effect = ValueError("boom")
    with TestClient(app=conn_app) as client, \
         patch('backend.brokers.registry.get_broker', return_value=broker):
        r = _call(client)
    assert r.json()["ok"] is False and r.json()["error_type"] == "ValueError"


def test_throttle_wait_logged_with_account(monkeypatch):
    import asyncio
    from backend.brokers.rate_limiter import TokenBucketLimiter
    lim = TokenBucketLimiter({"quote": (1, 1.0)})

    def fn():
        lim.throttle("quote")
        lim.throttle("quote")      # second one sleeps ~1.1s

    asyncio.run(perf.run_call("ZG0790", "quote", fn, [], {}))
    th = [e for e in perf._events if e["kind"] == "THROTTLE-WAIT"]
    assert len(th) == 1 and th[0]["wait_ms"] > 250 and "ZG0790" not in str(th[0])


def test_throttle_short_wait_not_logged():
    perf._on_throttle_wait("quote", 0.1)
    assert not perf._events


def test_internal_perf_endpoint_bounded_and_masked(conn_app):
    for i in range(perf._EVENTS_MAX + 50):
        perf._record("SLOW-CALL", "x", account=perf._masked("ZG0790"), n=i)
    with TestClient(app=conn_app) as client:
        r = client.get("/internal/perf")
    body = r.json()
    assert r.status_code == 200
    assert len(body["events"]) == perf._EVENTS_MAX
    assert body["events"][-1]["n"] == perf._EVENTS_MAX + 49
    assert "ZG0790" not in r.text
    assert {"workers", "busy", "queued"} <= set(body["executor"])


def test_bad_env_falls_back(monkeypatch):
    monkeypatch.setenv("RAMBOQ_CONN_SLOW_CALL_MS", "abc")
    assert perf.slow_threshold_ms() == 1000.0


def test_perf_logger_not_dispatch_shaped():
    from backend.shared.helpers.log_store import _SKIP_PREFIXES
    assert perf.logger.name == "backend.brokers.service.perf"
    # INFO + no alert_event extra => never alert-dispatched (dispatch needs
    # alert_event or >=ERROR); name stays outside skip list like backend.api.perf.
    assert not perf.logger.name.startswith(_SKIP_PREFIXES)
