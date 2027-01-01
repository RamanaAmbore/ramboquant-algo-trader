"""Background settling of CANCEL_FAILED live rows (#224).

The position check reads the database only, so a CANCEL_FAILED row holds its
contract until this confirms at the broker that the order ended. One order-book
read per pass, none when there is no such row, a capped number of rows, and a
growing wait for an account whose orders cannot be read.
"""
import asyncio
import time
from datetime import datetime, timezone

from backend.api.algo import order_inflight
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

INTERVAL_S, MAX_WAIT_S, _LIMIT = 15, 600, 50
_BACKOFF: "dict[str, tuple[float, float]]" = {}   # account -> (wait, not before)
_CHECKED: "dict[int, float]" = {}                 # row id -> last looked at


async def _due_rows() -> list:
    """This session's CANCEL_FAILED rows that may be looked at now, least
    recently checked first. A row a chase is working is the chase's."""
    from sqlalchemy import select
    from backend.api.algo.chase import is_chase_active
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        rows = (await s.execute(select(AlgoOrder).where(
            AlgoOrder.mode == "live", AlgoOrder.status == "CANCEL_FAILED",
        ).order_by(AlgoOrder.id.desc()).limit(500))).scalars().all()
    now, today = time.monotonic(), session_date_of(datetime.now(timezone.utc))
    due = [r for r in rows
           if session_date_of(r.created_at) == today and not is_chase_active(r.id)
           and now >= _BACKOFF.get(r.account, (0, 0))[1]]
    return sorted(due, key=lambda r: _CHECKED.get(r.id, 0))[:_LIMIT]


async def _settle_without_id(row) -> None:
    """No saved id: the tag guard adopts the order, or rejects a row the book
    proves was never placed. Otherwise the row holds, with one alert."""
    from backend.api.algo.order_stop import fetch_row
    from backend.api.routes.orders import _rco_reconcile_no_id_row
    from backend.api.routes.orders_no_id_guard import no_id_row_must_wait
    if no_id_row_must_wait(row) or await _rco_reconcile_no_id_row(row):
        return
    if not (await fetch_row(row.id)).broker_order_id:
        order_inflight._exp_alert_cancel_failed_stale(row, "it has no broker order id")


def _note_backoff(answers: "dict[str, bool]") -> None:
    for account, readable in answers.items():
        if readable:
            _BACKOFF.pop(account, None)
            continue
        wait = min(MAX_WAIT_S, _BACKOFF.get(account, (INTERVAL_S / 2, 0))[0] * 2)
        _BACKOFF[account] = (wait, time.monotonic() + wait)


async def reconcile_once() -> None:
    from backend.api.routes.orders_helpers import _broker_order_snapshot
    rows = await _due_rows()
    if not rows:
        return
    snapshot = (await _broker_order_snapshot()
                if any(r.broker_order_id for r in rows) else {})
    answers: "dict[str, bool]" = {}
    for row in rows:
        _CHECKED[row.id] = time.monotonic()
        readable = str(row.broker_order_id or "") in snapshot
        answers[row.account] = answers.get(row.account, False) or readable
        try:
            if row.broker_order_id:
                await order_inflight._exp_verify_cancel_failed_leg(row, snapshot)
            else:
                await _settle_without_id(row)
        except Exception as e:
            logger.error(f"CANCEL_FAILED order {row.id} not reconciled: {e}")
    _note_backoff(answers)


async def task_cancel_failed_reconciler() -> None:
    from backend.shared.helpers.utils import is_engine_idle
    while True:
        await asyncio.sleep(INTERVAL_S)
        try:
            if not is_engine_idle():
                await reconcile_once()
        except Exception as e:
            logger.warning(f"CANCEL_FAILED reconcile pass failed: {e}")
