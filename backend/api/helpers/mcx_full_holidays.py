"""MCX full-day holidays from the NSE holiday-master ``COM`` segment (GAP-14, #25).

A COM entry with ``morning_session == "Closed"`` AND ``evening_session ==
"Closed"`` means MCX has no session at all that date. Those dates are stored in
``market_holidays`` under their own key (``MCX_FULL``) so the plain ``MCX`` key
(every COM-listed date, used by the legacy holiday readers) is unchanged, and
``exchange_clock_holidays`` closes the MCX gate on them. A date whose evening
session is Open, or whose morning session is Open, is never in this set.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

FULL_DAY_KEY = "MCX_FULL"


def _closed(v) -> bool:
    return str(v or "").strip().lower() == "closed"


def parse_full_day_closed(data) -> "set | None":
    """Dates MCX is closed morning and evening, or ``None`` when the feed
    did not give usable COM data (never an empty set for a malformed reply)."""
    try:
        com = data.get("COM") if data else None
    except AttributeError:
        return None
    if not isinstance(com, list) or not com:
        return None
    out: set = set()
    for h in com:
        if not (_closed(h.get("morning_session")) and _closed(h.get("evening_session"))):
            continue
        try:
            out.add(datetime.strptime(h.get("tradingDate", ""), "%d-%b-%Y").date())
        except ValueError:
            pass
    return out


async def refresh() -> int:
    """Fetch the feed and upsert the full-day dates; 0 (and no write) on any failure."""
    try:
        from backend.brokers import broker_calendar as bc
        data = await asyncio.get_running_loop().run_in_executor(None, bc._fetch_nse_holiday_master_json)
        dates = parse_full_day_closed(data)
        if not dates:
            return 0
        return await bc._upsert_market_holidays_coro(FULL_DAY_KEY, dates, "nse_auto")
    except Exception as e:
        logger.warning("[MCX-FULL-HOLIDAY] refresh failed (non-fatal): %s", e)
        return 0
