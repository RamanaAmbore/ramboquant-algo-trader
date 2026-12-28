"""Guards that keep a late replay from rewriting a final EOD snapshot
(GAP-01 lifecycle replay, GAP-12 startup snapshot; #25 Sprint 1)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import case, func, select, text

from backend.api.database import async_session
from backend.shared.exchanges import DERIVATIVES_HOURS_EXCHANGES, is_commodity_exchange
from backend.shared.helpers import derivatives_hours as _dh
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE, close_time_for_exchange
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


async def fo_final_pending(session_date: date) -> bool:
    """True when *session_date* has F&O rows but none written as settled at or
    after the F&O close + settled offset (#140). The cash `close_settled` pass
    marks every row settled while F&O has only just closed, so the NON-MCX gate
    answer alone would skip the F&O final write on a restart."""
    from backend.api.algo.market_lifecycle import _settled_offset_minutes
    from backend.api.models import DailyBook
    hm = close_time_for_exchange("NFO", session_date)  # an early-close date row wins
    fo = time(*hm) if hm else _dh.close_time()
    if fo is None:
        return False
    final_at = (datetime.combine(session_date, fo, tzinfo=INDIAN_TIMEZONE)
                + timedelta(minutes=_settled_offset_minutes()))
    stmt = select(
        func.count(),
        func.max(case((DailyBook.payload_json.like('%"settled": true%'), DailyBook.captured_at))),
    ).where(DailyBook.date == session_date, DailyBook.kind.in_(("positions", "holdings")),
            DailyBook.exchange.in_(DERIVATIVES_HOURS_EXCHANGES))
    try:
        async with async_session() as s:
            count, last = (await s.execute(stmt)).one()
    except Exception as e:  # noqa: BLE001
        logger.warning("snapshot_replay_guard: F&O lookup failed: %s", e)
        return True
    if not count:
        return False
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return last is None or last < final_at


def gate_of_exchange(exchange: str) -> str:
    """Lifecycle exchange key ("nse"/"mcx"/"cds") -> snapshot gate."""
    return "MCX" if exchange.lower() == "mcx" else "NON-MCX"
