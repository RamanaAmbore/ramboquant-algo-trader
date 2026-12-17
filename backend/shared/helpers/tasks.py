"""Fire-and-forget task helper.

The event loop keeps only a WEAK reference to a task created with
``asyncio.create_task``; an unreferenced task can be garbage-collected
mid-flight and silently vanish. ``spawn_retained`` holds a strong reference
in a module-level set until the task finishes.
"""
from __future__ import annotations

import asyncio
from typing import Any, Coroutine

_RETAINED: set[asyncio.Task] = set()


def spawn_retained(coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task:
    """Schedule ``coro`` and retain a strong reference until it completes."""
    task = asyncio.create_task(coro, name=name)
    _RETAINED.add(task)
    task.add_done_callback(_RETAINED.discard)
    return task
