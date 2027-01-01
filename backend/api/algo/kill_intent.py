"""Persisted kill intent (#56 G4).

A kill answered "pending" (the chase was mid cancel-and-replace) is otherwise
held only in process memory; an API restart then resumed the killed chase. The
marker in the row's `detail` survives the restart so recovery skips the row and
the order sweep settles it from broker truth.
"""
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.kill_intent")

KILL_INTENT_MARKER = "[KILL-INTENT]"


def has_kill_intent(row) -> bool:
    return KILL_INTENT_MARKER in (getattr(row, "detail", None) or "")


def operator_stopped(row) -> bool:
    """A kill mark or persisted kill intent is on this row or its order."""
    from backend.api.algo.chase import is_killed, is_order_killed
    return is_order_killed(row.id) or is_killed(row.broker_order_id) or has_kill_intent(row)


def must_not_resume(row) -> bool:
    """Nothing may resume this row: already being chased, or cancelled."""
    from backend.api.algo.chase import is_chase_active
    return is_chase_active(row.id) or operator_stopped(row)


async def persist_kill_intent(row_id: int) -> bool:
    """Idempotent, best-effort; True once the marker is on the row."""
    try:
        from sqlalchemy import select
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        async with async_session() as s:
            row = (await s.execute(
                select(AlgoOrder).where(AlgoOrder.id == int(row_id)).with_for_update()
            )).scalar_one_or_none()
            if row is None:
                return False
            if not has_kill_intent(row):
                row.detail = ((row.detail or "")[:200] + f" · {KILL_INTENT_MARKER}")
                await s.commit()
            return True
    except Exception as e:
        logger.warning(f"persist kill intent failed for #{row_id}: {e}")
        return False
