"""Quote gateway: coalesced, cached-first, bounded broker quote calls (2026-12-21).

Why: Kite's quote REST is ~1 req/s per account.  Concurrent options/strategy
pollers each issued their own ``asyncio.wait_for(asyncio.to_thread(quote))``;
a timeout does NOT cancel the thread or the queued conn-service call, so a
backlog built and every later call timed out, starving the default executor.

Guarantees (all SSOT for the options spot / strategy / chain / batch paths):
  1. In-flight coalescing - one broker call per sorted key set; later callers
     join it (the timeout abandons the WAIT, never the shared call).
  2. Cached-first - a good response younger than ``quote.cached_first_s``
     is returned immediately; once older than ``_REFRESH_AFTER_S`` a background
     refresh is started.  Empty/failed reads are never stored as good.
  3. Bounded dedicated executor (``QUOTE_EXECUTOR``) - cannot starve the
     default pool.
  4. At most one in-flight call per key set (the join above).
On timeout/failure a good response younger than ``quote.stale_max_s`` is
served and logged as PERF STALE-SERVED; otherwise {} (lenient) or the error
propagates (strict) - a failed read is never presented as data.
"""
from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from backend.api.helpers import latency_log
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings import get_float

logger = get_logger(__name__)

QUOTE_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ramboq-quote")

DEFAULT_CACHED_FIRST_S: float = 3.0   # setting quote.cached_first_s
DEFAULT_STALE_MAX_S: float = 30.0     # setting quote.stale_max_s
_REFRESH_AFTER_S: float = 1.0         # Kite ~1 req/s: do not refresh younger data
_LAST_GOOD_MAX = 512

# sig -> (loop, task, waiters)
_inflight: dict[str, tuple[asyncio.AbstractEventLoop, "asyncio.Task[Any]", list[int]]] = {}
# sig -> (monotonic ts, response)
_last_good: dict[str, tuple[float, dict]] = {}


def _sig(keys: list[str]) -> str:
    return ",".join(sorted(set(keys)))


def _short(sig: str) -> str:
    return sig if len(sig) <= 80 else sig[:77] + "..."


def _remember(sig: str, resp: Any) -> None:
    if isinstance(resp, dict) and resp:
        if len(_last_good) >= _LAST_GOOD_MAX:
            for k in sorted(_last_good, key=lambda k: _last_good[k][0])[: _LAST_GOOD_MAX // 4]:
                _last_good.pop(k, None)
        _last_good[sig] = (time.monotonic(), resp)


def _start(broker: Any, keys: list[str], sig: str, what: str):
    loop = asyncio.get_running_loop()
    waiters = [1]

    async def _run() -> dict:
        t0 = time.perf_counter()
        depth, _busy = latency_log.pool_stats(QUOTE_EXECUTOR)
        latency_log.note_executor(QUOTE_EXECUTOR, "quote-executor")
        try:
            resp = await loop.run_in_executor(QUOTE_EXECUTOR, broker.quote, list(keys))
        finally:
            latency_log.note_call(what, _short(sig), (time.perf_counter() - t0) * 1000.0,
                                  queue_depth=depth, coalesced=waiters[0])
        _remember(sig, resp)
        return resp or {}

    task = loop.create_task(_run())

    def _done(t: "asyncio.Task[Any]") -> None:
        cur = _inflight.get(sig)
        if cur is not None and cur[1] is t:
            _inflight.pop(sig, None)
        if not t.cancelled():
            t.exception()  # mark retrieved: abandoned waiters must not warn

    task.add_done_callback(_done)
    _inflight[sig] = (loop, task, waiters)
    return task, waiters


def _join_or_start(broker: Any, keys: list[str], sig: str, what: str):
    cur = _inflight.get(sig)
    if cur is not None and cur[0] is asyncio.get_running_loop() and not cur[1].done():
        cur[2][0] += 1
        return cur[1]
    return _start(broker, keys, sig, what)[0]


def _good(sig: str, max_age_s: float) -> Optional[tuple[float, dict]]:
    e = _last_good.get(sig)
    if e is None:
        return None
    age = time.monotonic() - e[0]
    return (age, e[1]) if age <= max_age_s else None


def _refresh_in_background(broker: Any, keys: list[str], sig: str, what: str) -> None:
    cur = _inflight.get(sig)
    if cur is not None and not cur[1].done():
        return  # cap: one in-flight call per key set
    _start(broker, keys, sig, what)


async def gateway_quote(broker: Any, keys: list[str], timeout: Optional[float],
                        what: str = "quote", strict: bool = False,
                        raise_on_fail: bool = False) -> dict:
    """Quote ``keys`` through the gateway.

    lenient (default): returns {} on timeout/error when no good cached value
    exists.  ``raise_on_fail=True``: same, but raises (TimeoutError / broker
    error) when no good cached value can be served, so a caller's own
    ``except`` + warning + fallback keeps working.  strict: re-raises
    asyncio.TimeoutError / the broker error instead (for get_or_fetch callers
    that must not cache a failure).
    """
    if not keys:
        return {}
    sig = _sig(keys)
    cached_first = get_float("quote.cached_first_s", DEFAULT_CACHED_FIRST_S)
    fresh = _good(sig, cached_first)
    if fresh is not None and not strict:
        age, resp = fresh
        if age >= _REFRESH_AFTER_S:
            _refresh_in_background(broker, keys, sig, what)
        return resp

    task = _join_or_start(broker, keys, sig, what)
    try:
        if timeout is None:
            return await asyncio.shield(task) or {}
        return await asyncio.wait_for(asyncio.shield(task), timeout=timeout) or {}
    except asyncio.TimeoutError:
        depth, _ = latency_log.pool_stats(QUOTE_EXECUTOR)
        latency_log.note_timeout(what, _short(sig), float(timeout or 0), depth)
        stale = None if strict else _good(sig, get_float("quote.stale_max_s", DEFAULT_STALE_MAX_S))
        if stale is not None:
            latency_log.note_stale_served(what, _short(sig), stale[0], "cached")
            return stale[1]
        if strict or raise_on_fail:
            raise
        return {}
    except Exception as exc:  # noqa: BLE001
        stale = None if strict else _good(sig, get_float("quote.stale_max_s", DEFAULT_STALE_MAX_S))
        if stale is not None:
            latency_log.note_stale_served(what, _short(sig), stale[0], "cached-on-error")
            return stale[1]
        if strict or raise_on_fail:
            raise
        logger.warning("%s quote failed: %s", what, exc)
        return {}


def reset_for_tests() -> None:
    _inflight.clear()
    _last_good.clear()


def configure_default_executor(max_workers: int = 16) -> None:
    """Enlarge the running loop's default executor (default: min(32, cpus+4)
    = 6 threads on the 2-core prod box).  Call once from the startup hook."""
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="ramboq-default")
    )
