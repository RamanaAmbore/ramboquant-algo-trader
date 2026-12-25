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
