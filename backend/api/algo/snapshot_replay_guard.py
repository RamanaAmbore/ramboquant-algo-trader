"""Guards that keep a late replay from rewriting a final EOD snapshot
(GAP-01 lifecycle replay, GAP-12 startup snapshot; #25 Sprint 1)."""
from __future__ import annotations

from datetime import date

from sqlalchemy import text

from backend.api.database import async_session
from backend.shared.exchanges import is_commodity_exchange
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_SQL = text(
    "SELECT DISTINCT exchange FROM daily_book "
    "WHERE date = :d AND kind IN ('positions', 'holdings') "
    "AND payload_json LIKE '%\"settled\": true%'"
)


async def settled_gates(session_date: date) -> set[str]:
    """Gates ("NON-MCX" / "MCX") that already hold a settled (final) daily_book
    row for *session_date*. Fails open (empty set) on a DB error so a guard
    problem can never suppress a needed snapshot."""
    try:
        async with async_session() as s:
            exchanges = [r[0] for r in (await s.execute(_SQL, {"d": session_date})).all()]
    except Exception as e:  # noqa: BLE001
        logger.warning("snapshot_replay_guard: settled lookup failed: %s", e)
        return set()
    return {"MCX" if is_commodity_exchange(x) else "NON-MCX" for x in exchanges if x}


def gate_of_exchange(exchange: str) -> str:
    """Lifecycle exchange key ("nse"/"mcx"/"cds") -> snapshot gate."""
    return "MCX" if exchange.lower() == "mcx" else "NON-MCX"
