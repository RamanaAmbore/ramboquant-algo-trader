"""Yearly Muhurat reminder (GAP-86, #25).

The exchange circular is not fetched. Rather than guess a date, this warns once a
day (daily 05:30 refresh) from REMIND_FROM_MONTH through December when the
stock-market gate has no operator-added open date row in the current year, so the
operator adds the row from the circular on /admin/settings.
"""
from __future__ import annotations

from datetime import date

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

REMIND_FROM_MONTH = 9   # Muhurat falls in Oct/Nov; start nagging in September


def reminder_needed(today: date, special_dates: "list[date]") -> bool:
    if today.month < REMIND_FROM_MONTH:
        return False
    return not any(d.year == today.year for d in special_dates)


async def check_special_session_coverage(today: "date | None" = None) -> bool:
    """True when a reminder was logged. Never raises."""
    try:
        from sqlalchemy import select
        from backend.api.database import async_session
        from backend.api.models import ExchangeSchedule
        from backend.shared.helpers.date_time_utils import timestamp_indian
        today = today or timestamp_indian().date()
        if today.month < REMIND_FROM_MONTH:
            return False
        async with async_session() as s:
            rows = (await s.execute(select(ExchangeSchedule.date).where(
                ExchangeSchedule.gate == "NON-MCX", ExchangeSchedule.date.is_not(None),
                ExchangeSchedule.is_open.is_(True),
                ExchangeSchedule.source == "operator"))).scalars().all()
        if reminder_needed(today, list(rows)):
            from backend.api.helpers.calendar_alert import emit_calendar_alert
            emit_calendar_alert(
                "special_session_missing", "Muhurat session not recorded",
                f"no stock-market special session (Diwali Muhurat) is recorded for {today.year}; add "
                "the date row from the exchange circular on the Exchange Schedule page",
                "Special sessions")
            return True
    except Exception as e:
        logger.debug("special-session coverage check skipped: %s", e)
    return False
