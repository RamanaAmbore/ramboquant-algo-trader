"""_common: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from backend.shared.helpers.ramboq_logger import get_logger


# Fixed logger name: the alert pipeline keys off "backend.api.background", so every
# split-out module shares this one logger rather than a per-module __name__ one.
logger = get_logger("backend.api.background")


# Thread pool for blocking broker calls (keeps async loop responsive)
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ramboq-bg")


# ---------------------------------------------------------------------------
# Async wrappers — run blocking calls in thread pool
# ---------------------------------------------------------------------------

async def _run(fn, *args):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, fn, *args)
