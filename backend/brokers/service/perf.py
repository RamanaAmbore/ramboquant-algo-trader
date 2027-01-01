"""Conn-service latency instrumentation + bounded dedicated call executor.

`call_broker` (routes.py) used to run every dispatched broker method via
`asyncio.to_thread` on the loop's default executor (min(32, cpus+4) threads,
6 on the 2-core prod box). Kite's quote bucket (1 call/s, shared by every
Kite account) parks a thread in `time.sleep` per queued quote, so a handful of
quotes starved orders polling and positions fetches. This module:

  * runs dispatched calls on a dedicated pool (`RAMBOQ_CONN_CALL_WORKERS`,
    default 16) — ordering/semantics identical to `to_thread` (contextvars are
    copied, exceptions propagate unchanged);
  * splits each call into WAIT (submit -> thread start) and EXEC time and logs
    `CONN-PERF kind=SLOW-CALL ...` above `RAMBOQ_CONN_SLOW_CALL_MS` (1000);
  * logs `CONN-PERF kind=QUEUE-SATURATED` (at most once per 30 s) when every
    worker is busy and work is still queued;
  * logs `CONN-PERF kind=THROTTLE-WAIT` when a call sleeps >250 ms inside the
    Kite/Dhan token-bucket limiter (rate itself untouched);
  * runs order-priority calls (`priority.py`) on their own small pools, so a
    normal pool full of throttled screen quotes cannot hold them up: level 2 on
    `RAMBOQ_CONN_PRIORITY_WORKERS` (16), level 1 (cancel, chase) on
    `RAMBOQ_CONN_SAFETY_WORKERS` (16), so throttled level 2 quotes cannot hold
    up a cancel either;
  * counts every queue wait (pool and limiter) per priority level in
    `wait_stats` (#197);
  * serves a read-only `GET /internal/perf` snapshot (config, busy/queued, the
    waits and the last 200 events, accounts masked).

Logging goes through `get_logger("backend.brokers.service.perf")`: INFO, no
`alert_event` extra, so it never reaches the alert/event dispatch path.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Annotated, Any, Callable

from litestar import Controller, get
from litestar.params import Parameter

from backend.brokers.priority import (
    SAFETY, WIRE_HEADER, WIRE_LEVEL_HEADER, WIRE_VALUE, at_level, current_level,
    is_order_priority, level_from_wire,
)
from backend.shared.helpers import wait_stats
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account

logger = get_logger("backend.brokers.service.perf")

_DEFAULT_WORKERS = 16
_DEFAULT_PRIORITY_WORKERS = 16
_DEFAULT_SLOW_MS = 1000.0
_THROTTLE_WAIT_MS = 250.0
_SATURATED_WINDOW_S = 30.0
_EVENTS_MAX = 200

_lock = threading.Lock()
_executor: ThreadPoolExecutor | None = None
_priority_executor: ThreadPoolExecutor | None = None
_safety_executor: ThreadPoolExecutor | None = None
_workers = 0
_busy = 0
_queued = 0
_last_saturated_log = 0.0
_events: deque = deque(maxlen=_EVENTS_MAX)
# Account of the call running on this worker thread, for the limiter hook.
_tls = threading.local()


def _env_float(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, "") or default)
        return v if v > 0 else default
    except ValueError:
        return default


def slow_threshold_ms() -> float:
    return _env_float("RAMBOQ_CONN_SLOW_CALL_MS", _DEFAULT_SLOW_MS)


def get_executor() -> ThreadPoolExecutor:
    """Lazily build the dedicated call pool (size fixed at first use)."""
    global _executor, _workers
    with _lock:
        if _executor is None:
            _workers = max(1, int(_env_float("RAMBOQ_CONN_CALL_WORKERS", _DEFAULT_WORKERS)))
            _executor = ThreadPoolExecutor(max_workers=_workers, thread_name_prefix="conn-call")
        return _executor


def get_priority_executor() -> ThreadPoolExecutor:
    global _priority_executor
    with _lock:
        if _priority_executor is None:
            _priority_executor = ThreadPoolExecutor(
                max_workers=max(1, int(_env_float("RAMBOQ_CONN_PRIORITY_WORKERS",
                                                  _DEFAULT_PRIORITY_WORKERS))),
                thread_name_prefix="conn-prio")
        return _priority_executor


def get_safety_executor() -> ThreadPoolExecutor:
    global _safety_executor
    with _lock:
        if _safety_executor is None:
            _safety_executor = ThreadPoolExecutor(
                max_workers=max(1, int(_env_float("RAMBOQ_CONN_SAFETY_WORKERS",
                                                  _DEFAULT_PRIORITY_WORKERS))),
                thread_name_prefix="conn-safety")
        return _safety_executor


def _order_pool() -> ThreadPoolExecutor:
    return get_safety_executor() if current_level() == SAFETY else get_priority_executor()


# Optional request headers set by the book clients. An older API process sends
# only the first, with "order"; one that sends neither gets the default level.
PriorityHeader = Annotated[str | None, Parameter(header=WIRE_HEADER)]
LevelHeader = Annotated[str | None, Parameter(header=WIRE_LEVEL_HEADER)]


async def _as_requested(priority: str | None, level: str | int | None, coro_fn: Callable) -> Any:
    wanted = level_from_wire(priority, level)
    if wanted is None:
        return await coro_fn()
    with at_level(wanted):
        return await coro_fn()


async def offload_as(priority: str | None, fn: Callable, *args: Any,
                     wire_level: str | int | None = None, **kwargs: Any) -> Any:
    """`offload` at the level a request asked for on the wire."""
    return await _as_requested(priority, wire_level, lambda: offload(fn, *args, **kwargs))


async def run_call_as(priority: str | None, account: str, method: str, fn: Callable,
                      args: list, kwargs: dict, wire_level: str | int | None = None) -> Any:
    """`run_call` at the level a request asked for on the wire."""
    return await _as_requested(
        priority, wire_level, lambda: run_call(account, method, fn, args, kwargs))


async def offload(fn: Callable, *args: Any, **kwargs: Any) -> Any:
    """`asyncio.to_thread`, but order-priority work goes to its level's pool."""
    fn = wait_stats.timed("conn-book-pool", fn)
    if not is_order_priority():
        return await asyncio.to_thread(fn, *args, **kwargs)
    call = functools.partial(contextvars.copy_context().run, fn, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_order_pool(), call)


def _record(kind: str, level_msg: str, **fields: Any) -> None:
    ev = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
          "kind": kind, **fields}
    with _lock:
        _events.append(ev)
    logger.info("CONN-PERF kind=%s %s", kind, level_msg)


def _masked(account: str | None) -> str:
    return mask_account(account) if account else "-"


def _on_throttle_wait(group: str, waited_s: float) -> None:
    ms = waited_s * 1000.0
    if ms <= _THROTTLE_WAIT_MS:
        return
    acct = _masked(getattr(_tls, "account", None))
    lane = {"lane": WIRE_VALUE} if is_order_priority() else {}
    suffix = f" lane={WIRE_VALUE}" if lane else ""
    _record("THROTTLE-WAIT", f"group={group} account={acct} wait_ms={ms:.0f}{suffix}",
            group=group, account=acct, wait_ms=round(ms), **lane)


def _install_throttle_hook() -> None:
    from backend.brokers import rate_limiter
    rate_limiter.set_wait_observer(_on_throttle_wait)


def _maybe_log_saturated() -> None:
    global _last_saturated_log
    now = time.monotonic()
    with _lock:
        if not (_workers and _busy >= _workers and _queued > 0):
            return
        if now - _last_saturated_log < _SATURATED_WINDOW_S:
            return
        _last_saturated_log = now
        busy, queued, workers = _busy, _queued, _workers
    _record("QUEUE-SATURATED", f"executor_busy={busy} workers={workers} queued={queued}",
            executor_busy=busy, workers=workers, queued=queued)


async def run_call(account: str, method: str, fn: Callable, args: list, kwargs: dict) -> Any:
    """Drop-in for `asyncio.to_thread(fn, *args, **kwargs)` with timings."""
    global _busy, _queued
    high = is_order_priority()
    ex = _order_pool() if high else get_executor()
    # busy/queued describe the normal pool only.
    counted = 0 if high else 1
    submitted = time.monotonic()
    started: list[float] = []

    def _work():
        global _busy, _queued
        with _lock:
            _queued -= counted
            _busy += counted
        started.append(time.monotonic())
        wait_stats.record("conn-call-pool", started[0] - submitted)
        _tls.account = account
        try:
            return fn(*args, **kwargs)
        finally:
            _tls.account = None
            with _lock:
                _busy -= counted

    with _lock:
        _queued += counted
    _maybe_log_saturated()
    ctx = contextvars.copy_context()
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(ex, ctx.run, _work)
    finally:
        done = time.monotonic()
        t0 = started[0] if started else done
        wait_ms, exec_ms = (t0 - submitted) * 1000.0, (done - t0) * 1000.0
        if wait_ms + exec_ms > slow_threshold_ms():
            with _lock:
                busy, queued = _busy, _queued
            acct = _masked(account)
            _record("SLOW-CALL",
                    f"method={method} account={acct} wait_ms={wait_ms:.0f} "
                    f"exec_ms={exec_ms:.0f} executor_busy={busy} queued={queued}"
                    + (f" lane={WIRE_VALUE}" if high else ""),
                    method=method, account=acct, wait_ms=round(wait_ms),
                    exec_ms=round(exec_ms), executor_busy=busy, queued=queued)


def snapshot() -> dict[str, Any]:
    with _lock:
        return {
            "executor": {"workers": _workers or int(_env_float("RAMBOQ_CONN_CALL_WORKERS", _DEFAULT_WORKERS)),
                         "created": _executor is not None,
                         "busy": _busy, "queued": _queued},
            "slow_call_ms": slow_threshold_ms(),
            "events": list(_events),
            "waits": wait_stats.snapshot(),
        }


class PerfController(Controller):
    path = "/internal/perf"

    @get("/")
    async def perf(self) -> dict[str, Any]:
        """Read-only perf snapshot (accounts already masked)."""
        return snapshot()


_install_throttle_hook()
