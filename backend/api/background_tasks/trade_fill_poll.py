"""trade_fill_poll: the live writer of `trade_fills` (see algo/trade_fills.py; the Console
reconcile and the Groww derived path are the other two, both started from here).

Polls each Kite/Dhan account's `broker.trades()` and records every new fill with
origin attribution. Groww accounts have no trade book: their fills are DERIVED from the
cached order book (`algo/trade_fill_derived.py`, no broker call). Gates (copied from `order_poll._task_order_poll`):
  - PROD ONLY (`is_prod_branch()`): dev shares the prod broker connection, so a
    dev writer would double-read the live book; sim/paper/replay never write.
  - `is_engine_idle()`, and the closed-hours skip via `is_any_segment_open_cached()`.
    One extra sweep runs on the open->closed transition so a fill in the last
    cadence window before the final close is not lost (`trades()` is today-only).
Cadence: `polling.trade_fill_poll_seconds` (default 20, floor 10).
Failure isolation: one account's failure is logged (masked, WARNING) and skipped.
"""
from __future__ import annotations

import asyncio
import time

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings import get_int
from backend.shared.helpers import settings_live
from backend.shared.helpers.utils import mask_account

logger = get_logger(__name__)

_TRADES_TIMEOUT_S = 20.0
_TAIL_SWEEPS = 7            # post-close sweeps (~2.5 min at 20 s) so grace-held / deferred fills still land
_POLL_STATE: dict = {"tail": 0, "warmed": False}
_FAIL_WARNED: dict[str, float] = {}   # masked account -> last warn (monotonic)


def _interval_seconds() -> int:
    return max(10, get_int("polling.trade_fill_poll_seconds", 20))


async def _fetch_account_trades(account: str) -> tuple[str, list[dict]]:
    """(broker short id, raw trade rows); ('', []) for a broker with no trade book (Groww,
    which is derived from the cached order book instead, see algo/trade_fill_derived.py)."""
    from backend.api.algo.trade_fills import broker_short
    from backend.brokers.registry import _broker_id_for, get_broker
    short = broker_short(_broker_id_for(account))
    if not short:
        return "", []
    broker = get_broker(account)
    rows = await asyncio.wait_for(asyncio.to_thread(broker.trades), timeout=_TRADES_TIMEOUT_S)
    return short, list(rows or [])


def _orders_snapshot() -> tuple[list, "float | None"]:
    from backend.api.algo.trade_fill_derived import cached_orders
    return cached_orders()


async def _record_groww(account: str, orders: tuple[list, "float | None"]) -> "dict | None":
    """Groww has no trade book: derive fills from the CACHED order book (no broker call).
    None for a non-Groww account."""
    from backend.api.algo.trade_fill_derived import is_groww, record_derived_fills
    from backend.api.database import async_session
    from backend.brokers.registry import _broker_id_for
    if not is_groww(_broker_id_for(account)):
        return None
    async with async_session() as s:
        return await record_derived_fills(s, account, orders[0], orders[1])


def _warn_account_failure(account: str, exc: Exception) -> None:
    """Masked, exception-type-only WARNING, at most once per 10 min per account."""
    m = mask_account(account)
    if time.monotonic() - _FAIL_WARNED.get(m, -1e9) > 600:
        _FAIL_WARNED[m] = time.monotonic()
        logger.warning("[TRADE-FILLS] %s poll failed (%s)", m, type(exc).__name__)


async def poll_once() -> dict:
    """One sweep over all accounts. Never raises. Returns aggregate counters."""
    total = {"accounts": 0, "inserted": 0, "held": 0, "failed": 0, "skipped": False}
    from backend.shared.helpers.utils import is_engine_idle, is_prod_branch
    if not is_prod_branch() or is_engine_idle():
        total["skipped"] = True
        return total
    from backend.api.background import _resolve_market_status_today, is_any_segment_open_cached
    await _resolve_market_status_today()
    is_open = is_any_segment_open_cached()
    if is_open:
        _POLL_STATE["tail"] = _TAIL_SWEEPS
    elif _POLL_STATE["tail"] > 0:
        _POLL_STATE["tail"] -= 1     # post-close sweeps; stop early once nothing is held
    else:
        total["skipped"] = True
        return total
    try:
        from backend.brokers.registry import _loaded_accounts
        accounts = await asyncio.to_thread(_loaded_accounts)
        if not _POLL_STATE["warmed"]:
            from backend.shared.helpers.alert_utils import warm_manual_agent_id_cache
            await warm_manual_agent_id_cache()
            _POLL_STATE["warmed"] = True
    except Exception as e:
        logger.warning("[TRADE-FILLS] account list unavailable: %s", e)
        return total
    from backend.api.algo.trade_fills import record_account_fills
    from backend.api.database import async_session
    orders = None            # (rows, cache age) read lazily, once per sweep, cache-only
    for account in accounts:
        try:
            short, rows = await _fetch_account_trades(account)
            if not short:
                orders = orders or _orders_snapshot()
                st = await _record_groww(account, orders)
                if st is None:
                    continue
            else:
                async with async_session() as s:
                    st = await record_account_fills(s, short, account, rows)
            total["accounts"] += 1
            total["inserted"] += st["inserted"]
            total["held"] += st["held"]
        except Exception as e:
            total["failed"] += 1
            _warn_account_failure(account, e)
    if not total["held"] and not total["failed"] and not is_open:
        _POLL_STATE["tail"] = 0
    if total["inserted"]:
        logger.info("[TRADE-FILLS] recorded %s new fill(s) across %s account(s)", total["inserted"], total["accounts"])
    return total


async def _task_trade_fill_poll() -> None:
    """Supervised infinite loop (registered via `start_tasks`)."""
    seen = settings_live.started("bg-trade-fill-poll")
    interval = _interval_seconds()
    while True:
        await settings_live.idle("bg-trade-fill-poll", interval, seen)
        try:
            await poll_once()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("[TRADE-FILLS] sweep failed (%s)", type(e).__name__)


def start_tasks(supervised) -> list:
    """Spawn the poll task (retained). `supervised` is background.py's `_supervised`."""
    from backend.api.algo.trade_fill_reconcile import start_tasks as start_reconcile
    from backend.shared.helpers.tasks import spawn_retained
    return [spawn_retained(supervised(_task_trade_fill_poll, name="bg-trade-fill-poll"), name="bg-trade-fill-poll"),
            *start_reconcile(supervised)]
