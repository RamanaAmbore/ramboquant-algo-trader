"""Order priority for broker calls.

`with order_priority():` marks every broker call made inside the block as
needed to decide on or place an order (chain quotes, ticket depth, spread
check, preflight, positions/funds, chase, placement). The broker throttles
serve those ahead of queued screen polling, and the conn service runs them on
a separate worker pool.

How the mark travels:
  * same thread and `asyncio.to_thread`: copied automatically;
  * `loop.run_in_executor` / `executor.submit`: NOT copied, wrap the callable
    with `bind_priority(fn)`;
  * main API -> conn service: `RemoteBroker` (request body) and the
    positions/holdings/margins clients (header) send it.

Wrap only the broker await. A task created inside the block
(`asyncio.create_task`) copies the context and stays high for its whole life.

Stdlib only: imported by both the API and the conn-service process.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
from typing import Any, Callable, Iterator

# Values carried on the conn-service wire for a high-priority call.
WIRE_VALUE = "order"
WIRE_HEADER = "X-Ramboq-Priority"

_ORDER_PRIORITY: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_ORDER_PRIORITY", default=False
)


def is_order_priority() -> bool:
    return _ORDER_PRIORITY.get()


@contextlib.contextmanager
def order_priority(enabled: bool = True) -> Iterator[None]:
    """Mark broker calls in this block as order-related. `enabled=False` is a
    no-op, so a receiver can pass the wire check straight in."""
    if not enabled:
        yield
        return
    token = _ORDER_PRIORITY.set(True)
    try:
        yield
    finally:
        _ORDER_PRIORITY.reset(token)


def priority_headers() -> dict[str, Any]:
    """Extra httpx request kwargs for the conn-service GET routes."""
    return {"headers": {WIRE_HEADER: WIRE_VALUE}} if is_order_priority() else {}


def priority_body() -> dict[str, str]:
    """Extra conn-service RPC body field. Top level, never inside kwargs: an
    older conn service ignores it."""
    return {"priority": WIRE_VALUE} if is_order_priority() else {}


def bind_priority(fn: Callable) -> Callable:
    """Return `fn` carrying the caller's priority into another thread.

    The priority is read now, at wrap time. Without priority `fn` is returned
    unchanged."""
    if not is_order_priority():
        return fn

    @functools.wraps(fn)
    def _bound(*args: Any, **kwargs: Any) -> Any:
        with order_priority():
            return fn(*args, **kwargs)

    return _bound


def as_order(fn: Callable) -> Callable:
    """`fn` run at order priority in whatever thread calls it. For a broker
    call that is order work by nature, e.g. handed to `run_in_executor`."""

    @functools.wraps(fn)
    def _as_order(*args: Any, **kwargs: Any) -> Any:
        with order_priority():
            return fn(*args, **kwargs)

    return _as_order


async def order_to_thread(fn: Callable, /, *args: Any, **kwargs: Any) -> Any:
    """`asyncio.to_thread` at order priority (the thread copies the mark)."""
    with order_priority():
        return await asyncio.to_thread(fn, *args, **kwargs)
