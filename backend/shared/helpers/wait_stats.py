"""How long work waits for a shared resource, per priority level (#197 stage 2).

Measurement only: nothing here orders, delays or rejects work. One counter per
(resource, level), in memory, per process, reset on restart. The levels are
"L1".."L4" (`backend/brokers/priority.py`).

Read it:
  * log: `grep "PERF kind=WAITS"` (one line per counter, at most every 15 min,
    written when work is recorded);
  * API process: `waits` in `GET /api/admin/perf/recent`;
  * conn service: `waits` in `GET /internal/perf` on the conn socket.

Stdlib only apart from the logger: imported by the API and the conn service.
"""
from __future__ import annotations

import threading
import time
from bisect import bisect_left
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

from backend.brokers.priority import bind_priority, current_level as _priority_level
from backend.shared.helpers.ramboq_logger import get_logger

# Under `backend.api.perf`, which log_store skips: never reaches log_events or alerts.
logger = get_logger("backend.api.perf.waits")

SUMMARY_EVERY_S = 900.0
_WAITED_FROM_MS = 10.0     # below this a call counts as not having waited
_BUCKET_MS = (10.0, 100.0, 250.0, 1000.0, 3000.0)
_BUCKET_NAMES = ("le_10ms", "le_100ms", "le_250ms", "le_1s", "le_3s", "gt_3s")

_lock = threading.Lock()
_stats: dict[tuple[str, str], dict[str, Any]] = {}
_last_summary = time.monotonic()


def current_level() -> str:
    return f"L{_priority_level()}"


def record(resource: str, wait_s: float, level: str | None = None) -> None:
    """Count one call that waited `wait_s` (0 for none). Never raises."""
    global _last_summary
    try:
        level = level or current_level()
        ms = max(0.0, wait_s * 1000.0)
        now = time.monotonic()
        with _lock:
            s = _stats.get((resource, level))
            if s is None:
                s = _stats[(resource, level)] = {
                    "n": 0, "waited": 0, "sum_ms": 0.0, "max_ms": 0.0,
                    "buckets": [0] * len(_BUCKET_NAMES)}
            s["n"] += 1
            s["waited"] += ms > _WAITED_FROM_MS
            s["sum_ms"] += ms
            s["max_ms"] = max(s["max_ms"], ms)
            s["buckets"][bisect_left(_BUCKET_MS, ms)] += 1
            due = now - _last_summary >= SUMMARY_EVERY_S
            if due:
                _last_summary = now
        if due:
            log_summary()
    except Exception:  # noqa: BLE001 - measurement must never break a call
        pass


def snapshot() -> list[dict[str, Any]]:
    with _lock:
        return [
            {"resource": res, "level": lvl, "n": s["n"], "waited": s["waited"],
             "avg_ms": round(s["sum_ms"] / s["n"], 1), "max_ms": round(s["max_ms"], 1),
             **dict(zip(_BUCKET_NAMES, s["buckets"]))}
            for (res, lvl), s in sorted(_stats.items())
        ]


def log_summary() -> None:
    for row in snapshot():
        logger.info("PERF kind=WAITS %s", " ".join(f"{k}={v}" for k, v in row.items()))


def reset() -> None:
    global _last_summary
    with _lock:
        _stats.clear()
        _last_summary = time.monotonic()


def timed(resource: str, fn: Callable, level: str | None = None) -> Callable:
    """`fn` wrapped to record the time from now until it starts running.
    The level is the caller's at wrap time unless given."""
    level = level or current_level()
    queued = time.monotonic()

    def _timed(*args: Any, **kwargs: Any) -> Any:
        record(resource, time.monotonic() - queued, level)
        return fn(*args, **kwargs)

    return _timed


class TimedExecutor(ThreadPoolExecutor):
    """ThreadPoolExecutor that records each task's queue wait and runs it at the
    submitter's priority level. `level` fixes the counter's level for a
    single-purpose pool; else the submitter's is used."""

    def __init__(self, *args: Any, resource: str, level: str | None = None,
                 **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._resource = resource
        self._level = level

    def submit(self, fn: Callable, /, *args: Any, **kwargs: Any) -> Future:
        return super().submit(timed(self._resource, bind_priority(fn), self._level), *args, **kwargs)
