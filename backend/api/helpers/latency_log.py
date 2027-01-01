"""Latency and staleness diagnostics (2026-12-21).

One structured INFO line per notable event, written to the logger
``backend.api.perf`` (listed in ``log_store._SKIP_PREFIXES`` so these lines
never reach ``log_events`` or the alert/event-agent pipeline), plus a bounded
in-memory ring buffer and rolling per-route percentiles served read-only at
``GET /api/admin/perf/recent``.

Line format::

    PERF kind=SLOW-CALL what=quote key=MCX:GOLDM27JANFUT ms=5012 queue_depth=7 coalesced=3

Kinds: SLOW-CALL, TIMEOUT, STALE-SERVED, COALESCED, EXECUTOR-BUSY, SLOW-ROUTE.
Grep with ``grep PERF`` in the journal or ``.log/api_log_file``.

Never logs account identifiers; callers pass keys/paths only.  No DB writes.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Optional

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers import wait_stats
from backend.shared.helpers.settings import get_float, get_int

logger = get_logger("backend.api.perf")

RING_SIZE: int = 500
_ring: "deque[dict[str, Any]]" = deque(maxlen=RING_SIZE)
_route_samples: "deque[tuple[float, str, float, int]]" = deque(maxlen=20000)
_lock = threading.Lock()

# Heavy routes measured by the middleware (path prefixes).
HEAVY_ROUTE_PREFIXES: tuple[str, ...] = (
    "/api/positions", "/api/holdings", "/api/funds", "/api/orders",
    "/api/options/strategy-analytics", "/api/quote",
)
# Long-lived streams are not request latency.
EXCLUDED_ROUTE_PREFIXES: tuple[str, ...] = ("/api/quotes/stream",)



def slow_call_ms() -> int:
    return get_int("perf.slow_call_ms", 1000)


def slow_route_ms() -> int:
    return get_int("perf.slow_route_ms", 2000)


def executor_queue_threshold() -> int:
    return get_int("perf.executor_queue_depth", 4)


def window_minutes() -> int:
    return get_int("perf.window_minutes", 15)


def _safe(v: Any) -> str:
    return str(v).replace("\n", " ").replace("\r", " ")[:200]


def emit(kind: str, **fields: Any) -> dict[str, Any]:
    """Log one PERF line and append it to the ring buffer."""
    ev: dict[str, Any] = {"ts": time.time(), "kind": kind}
    ev.update({k: v for k, v in fields.items() if v is not None})
    with _lock:
        _ring.append(ev)
    body = " ".join(f"{k}={_safe(v)}" for k, v in ev.items() if k != "ts")
    try:
        logger.info("PERF %s", body)
    except Exception:  # noqa: BLE001 - diagnostics must never break callers
        pass
    return ev


def pool_stats(executor: Any) -> tuple[int, int]:
    """(queue_depth, busy_threads) sampled from a ThreadPoolExecutor."""
    try:
        depth = executor._work_queue.qsize()
        threads = executor._threads
        idle = getattr(executor, "_idle_semaphore", None)
        idle_n = getattr(idle, "_value", 0) if idle is not None else 0
        return depth, max(0, len(threads) - idle_n)
    except Exception:  # noqa: BLE001
        return 0, 0


def note_executor(executor: Any, name: str) -> None:
    depth, busy = pool_stats(executor)
    if depth >= executor_queue_threshold():
        emit("EXECUTOR-BUSY", what=name, queue_depth=depth, busy=busy)


def note_call(what: str, key: str, ms: float, queue_depth: int = 0, coalesced: int = 1) -> None:
    if ms >= slow_call_ms():
        emit("SLOW-CALL", what=what, key=key, ms=int(ms),
             queue_depth=queue_depth, coalesced=coalesced)
    elif coalesced > 1:
        emit("COALESCED", what=what, key=key, coalesced=coalesced)


def note_timeout(what: str, key: str, budget_s: float, queue_depth: int = 0) -> None:
    emit("TIMEOUT", what=what, key=key, budget_s=budget_s, queue_depth=queue_depth)


def note_stale_served(what: str, key: str, age_s: float, source: str) -> None:
    emit("STALE-SERVED", what=what, key=key, age_s=round(age_s, 1), source=source)


def note_route(method: str, path: str, ms: float, status: int) -> None:
    with _lock:
        _route_samples.append((time.time(), f"{method} {path}", ms, status))
    if ms >= slow_route_ms():
        emit("SLOW-ROUTE", method=method, path=path, ms=int(ms), status=status)


def _pct(vals: list[float], p: float) -> float:
    s = sorted(vals)
    return round(s[min(len(s) - 1, int(p * len(s)))], 1)


def route_stats(now: Optional[float] = None) -> dict[str, dict[str, float]]:
    cutoff = (now or time.time()) - window_minutes() * 60
    by: dict[str, list[float]] = {}
    with _lock:
        for ts, label, ms, _st in _route_samples:
            if ts >= cutoff:
                by.setdefault(label, []).append(ms)
    return {k: {"n": len(v), "p50": _pct(v, 0.5), "p95": _pct(v, 0.95),
                "max": round(max(v), 1)} for k, v in by.items()}


def recent(limit: int = RING_SIZE) -> dict[str, Any]:
    with _lock:
        events = list(_ring)[-limit:]
    return {"events": events, "routes": route_stats(), "waits": wait_stats.snapshot(),
            "window_minutes": window_minutes(), "ring_size": RING_SIZE}


def reset() -> None:
    with _lock:
        _ring.clear()
        _route_samples.clear()
