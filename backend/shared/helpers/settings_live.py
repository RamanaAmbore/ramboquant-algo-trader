"""Effect side of a settings change (#147): the service registry and its watcher.

`settings.py` calls `notify(keys)` when cached values really change: at once on a save in
this process, and from `reload_forever` (the watcher) for changes made elsewhere.

`SERVICES` lists every long-running service that depends on settings it does not read at
use time, and how it takes a new value:

- restart: stateless loop with values bound at start. `_supervised` runs it again, only
  from `idle()` (between passes, never mid-step).
- retime: the loop keeps its in-memory state and recomputes its current wait
  (`sleep_interval` / `wait_or_change`). A restart would repeat alerts or sends.
- derived state (log levels, bellwethers, caches, pages): `subscribe(prefixes, fn)`.

This module has no import from `backend.api`; API-side subscribers register from
`backend.api.helpers.settings_effects`.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

RELOAD_S = 30
# internal bookkeeping rows: writing them wakes nothing
IGNORED_PREFIXES = ("task_markers.", "news.", "fx_rates.")

RESTART, RETIME = "restart", "retime"
SERVICES: "dict[str, tuple[str, tuple[str, ...]]]" = {
    "open-order-watchdog": (RESTART, ("orders.open_order_watchdog_seconds", "polling.slow_ms")),
    "order-poll": (RESTART, ("orders.order_poll_seconds", "performance.refresh_interval")),
    "trade-fill-poll": (RESTART, ("polling.trade_fill_poll_seconds",)),
    "agent-close-auto-release": (RESTART, ("hold.agent_close_auto_release_poll_seconds",)),
    "performance-refresh": (RETIME, ("performance.refresh_interval",)),
    "expiry-check": (RETIME, ("algo.expiry_check_time",)),
    "visitor-report": (RETIME, ("visitors.report_time_ist",)),
    # the engine never restarts (that would cancel running tasks and sends)
    "market-cycle": (RETIME, ("market.", "genai.", "notifications.", "execution.dev_active")),
}
# bumped when a key of a restart service changes; kept until the loop reaches `idle`
_VERSIONS: "dict[str, int]" = {}
_SUBSCRIBERS: "list[tuple[tuple[str, ...], Callable[[set], None]]]" = []
_WAITERS: "set[tuple[tuple[str, ...], asyncio.Event, asyncio.AbstractEventLoop]]" = set()


def subscribe(prefixes: "tuple[str, ...]", fn: "Callable[[set], None]") -> None:
    if all(f is not fn for _, f in _SUBSCRIBERS):
        _SUBSCRIBERS.append((prefixes, fn))


def _matching(keys: set, prefixes: "tuple[str, ...]") -> set:
    return {k for k in keys if k.startswith(prefixes)}


def notify(keys) -> None:
    changed = {k for k in keys if not k.startswith(IGNORED_PREFIXES)}
    if not changed:
        return
    for name, (mode, prefixes) in SERVICES.items():
        if mode == RESTART and _matching(changed, prefixes):
            _VERSIONS[name] = _VERSIONS.get(name, 0) + 1
    for prefixes, fn in list(_SUBSCRIBERS):
        hit = _matching(changed, prefixes)
        if not hit:
            continue
        try:
            fn(hit)
        except Exception as e:  # noqa: BLE001 - one effect never blocks the others
            logger.warning("Settings: effect %s failed for %s: %s",
                           getattr(fn, "__name__", fn), sorted(hit), e)
    for prefixes, event, loop in list(_WAITERS):
        if _matching(changed, prefixes) and not loop.is_closed():
            loop.call_soon_threadsafe(event.set)


class ServiceRestart(Exception):
    """Raised by `idle` so the supervisor runs the service again with the new values."""


def keys_of(name: str) -> "tuple[str, ...]":
    return SERVICES[name][1]


def started(name: str) -> int:
    """Call before reading the values the service binds; pass the result to `idle`."""
    return _VERSIONS.get(name, 0)


async def idle(name: str, seconds: float, since: int) -> None:
    """The service's safe point: sleep, or raise `ServiceRestart` once its keys differ
    from what it started with (also when they changed while it was working)."""
    if _VERSIONS.get(name, 0) == since:
        await wait_or_change(seconds, *keys_of(name))
    if _VERSIONS.get(name, 0) != since:
        raise ServiceRestart(name)


async def wait_or_change(seconds: float, *prefixes: str,
                         kick: "asyncio.Event | None" = None) -> bool:
    """Sleep `seconds`; True when a key under `prefixes` changed first.
    False on timeout, or when the caller's own `kick` event ended the wait."""
    event = asyncio.Event()
    token = (prefixes, event, asyncio.get_running_loop())
    _WAITERS.add(token)
    timer = asyncio.ensure_future(asyncio.sleep(seconds))
    changed = asyncio.ensure_future(event.wait())
    others = {asyncio.ensure_future(kick.wait())} if kick is not None else set()
    try:
        await asyncio.wait({timer, changed, *others}, return_when=asyncio.FIRST_COMPLETED)
        if timer.done():
            timer.result()
            return False
        return changed.done() and not any(t.done() for t in others)
    finally:
        _WAITERS.discard(token)
        for task in (timer, changed, *others):
            task.cancel()


async def sleep_interval(seconds_fn: "Callable[[], float]", *prefixes: str,
                         kick: "asyncio.Event | None" = None) -> None:
    """Interval sleep measured from now; a change re-reads the interval and keeps
    the time already waited."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    remaining = seconds_fn()
    while await wait_or_change(max(0.0, remaining), *prefixes, kick=kick):
        remaining = seconds_fn() - (loop.time() - started)
        if remaining <= 0:
            return


async def reload_forever(every: float = RELOAD_S) -> None:
    """Pick up values written outside this process (another process, a script, psql)."""
    from backend.shared.helpers import settings
    while True:
        await asyncio.sleep(every)
        try:
            await settings.reload_cache()
        except Exception as e:  # noqa: BLE001
            logger.warning("Settings: periodic reload failed: %s", e)


# -- effects every process needs (API and broker connection service) -------------
def _apply_log_levels(keys: set) -> None:
    from backend.shared.helpers import ramboq_logger as rl
    from backend.shared.helpers.settings import get_string
    handlers = {"logging.file_log_level": rl.log_file_handler,
                "logging.console_log_level": rl.console_handler,
                "logging.error_log_level": rl.error_file_handler}
    for key in keys & set(handlers):
        raw = get_string(key, "").strip().upper()
        level = getattr(logging, raw, None)
        if level is None and raw.isdigit():
            level = int(raw)
        if level is not None and handlers[key] is not None:
            handlers[key].setLevel(level)
            logger.info("Settings: log handler for %s now %r", key, raw)


def _apply_db_log_level(keys: set) -> None:
    from backend.shared.helpers import log_store
    log_store.HANDLER.setLevel(log_store._min_level())


def _apply_bellwethers(keys: set) -> None:
    from backend.shared.helpers import market_probe
    market_probe._OVERRIDES_CACHE = None
    market_probe.invalidate_cache()


subscribe(("logging.",), _apply_log_levels)
subscribe(("log.db_min_level",), _apply_db_log_level)
subscribe(("market.bellwether_symbols",), _apply_bellwethers)
