"""Priority levels for all work that shares a limited resource (#197).

| level | name | examples |
|---|---|---|
| 1 | trading safety | chase, cancel/kill, halt, agent order actions, expiry close |
| 2 | order decision | chain, depth, spread, margin, submit, held release |
| 3 | screens | positions, holdings, analytics (also: nothing declared) |
| 4 | background | history, backfills, news, retention |

A level is declared at the entry point (route, task, activity: see
`backend/api/priority_levels.py`) and inherited by everything it calls. Inside,
`order_priority()` / `safety_priority()` only ever raise it, never lower it.

"Order priority" means level 1 or 2.

How the level travels:
  * same thread, `asyncio.to_thread`, `asyncio.create_task`: copied automatically
    (a task keeps the level it was created at for its whole life);
  * `loop.run_in_executor` / `executor.submit`: NOT copied, wrap the callable
    with `bind_priority(fn)` (`wait_stats.TimedExecutor` does it itself);
  * main API -> conn service: `RemoteBroker` (request body) and the
    positions/holdings/margins clients (headers) send it.

Wire: levels 1-2 send the old `priority`/`X-Ramboq-Priority` value "order" as
well as the level, because an older conn service only knows that value (dev
shares prod's conn service, so the two versions differ between deploys).

Stdlib only: imported by both the API and the conn-service process.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
from typing import Any, Callable, Iterator

SAFETY, ORDER, SCREEN, BACKGROUND = 1, 2, 3, 4
LEVELS = (SAFETY, ORDER, SCREEN, BACKGROUND)

# Values carried on the conn-service wire.
WIRE_VALUE = "order"
WIRE_HEADER = "X-Ramboq-Priority"
WIRE_LEVEL_FIELD = "level"
WIRE_LEVEL_HEADER = "X-Ramboq-Level"

_LEVEL: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "_LEVEL", default=None
)


def declared_level() -> int | None:
    return _LEVEL.get()


def current_level() -> int:
    """The declared level, or 3 (screens) when nothing is declared."""
    return _LEVEL.get() or SCREEN


def is_order_priority() -> bool:
    return current_level() <= ORDER


def set_level(level: int) -> None:
    """Declare the level of the current task (entry points only; no reset)."""
    _LEVEL.set(level)


@contextlib.contextmanager
def at_level(level: int) -> Iterator[None]:
    """Run the block at exactly `level`."""
    token = _LEVEL.set(level)
    try:
        yield
    finally:
        _LEVEL.reset(token)


@contextlib.contextmanager
def raise_level(level: int) -> Iterator[None]:
    """Run the block at `level` or the higher priority already declared."""
    declared = _LEVEL.get()
    with at_level(level if declared is None else min(declared, level)):
        yield


@contextlib.contextmanager
def order_priority(enabled: bool = True) -> Iterator[None]:
    """Mark broker calls in this block as order-related (level 2, or 1 if
    already there). `enabled=False` is a no-op."""
    if not enabled:
        yield
        return
    with raise_level(ORDER):
        yield


def safety_priority() -> contextlib.AbstractContextManager[None]:
    """Level 1: chase, cancel, kill, agent order actions."""
    return raise_level(SAFETY)


def level_from_wire(priority: Any, level: Any) -> int | None:
    """Level a request asked for: the level field when valid, else the old
    "order" value (level 2), else nothing declared. Never raises."""
    text = str(level)
    if text in ("1", "2", "3", "4"):
        return int(text)
    return ORDER if priority == WIRE_VALUE else None


def priority_headers() -> dict[str, Any]:
    """Extra httpx request kwargs for the conn-service GET routes."""
    level = declared_level()
    if level is None:
        return {}
    headers = {WIRE_LEVEL_HEADER: str(level)}
    if level <= ORDER:
        headers[WIRE_HEADER] = WIRE_VALUE
    return {"headers": headers}


def priority_body() -> dict[str, Any]:
    """Extra conn-service RPC body fields. Top level, never inside kwargs: an
    older conn service ignores what it does not know."""
    level = declared_level()
    if level is None:
        return {}
    body: dict[str, Any] = {WIRE_LEVEL_FIELD: level}
    if level <= ORDER:
        body["priority"] = WIRE_VALUE
    return body


def _at(fn: Callable, level: int, ctx: Callable) -> Callable:
    @functools.wraps(fn)
    def _bound(*args: Any, **kwargs: Any) -> Any:
        with ctx(level):
            return fn(*args, **kwargs)

    return _bound


def bind_priority(fn: Callable, floor: int | None = None) -> Callable:
    """Return `fn` carrying the caller's level into another thread, never a
    lower priority than `floor` (book reads: one fetch serves screens and order
    checks through the raw cache).

    The level is read now, at wrap time. With nothing declared `fn` is
    returned unchanged."""
    level = declared_level()
    if level is None:
        return fn
    return _at(fn, level if floor is None else min(level, floor), at_level)


def as_order(fn: Callable) -> Callable:
    """`fn` run at order priority in whatever thread calls it, at level 1 when
    the code wrapping it is. For a broker call that is order work by nature,
    e.g. handed to `run_in_executor`."""
    return _at(fn, min(declared_level() or ORDER, ORDER), raise_level)


def as_safety(fn: Callable) -> Callable:
    """`fn` run at level 1 in whatever thread calls it (chase, cancel)."""
    return _at(fn, SAFETY, raise_level)


async def order_to_thread(fn: Callable, /, *args: Any, **kwargs: Any) -> Any:
    """`fn` off the loop at order priority, on the reserved order pools."""
    from backend.shared.helpers.order_pool import run_order  # lazy: it imports this module
    return await run_order(fn, *args, **kwargs)
