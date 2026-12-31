"""#122 (G12): warm the instruments cache before an expiry gate reads it.

The expiry gates (`grammar._real_expiry_date_for_symbol`) are synchronous and
never fetch: on a cold cache, right after a restart, they fall back to the
tradingsymbol parser's guess of the expiry date and can read false on the real
expiry day. The async callers warm the cache here first. The parser fallback
stays for a failed or slow download, never "not expiring".
"""

from __future__ import annotations

import asyncio
import time

from backend.shared.exchanges import FO_EXCHANGES
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.tasks import spawn_retained

logger = get_logger(__name__)

# Bound on how long a caller (the live agent cycle, with its loss guards) waits.
# The download itself carries on and serves the next cycle.
WARM_WAIT_SECONDS = 20.0

_task: "asyncio.Task | None" = None

# #173: expiry gates on the positions views ask once per row; after a failed or
# hung load they stop asking for this long.
_RETRY_SECONDS = 60.0
_failed: "tuple[asyncio.AbstractEventLoop, float] | None" = None
_listed: "tuple[list, frozenset] | None" = None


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


async def warm_for_expiry_gate(exchange: "str | None") -> None:
    """`warm_instruments_on_miss` for one F&O row, without a retry per row."""
    global _failed
    exch = (exchange or "MCX").upper()
    loop = asyncio.get_running_loop()
    if exch not in FO_EXCHANGES or _is_warm():
        return
    if _failed and _failed[0] is loop and time.monotonic() - _failed[1] < _RETRY_SECONDS:
        return
    await warm_instruments_on_miss([{"exchange": exch}])
    _failed = None if _is_warm() else (loop, time.monotonic())


def _exchanges(items: list) -> frozenset:
    """Exchanges present in the loaded list, scanned once per list."""
    global _listed
    if _listed is None or _listed[0] is not items:
        _listed = (items, frozenset(i.e for i in items))
    return _listed[1]


async def listed_expiry(symbol: str, exchange: "str | None"):
    """`(known, expiry)` for a contract, loading a cold list first (#173).

    `known` False: there is no contract list for this exchange (cold, or its
    download failed while others loaded), so the expiry is unknown and no row
    may be hidden on the date parsed from the symbol. `(True, None)`: the
    exchange is listed and the symbol is not in it."""
    from backend.api import cache as _cache
    from backend.api.algo.grammar import _real_expiry_date_for_symbol
    exch = (exchange or "MCX").upper()
    await warm_for_expiry_gate(exch)
    real = _real_expiry_date_for_symbol(symbol)
    if real is not None:
        return True, real
    cached = _cache.peek_stale("instruments")
    return cached is not None and exch in _exchanges(cached.items), None
