"""How alert sends reach their channel (#197 stage 4): on threads of their own,
so a push never waits behind the default pool, and urgent records first."""
from __future__ import annotations

import asyncio
import contextvars
import functools
from typing import Any, Callable

from backend.shared.helpers.wait_stats import TimedExecutor

POOL = TimedExecutor(max_workers=4, thread_name_prefix="ramboq-alert",
                     resource="alert-pool")


async def send_off_loop(send: Callable, /, *args: Any, **kwargs: Any) -> Any:
    """`asyncio.to_thread` on the alert pool."""
    call = functools.partial(contextvars.copy_context().run, send, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(POOL, call)


def _urgent(row: dict, priority_of: Callable | None) -> bool:
    return (str(row.get("level") or "").upper() in ("ERROR", "CRITICAL")
            or bool((row.get("extra") or {}).get("action_required"))
            # loss and breach records are INFO: their agent's tier says it
            or (priority_of is not None and priority_of(row) in ("urgent", "high")))


def urgent_first(rows: list[dict], priority_of: Callable | None = None) -> list[list[dict]]:
    """The batch as (urgent, rest), empty parts left out, order kept in each."""
    flags = [_urgent(r, priority_of) for r in rows]
    parts = [[r for r, u in zip(rows, flags) if u], [r for r, u in zip(rows, flags) if not u]]
    return [p for p in parts if p]


async def dispatch_urgent_first(dispatch: Callable, rows: list[dict], agents: list,
                                priority_of: Callable | None = None) -> None:
    """`dispatch` the urgent records of a batch before the rest."""
    for batch in urgent_first(rows, priority_of):
        await dispatch(batch, agents)
