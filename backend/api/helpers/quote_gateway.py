"""Quote gateway: coalesced, cached-first, bounded broker quote calls (2026-12-21).

Why: Kite's quote REST is ~1 req/s per account.  Concurrent options/strategy
pollers each issued their own ``asyncio.wait_for(asyncio.to_thread(quote))``;
a timeout does NOT cancel the thread or the queued conn-service call, so a
backlog built and every later call timed out, starving the default executor.

This is the one store of broker quotes/depth for the API routes that read
through it (chain quotes, ticket depth, spread check, spread gate, options
spot / strategy, quote batch, watchlist).

Order data (``order=True`` / ``order_quote``) - anything needed to decide or
place an order - runs on its own executor through ``order_read`` (wrap it in
a broker priority context) and never joins a screen call.

Guarantees:
  1. In-flight coalescing - one broker call per sorted key set; later callers
     join it (the timeout abandons the WAIT, never the shared call).
  2. Cached-first, per key - when every requested key was read within
     ``quote.cached_first_s`` (by any key set) no broker call is made; once
     older than ``_REFRESH_AFTER_S`` a background refresh is started.  A
     request that a running call already covers joins it.  Empty/failed reads
     are never stored.  A partly cached set is fetched whole (one call either
     way, and the broker fallback sees the same request).
  3. Bounded dedicated executor (``QUOTE_EXECUTOR``) - cannot starve the
     default pool.
  4. At most one in-flight call per key set and lane (screen / order).
On timeout/failure a good response younger than ``quote.stale_max_s`` is
served and logged as PERF STALE-SERVED; otherwise {} (lenient) or the error
propagates (strict) - a failed read is never presented as data.
"""
from __future__ import annotations

import asyncio
import contextvars
import time
from typing import Any, Optional

from backend.api.algo.spread_check import _top_of_book
from backend.api.helpers import latency_log
from backend.brokers.priority import SCREEN, at_level, current_level, order_priority
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings import get_float
from backend.shared.helpers.wait_stats import TimedExecutor

logger = get_logger(__name__)

QUOTE_EXECUTOR = TimedExecutor(max_workers=8, thread_name_prefix="ramboq-quote",
                               resource="quote-pool")
ORDER_EXECUTOR = TimedExecutor(max_workers=8, thread_name_prefix="ramboq-order-quote",
                               resource="order-quote-pool", level="L2")

DEFAULT_CACHED_FIRST_S: float = 3.0   # setting quote.cached_first_s
DEFAULT_STALE_MAX_S: float = 10.0     # setting quote.stale_max_s
_REFRESH_AFTER_S: float = 1.0         # Kite ~1 req/s: do not refresh younger data
_LAST_GOOD_MAX = 4096   # keys; one option chain is up to ~450

# (order data?, sig) -> (loop, task, waiters, key set)
_inflight: dict[tuple[bool, str], tuple[asyncio.AbstractEventLoop, "asyncio.Task[Any]", list[int], frozenset]] = {}
# key -> (monotonic ts, {key: quote}, wall-clock capture epoch); {} = the
# broker answered other keys but had no row for this one.
_last_good: dict[str, tuple[float, dict, float]] = {}


class StaleQuote(dict):
    """One per-key quote dict that was served from the last good read after a
    live call timed out/failed.  ``as_of`` is the REAL capture epoch (never the
    serve time).  ``_ltp_from_quote`` reports such a price as source 'cached'."""
    stale = True
    as_of: float = 0.0
    age_s: float = 0.0


class StaleResponse(dict):
    """A whole stale-served quote response; values are StaleQuote."""
    stale = True
    as_of: float = 0.0
    age_s: float = 0.0


def is_stale(obj: Any) -> bool:
    return bool(getattr(obj, "stale", False))


def stale_as_of(resp: Any) -> Optional[float]:
    """Oldest real capture epoch among stale entries of ``resp`` (None if fresh)."""
    if not isinstance(resp, dict):
        return None
    stamps = [v.as_of for v in resp.values() if isinstance(v, StaleQuote)]
    if not stamps and isinstance(resp, StaleResponse):
        stamps = [resp.as_of]
    return min(stamps) if stamps else None


def _mark_stale(resp: dict, age_s: float, as_of: float) -> StaleResponse:
    out = StaleResponse()
    for k, v in resp.items():
        if isinstance(v, dict):
            q = StaleQuote(v)
            q.as_of, q.age_s = as_of, age_s
            out[k] = q
        else:
            out[k] = v
    out.as_of, out.age_s = as_of, age_s
    return out


def _sig(keys: list[str]) -> str:
    return ",".join(sorted(set(keys)))


def _short(sig: str) -> str:
    return sig if len(sig) <= 80 else sig[:77] + "..."


def _remember(keys: list[str], resp: Any) -> None:
    if not isinstance(resp, dict) or not resp:
        return
    if len(_last_good) >= _LAST_GOOD_MAX:
        for k in sorted(_last_good, key=lambda k: _last_good[k][0])[: _LAST_GOOD_MAX // 4]:
            _last_good.pop(k, None)
    mono, wall = time.monotonic(), time.time()
    for k in set(keys):
        row = resp.get(k)
        row = dict(row) if isinstance(row, dict) else row
        _last_good[k] = (mono, {k: row} if k in resp else {}, wall)


def order_read(broker: Any, keys: list[str]) -> dict:
    """The live ``quote()`` read for order data, from the order lane and from
    chase pricing (in a worker thread), at order priority in the broker
    throttles. Order-path ``ltp()`` calls do not come through here."""
    with order_priority():
        return broker.quote(keys)


def _start(broker: Any, keys: list[str], sig: str, what: str, order: bool = False):
    loop = asyncio.get_running_loop()
    waiters = [1]

    async def _run() -> dict:
        t0 = time.perf_counter()
        pool = ORDER_EXECUTOR if order else QUOTE_EXECUTOR
        depth, _busy = latency_log.pool_stats(pool)
        latency_log.note_executor(pool, "order-quote-executor" if order else "quote-executor")
        try:
            if order:
                ctx = contextvars.copy_context()
                resp = await loop.run_in_executor(pool, ctx.run, order_read, broker, list(keys))
            else:
                # a screen read never carries the caller's order mark over
                with at_level(max(current_level(), SCREEN)):
                    resp = await loop.run_in_executor(pool, broker.quote, list(keys))
        finally:
            latency_log.note_call(what, _short(sig), (time.perf_counter() - t0) * 1000.0,
                                  queue_depth=depth, coalesced=waiters[0])
        _remember(keys, resp)
        return resp or {}

    task = loop.create_task(_run())

    def _done(t: "asyncio.Task[Any]") -> None:
        cur = _inflight.get((order, sig))
        if cur is not None and cur[1] is t:
            _inflight.pop((order, sig), None)
        if not t.cancelled():
            t.exception()  # mark retrieved: abandoned waiters must not warn

    task.add_done_callback(_done)
    _inflight[(order, sig)] = (loop, task, waiters, frozenset(keys))
    return task, waiters


def _covering(keys: list[str], order: bool = False):
    """A running call (this loop) whose key set contains ``keys``. An order
    read only joins another order read: a screen call may still be queued."""
    loop, want = asyncio.get_running_loop(), set(keys)
    for (is_order, _sig_), cur in _inflight.items():
        if order and not is_order:
            continue
        if cur[0] is loop and not cur[1].done() and want <= cur[3]:
            return cur
    return None


def _join_or_start(broker: Any, keys: list[str], sig: str, what: str, order: bool):
    """(task, keys the joined call asked for that this caller did not)."""
    cur = _covering(keys, order)
    if cur is not None:
        cur[2][0] += 1
        return cur[1], cur[3] - set(keys)
    return _start(broker, keys, sig, what, order)[0], frozenset()


def _without(resp: dict, extra: frozenset) -> dict:
    return {k: v for k, v in resp.items() if k not in extra} if extra else resp


def _good(keys: list[str], max_age_s: float) -> Optional[tuple[float, dict, float]]:
    """(age, response, capture epoch) when EVERY key was read within
    ``max_age_s``; age and epoch are those of the oldest key."""
    entries = [_last_good.get(k) for k in set(keys)]
    if not entries or any(e is None for e in entries):
        return None
    oldest = min(entries, key=lambda e: e[0])
    age = time.monotonic() - oldest[0]
    if age > max_age_s:
        return None
    resp = {k: dict(v) if isinstance(v, dict) else v for e in entries for k, v in e[1].items()}
    return (age, resp, min(e[2] for e in entries)) if resp else None


def _refresh_in_background(broker: Any, keys: list[str], sig: str, what: str, order: bool) -> None:
    if _covering(keys, order) is None:  # cap: one in-flight call per key
        _start(broker, keys, sig, what, order)


def _stale_candidate(keys: list[str], strict: bool, allow_stale: bool):
    if strict or not allow_stale:
        return None
    return _good(keys, get_float("quote.stale_max_s", DEFAULT_STALE_MAX_S))


def _two_sided(quote: Optional[dict]) -> bool:
    bid, ask = _top_of_book(quote)
    return bid > 0 and ask > 0


def _priced(quote: Optional[dict]) -> bool:
    return float((quote or {}).get("last_price") or 0) > 0


def _serve_stale(keys: list[str], what: str, sig: str, strict: bool,
                 allow_stale: bool, source: str) -> Optional[StaleResponse]:
    """The last good read for a failed call, marked stale; None if not allowed."""
    stale = _stale_candidate(keys, strict, allow_stale)
    if stale is None:
        return None
    latency_log.note_stale_served(what, _short(sig), stale[0], source)
    return _mark_stale(stale[1], stale[0], stale[2])


async def order_quote(broker: Any, keys: list[str], max_age_s: float,
                      what: str = "order", two_sided: bool = False) -> dict:
    """Order data with a hard age limit (spread gate, spread check, ticket
    depth). Reuses stored quotes only when every key was read within
    ``max_age_s`` and has a last price (``two_sided``: has both a bid and an
    ask, which the spread gate requires); otherwise a live order read.
    Raises on failure; never serves a stale quote."""
    hit = _good(keys, max_age_s)
    usable = _two_sided if two_sided else _priced
    if hit is not None and all(usable(hit[1].get(k)) for k in keys):
        return hit[1]
    return await gateway_quote(broker, keys, None, what, strict=True, order=True)


def _cached_first(broker: Any, keys: list[str], sig: str, what: str, strict: bool,
                  max_age_s: Optional[float], order: bool) -> Optional[dict]:
    """The stored response when young enough for this caller, else None."""
    if max_age_s is None:
        max_age_s = 0.0 if strict else get_float("quote.cached_first_s", DEFAULT_CACHED_FIRST_S)
    fresh = _good(keys, max_age_s) if max_age_s > 0 else None
    if fresh is None:
        return None
    age, resp, _wall = fresh
    if not strict and age >= _REFRESH_AFTER_S:
        _refresh_in_background(broker, keys, sig, what, order)
    return resp


async def gateway_quote(broker: Any, keys: list[str], timeout: Optional[float],
                        what: str = "quote", strict: bool = False,
                        raise_on_fail: bool = False, allow_stale: bool = True,
                        max_age_s: Optional[float] = None, order: bool = False) -> dict:
    """Quote ``keys`` through the gateway.

    lenient (default): returns {} on timeout/error when no good cached value
    exists.  ``raise_on_fail=True``: same, but raises (TimeoutError / broker
    error) when no good cached value can be served, so a caller's own
    ``except`` + warning + fallback keeps working.  A stale-served response is
    a ``StaleResponse`` whose per-key dicts are ``StaleQuote`` (real ``as_of``);
    ``allow_stale=False`` never serves one (use where the caller has no field
    to carry the flag).  strict: re-raises
    asyncio.TimeoutError / the broker error instead (for get_or_fetch callers
    that must not cache a failure).

    ``max_age_s``: oldest successful read that may be reused. Default:
    ``quote.cached_first_s`` (lenient), 0 i.e. always read (strict).
    """
    if not keys:
        return {}
    sig = _sig(keys)
    hit = _cached_first(broker, keys, sig, what, strict, max_age_s, order)
    if hit is not None:
        return hit

    task, extra = _join_or_start(broker, keys, sig, what, order)
    try:
        shared = asyncio.shield(task)
        resp = await (shared if timeout is None else asyncio.wait_for(shared, timeout=timeout))
        return _without(resp or {}, extra)
    except asyncio.TimeoutError:
        depth, _ = latency_log.pool_stats(ORDER_EXECUTOR if order else QUOTE_EXECUTOR)
        latency_log.note_timeout(what, _short(sig), float(timeout or 0), depth)
        stale = _serve_stale(keys, what, sig, strict, allow_stale, "cached")
        if stale is None and (strict or raise_on_fail):
            raise
        return stale or {}
    except Exception as exc:  # noqa: BLE001
        stale = _serve_stale(keys, what, sig, strict, allow_stale, "cached-on-error")
        if stale is None:
            if strict or raise_on_fail:
                raise
            logger.warning("%s quote failed: %s", what, exc)
        return stale or {}


def reset_for_tests() -> None:
    _inflight.clear()
    _last_good.clear()


def configure_default_executor(max_workers: int = 16) -> None:
    """Enlarge the running loop's default executor (default: min(32, cpus+4)
    = 6 threads on the 2-core prod box).  Call once from the startup hook."""
    asyncio.get_running_loop().set_default_executor(
        TimedExecutor(max_workers=max_workers, thread_name_prefix="ramboq-default",
                      resource="default-pool")
    )
