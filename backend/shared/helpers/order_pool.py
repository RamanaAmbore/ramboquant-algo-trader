"""Threads reserved for order work (#197 stage 4).

The default pool is shared by all screen and background work, and a broker
call there can sleep in the rate limiter for seconds, so an order call could
wait for a thread. Order calls run here instead: level 2 on one pool, level 1
(cancel) on its own, so throttled level 2 calls cannot hold up a cancel.

Nothing running on these pools may submit to them and wait (deadlock).
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
from typing import Any, Callable

from backend.brokers.priority import (
    ORDER, SAFETY, current_level, order_priority, safety_priority,
)
from backend.shared.helpers.wait_stats import TimedExecutor

WORKERS = 16   # as the default pool and the conn service pools

POOLS = {
    SAFETY: TimedExecutor(max_workers=WORKERS, thread_name_prefix="ramboq-safety",
                          resource="safety-pool"),
    ORDER: TimedExecutor(max_workers=WORKERS, thread_name_prefix="ramboq-order",
                         resource="order-pool"),
}


async def run_order(fn: Callable, /, *args: Any, **kwargs: Any) -> Any:
    """`fn` on its level's reserved pool at order priority (level 2, or 1 when
    the caller is already there); context is copied, as `to_thread` does."""
    with order_priority():
        call = functools.partial(contextvars.copy_context().run, fn, *args, **kwargs)
        return await asyncio.get_running_loop().run_in_executor(
            POOLS[current_level()], call)


async def run_safety(fn: Callable, /, *args: Any, **kwargs: Any) -> Any:
    """`run_order` at level 1 (cancel)."""
    with safety_priority():
        return await run_order(fn, *args, **kwargs)
