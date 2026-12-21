"""Quote gateway + PERF diagnostics (2026-12-21). Patched broker objects only."""
import asyncio
import logging
import threading
import time

import pytest

from backend.api.helpers import latency_log, quote_gateway as qg
from backend.api.auth_guard import admin_guard


class _Broker:
    def __init__(self, delay=0.15, resp=None, fail=False):
        self.calls = 0
        self.threads = []
        self.delay, self.fail = delay, fail
        self.resp = resp if resp is not None else {"MCX:X": {"last_price": 100.0}}

    def quote(self, keys):
        self.calls += 1
        self.threads.append(threading.current_thread().name)
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("boom")
        return self.resp


@pytest.fixture(autouse=True)
def _clean():
    qg.reset_for_tests()
    latency_log.reset()
    yield
    qg.reset_for_tests()
    latency_log.reset()


def run(coro):
    return asyncio.run(coro)


def test_coalescing_n_callers_one_broker_call():
    b = _Broker()

    async def go():
        return await asyncio.gather(*[
            qg.gateway_quote(b, ["MCX:X"], 5.0, "t") for _ in range(6)])
    out = run(go())
    assert b.calls == 1
    assert all(o == b.resp for o in out)
    assert any(e["kind"] == "COALESCED" and e["coalesced"] > 1 for e in latency_log.recent()["events"])


def test_key_order_insensitive():
    b = _Broker()

    async def go():
        await asyncio.gather(qg.gateway_quote(b, ["A", "B"], 5.0), qg.gateway_quote(b, ["B", "A", "A"], 5.0))
    run(go())
    assert b.calls == 1


def test_bounded_executor_used_not_default_pool():
    b = _Broker(delay=0.01)
    run(qg.gateway_quote(b, ["MCX:X"], 5.0))
    assert b.threads and all(t.startswith("ramboq-quote") for t in b.threads)
    assert qg.QUOTE_EXECUTOR._max_workers == 8


def test_cached_first_returns_immediately_and_refreshes(monkeypatch):
    b = _Broker(delay=0.05)

    async def go():
        await qg.gateway_quote(b, ["MCX:X"], 5.0)
        assert b.calls == 1
        b.resp = {"MCX:X": {"last_price": 101.0}}
        b.delay = 0.5
        qg._last_good["MCX:X"] = (time.monotonic() - 1.5, {"MCX:X": {"last_price": 100.0}}, time.time() - 1.5)
        t0 = time.monotonic()
        r = await qg.gateway_quote(b, ["MCX:X"], 5.0)
        assert time.monotonic() - t0 < 0.1          # did not wait for the broker
        assert r["MCX:X"]["last_price"] == 100.0
        await asyncio.sleep(0.8)                      # background refresh landed
        assert b.calls == 2
        assert qg._last_good["MCX:X"][1]["MCX:X"]["last_price"] == 101.0
    run(go())


def test_timeout_does_not_pile_up_work_and_logs():
    b = _Broker(delay=0.6)

    async def go():
        r = []
        for _ in range(4):                            # each times out at 0.1s
            r.append(await qg.gateway_quote(b, ["MCX:X"], 0.1, "t"))
        await asyncio.sleep(0.7)
        return r
    out = run(go())
    assert out == [{}] * 4                            # no cached value -> empty, never data
    assert b.calls == 1                               # joined the same in-flight call
    kinds = [e["kind"] for e in latency_log.recent()["events"]]
    assert "TIMEOUT" in kinds


def test_stale_served_on_timeout_with_age_and_source():
    b = _Broker(delay=0.5)
    qg._last_good["MCX:X"] = (time.monotonic() - 5, {"MCX:X": {"last_price": 7.0}}, time.time() - 5)
    r = run(qg.gateway_quote(b, ["MCX:X"], 0.05, "t"))
    assert r["MCX:X"]["last_price"] == 7.0
    assert qg.is_stale(r) and qg.is_stale(r["MCX:X"])
    assert abs(r["MCX:X"].as_of - (time.time() - 5)) < 2      # real capture time, not serve time
    assert abs(qg.stale_as_of(r) - r.as_of) < 1e-6
    ev = [e for e in latency_log.recent()["events"] if e["kind"] == "STALE-SERVED"][0]
    assert ev["source"] == "cached" and ev["age_s"] >= 5


def test_too_old_cache_not_served_and_failure_not_data():
    b = _Broker(fail=True, delay=0.0)
    qg._last_good["MCX:X"] = (time.monotonic() - 999, {"MCX:X": {"last_price": 7.0}}, time.time() - 999)
    assert run(qg.gateway_quote(b, ["MCX:X"], 1.0)) == {}


def test_strict_raises_and_never_stores_empty():
    b = _Broker(resp={}, delay=0.0)
    run(qg.gateway_quote(b, ["MCX:X"], None, strict=True))
    assert "MCX:X" not in qg._last_good
    bf = _Broker(fail=True, delay=0.0)
    with pytest.raises(RuntimeError):
        run(qg.gateway_quote(bf, ["MCX:Y"], None, strict=True))


def test_slow_call_logged_with_threshold(monkeypatch, caplog):
    monkeypatch.setattr(latency_log, "slow_call_ms", lambda: 50)
    b = _Broker(delay=0.15)
    with caplog.at_level(logging.INFO, logger="backend.api.perf"):
        run(qg.gateway_quote(b, ["MCX:X"], 5.0, "quote"))
    ev = [e for e in latency_log.recent()["events"] if e["kind"] == "SLOW-CALL"]
    assert ev and ev[0]["what"] == "quote" and ev[0]["key"] == "MCX:X" and ev[0]["ms"] >= 50


def test_perf_lines_not_routed_to_alerts():
    from backend.shared.helpers import log_store
    rec = logging.LogRecord("backend.api.perf", logging.INFO, "", 0, "PERF kind=TIMEOUT", None, None)
    assert rec.name.startswith(log_store._SKIP_PREFIXES)
    assert getattr(rec, "alert_event", None) is None
    assert latency_log.logger.name == "backend.api.perf"


def test_ring_buffer_bounded_and_route_stats():
    for i in range(700):
        latency_log.emit("TIMEOUT", what="x", key=str(i))
    assert len(latency_log.recent()["events"]) == 500
    for ms in (10, 20, 30, 40, 5000):
        latency_log.note_route("GET", "/api/positions", ms, 200)
    st = latency_log.recent()["routes"]["GET /api/positions"]
    assert st["n"] == 5 and st["max"] == 5000 and st["p50"] == 30
    assert any(e["kind"] == "SLOW-ROUTE" for e in latency_log.recent()["events"])


def test_executor_busy_logged(monkeypatch):
    monkeypatch.setattr(latency_log, "executor_queue_threshold", lambda: 1)

    class Ex:
        class _q:
            @staticmethod
            def qsize():
                return 5
        _work_queue = _q
        _threads = {1, 2}
    latency_log.note_executor(Ex, "x")
    assert any(e["kind"] == "EXECUTOR-BUSY" for e in latency_log.recent()["events"])


def test_route_middleware_measures_heavy_only():
    from backend.api.middleware.route_latency import RouteLatencyMiddleware

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def go(path):
        mw = RouteLatencyMiddleware()
        async def send(m): pass
        async def recv(): return {}
        await mw.handle({"type": "http", "path": path, "method": "GET"}, recv, send, app)
    run(go("/api/holdings/"))
    run(go("/api/news"))
    run(go("/api/quotes/stream"))
    keys = list(latency_log.recent()["routes"])
    assert keys == ["GET /api/holdings/"]


def test_endpoint_requires_admin_and_returns_payload():
    from backend.api.routes.perf_admin import PerfAdminController
    assert admin_guard in PerfAdminController.guards
    assert PerfAdminController.path == "/api/admin/perf"
    latency_log.emit("TIMEOUT", what="x", key="k")
    out = run(PerfAdminController.recent.fn(PerfAdminController(owner=None), limit=10))
    assert out["events"][-1]["kind"] == "TIMEOUT" and "routes" in out


def test_settings_seeded():
    import backend.shared.helpers.settings as st
    keys = {r[1] for name in dir(st) for r in (getattr(st, name) if isinstance(getattr(st, name), (list, tuple)) else [])
            if isinstance(r, tuple) and len(r) > 2}
    for k in ("perf.slow_call_ms", "perf.slow_route_ms", "perf.executor_queue_depth",
              "quote.cached_first_s", "quote.stale_max_s"):
        assert k in keys


def test_default_executor_enlarged():
    async def go():
        qg.configure_default_executor(16)
        return asyncio.get_running_loop()._default_executor._max_workers
    assert run(go()) == 16


def test_raise_on_fail_keeps_caller_fallback_but_serves_stale_first():
    b = _Broker(delay=0.5)
    with pytest.raises(asyncio.TimeoutError):
        run(qg.gateway_quote(b, ["MCX:Z"], 0.05, "t", raise_on_fail=True))
    qg.reset_for_tests()
    qg._last_good["MCX:Z"] = (time.monotonic() - 5, {"MCX:Z": {"last_price": 1.0}}, time.time() - 5)
    assert run(qg.gateway_quote(b, ["MCX:Z"], 0.05, "t", raise_on_fail=True))["MCX:Z"]["last_price"] == 1.0


def test_fresh_response_is_unmarked():
    b = _Broker(delay=0.0)
    r = run(qg.gateway_quote(b, ["MCX:X"], 5.0))
    assert not qg.is_stale(r) and not qg.is_stale(r["MCX:X"]) and qg.stale_as_of(r) is None


def test_strict_and_allow_stale_false_never_stale():
    b = _Broker(delay=0.5)
    qg._last_good["MCX:X"] = (time.monotonic() - 5, {"MCX:X": {"last_price": 7.0}}, time.time() - 5)
    with pytest.raises(asyncio.TimeoutError):
        run(qg.gateway_quote(b, ["MCX:X"], 0.05, "t", strict=True))
    qg.reset_for_tests()
    qg._last_good["MCX:X"] = (time.monotonic() - 5, {"MCX:X": {"last_price": 7.0}}, time.time() - 5)
    assert run(qg.gateway_quote(b, ["MCX:X"], 0.05, "t", allow_stale=False)) == {}


def test_default_stale_window_is_10s():
    assert qg.DEFAULT_STALE_MAX_S == 10.0
    b = _Broker(delay=0.5)
    qg._last_good["MCX:X"] = (time.monotonic() - 11, {"MCX:X": {"last_price": 7.0}}, time.time() - 11)
    assert run(qg.gateway_quote(b, ["MCX:X"], 0.05, "t")) == {}


def test_stale_quote_reports_source_cached_not_live():
    from backend.api.routes.options_quote_helpers import _ltp_from_quote
    sq = qg.StaleQuote({"last_price": 5.0})
    assert _ltp_from_quote(sq) == (5.0, "cached")
    assert _ltp_from_quote({"last_price": 5.0}) == (5.0, "live")


def test_spot_4a_stale_via_timeout(monkeypatch):
    from backend.api.routes import options_helpers as oh
    from backend.api.routes.options_quote_helpers import _ltp_from_quote, _prev_close_from_quote
    real = asyncio.wait_for

    async def short(aw, timeout):
        return await real(aw, 0.05)
    monkeypatch.setattr(qg.asyncio, "wait_for", short)
    b = _Broker(delay=0.5)
    qg._last_good["MCX:GOLD27FEBFUT"] = (time.monotonic() - 3, {"MCX:GOLD27FEBFUT": {"last_price": 9.0}}, time.time() - 3)
    hit = run(oh._commodity_spot_4a("GOLD", "GOLD27FEBFUT", b, lambda *a: None,
                                    _ltp_from_quote, _prev_close_from_quote))
    assert hit[0] == 9.0 and hit[1] == "cached"


def test_chain_quotes_stale_fields_real_as_of():
    from backend.api.routes.options_chain_helpers import _chain_quotes_stale_fields
    assert _chain_quotes_stale_fields({"A": {"last_price": 1}}) == {}
    sq = qg.StaleQuote({"last_price": 1})
    sq.as_of = time.time() - 4
    f = _chain_quotes_stale_fields({"A": sq})
    assert f["stale"] is True and "IST" in f["message"] and "as of" in f["message"]
