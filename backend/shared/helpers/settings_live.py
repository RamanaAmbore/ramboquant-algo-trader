"""Effect side of a settings change (#147): the service registry and its watcher.

`settings.py` calls `notify(keys)` when cached values really change: at once on a save in
this process, and from `reload_forever` (the watcher) for changes made elsewhere.

`settings_registry.PROCESSES` is the one table of who uses which key and what a change
asks of it. Restart tasks run again only from `idle()` (between passes, never mid-step);
`_supervised` does the rerun. Derived state registers with `subscribe(prefixes, fn)`.

This module has no import from `backend.api`; API-side subscribers register from
`backend.api.helpers.settings_effects`.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings_country import base_key
from backend.shared.helpers.settings_registry import PROCESSES, RESTART

logger = get_logger(__name__)

RELOAD_S = 30
# internal bookkeeping rows: writing them wakes nothing
IGNORED_PREFIXES = ("task_markers.", "news.", "fx_rates.")

# bumped when a key of a restart service changes; kept until the loop reaches `idle`
_VERSIONS: "dict[str, int]" = {}
_SUBSCRIBERS: "list[tuple[tuple[str, ...], Callable[[set], None]]]" = []
_WAITERS: "set[tuple[tuple[str, ...], asyncio.Event, asyncio.AbstractEventLoop]]" = set()


def subscribe(prefixes: "tuple[str, ...]", fn: "Callable[[set], None]") -> None:
    if all(f is not fn for _, f in _SUBSCRIBERS):
        _SUBSCRIBERS.append((prefixes, fn))


def _matching(keys: set, prefixes: "tuple[str, ...]") -> set:
    """Keys under `prefixes`; a country's row counts as the key it is a value of."""
    return {k for k in keys if (base_key(k) or k).startswith(prefixes)}


def notify(keys) -> None:
    changed = {k for k in keys if not k.startswith(IGNORED_PREFIXES)}
    if not changed:
        return
    for name, (mode, prefixes) in PROCESSES.items():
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


def alert_restart_failed(name: str) -> bool:
    """Raise the alert (unrouted-alert catch-all); False, so the caller clears its flag."""
    body = f"{name} failed after restarting with saved settings; it is retried. Check the value."
    logger.critical("[BG-SETTINGS] %s", body, extra={
        "tags": ["system", "alert"], "alert_event": "settings_restart_failed",
        "title": "Settings restart failed", "body": body,
        "source_type": "process", "source_name": name})
    return False


def keys_of(name: str) -> "tuple[str, ...]":
    return PROCESSES[name][1]


def started(name: str) -> int:
    """Call before reading the values the service binds; pass the result to `idle`."""
    return _VERSIONS.get(name, 0)


async def idle(name: str, seconds: float, since: int) -> None:
    """The service's safe point: sleep, or raise `ServiceRestart` once its keys differ
    from what it started with (also when they changed while it was working)."""
    if _VERSIONS.get(name, 0) == since:
        await wait_or_change(seconds, *keys_of(name))
    if _VERSIONS.get(name, 0) != since:
        logger.info("[BG-SETTINGS] %s restarting with the saved settings", name)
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
