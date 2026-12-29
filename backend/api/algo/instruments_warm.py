"""#122 (G12): warm the instruments cache before an expiry gate reads it.

The expiry gates (`grammar._real_expiry_date_for_symbol`) are synchronous and
never fetch: on a cold cache, right after a restart, they fall back to the
tradingsymbol parser's guess of the expiry date and can read false on the real
expiry day. The async callers warm the cache here first. The parser fallback
stays for a failed or slow download, never "not expiring".
"""

from __future__ import annotations

import asyncio

from backend.shared.exchanges import FO_EXCHANGES
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.tasks import spawn_retained

logger = get_logger(__name__)

# Bound on how long a caller (the live agent cycle, with its loss guards) waits.
# The download itself carries on and serves the next cycle.
WARM_WAIT_SECONDS = 20.0

_task: "asyncio.Task | None" = None


def _is_warm() -> bool:
    from backend.api import cache as _cache
    cached = _cache.peek_stale("instruments")
    return bool(cached is not None and cached.items)


async def warm_instruments_on_miss(position_rows: "list | None",
                                   wait_seconds: float = WARM_WAIT_SECONDS) -> None:
    """Load instruments when the cache is cold and F&O positions are held.
    Never raises."""
    global _task
    try:
        if _is_warm() or not any(
                str(r.get("exchange") or "").upper() in FO_EXCHANGES
                for r in position_rows or []):
            return
        if _task is None or _task.done() or _task.get_loop() is not asyncio.get_running_loop():
            from backend.api.algo.derivatives import _load_instruments_items
            _task = spawn_retained(_load_instruments_items())
        # asyncio.wait never cancels the task on timeout.
        await asyncio.wait({_task}, timeout=wait_seconds)
        if not _is_warm():
            logger.warning("instruments cache still cold: expiry gates use the "
                           "expiry date parsed from the symbol for this cycle")
    except Exception as e:
        logger.warning(f"instruments warm failed: {e}")


async def opt_expiry_possible(symbol: str, exchange: "str | None", today) -> bool:
    """For an option the cache does not know (#173): True when it may still be
    live, i.e. there is no contract list to ask (never hide a row on a guessed
    date) or the loaded list gives an expiry from today on."""
    from backend.api.algo.grammar import _real_expiry_date_for_symbol
    await warm_instruments_on_miss([{"exchange": exchange or "MCX"}])
    if not _is_warm():
        return True
    real = _real_expiry_date_for_symbol(symbol)
    return real is not None and real >= today
