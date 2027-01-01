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


def _urgent(row: dict) -> bool:
    return (str(row.get("level") or "").upper() in ("ERROR", "CRITICAL")
            or bool((row.get("extra") or {}).get("action_required")))


def urgent_first(rows: list[dict]) -> list[list[dict]]:
    """The batch as (urgent, rest), empty parts left out, order kept in each."""
    parts = [[r for r in rows if _urgent(r)], [r for r in rows if not _urgent(r)]]
    return [p for p in parts if p]


async def dispatch_urgent_first(dispatch: Callable, rows: list[dict], agents: list) -> None:
    """`dispatch` the urgent records of a batch before the rest."""
    for batch in urgent_first(rows):
        await dispatch(batch, agents)
