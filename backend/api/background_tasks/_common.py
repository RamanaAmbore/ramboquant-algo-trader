"""_common: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.wait_stats import TimedExecutor


# Fixed logger name: the alert pipeline keys off "backend.api.background", so every
# split-out module shares this one logger rather than a per-module __name__ one.
logger = get_logger("backend.api.background")


# Thread pool for blocking broker calls (keeps async loop responsive)
_executor = TimedExecutor(max_workers=4, thread_name_prefix="ramboq-bg", resource="bg-pool")


# ---------------------------------------------------------------------------
# Async wrappers — run blocking calls in thread pool
# ---------------------------------------------------------------------------

async def _run(fn, *args):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, fn, *args)


async def _run_content(fn, *args):
    """Calls a time limit may cut (AI, price quotes, broker logins): one throwaway thread per call. A cut (timed-out) call
    leaves its thread running; in a shared pool repeated hangs would use up every worker,
    the broker pool's above or a later attempt's (#143)."""
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ramboq-content")
    try:
        # context copied, as `asyncio.to_thread` does
        run = contextvars.copy_context().run
        return await asyncio.get_running_loop().run_in_executor(pool, run, fn, *args)
    finally:
        pool.shutdown(wait=False)


async def _cancel_and_wait(tasks: "list[asyncio.Task]", timeout: float) -> "list[asyncio.Task]":
    """Cancel every unfinished task at once and wait up to ``timeout``
    seconds in total (not per task). Returns the tasks that were still
    running afterwards; never raises."""
    pending = [t for t in tasks if t is not None and not t.done()]
    for t in pending:
        t.cancel()
    if not pending:
        return []
    _done, still = await asyncio.wait(pending, timeout=timeout)
    return list(still)
