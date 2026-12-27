"""Claude-primary gating for the daily Market summary.

When `market.claude_primary_enabled` is on, the scheduled Claude agent publishes
the report (POST /api/admin/market/publish). The Gemini chain is only HELD BACK
until `market.claude_wait_until_ist` (default 06:45, clamped before the 08:00 IST
session reset); it then runs unchanged as the backup. Nothing here calls a broker or
Gemini: `claude_gate_active()` is the gate of the market cycle's `content_market`
activity, re-checked on every 30 s pass.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.settings import get_bool, get_string

logger = get_logger(__name__)

_HARD_STOP_MINUTES = 8 * 60          # the 08:00 IST give-up
_DEFAULT_DEADLINE = (_mt.CLAUDE_WAIT_DEFAULT.hour, _mt.CLAUDE_WAIT_DEFAULT.minute)


def claude_primary_enabled() -> bool:
    return get_bool("market.claude_primary_enabled", False)


def deadline_hm() -> "tuple[int, int]":
    """(hour, minute) of the wait deadline; malformed -> 06:45; clamped to 07:59."""
    raw = (get_string("market.claude_wait_until_ist", _mt.CLAUDE_WAIT_DEFAULT_STR) or "").strip()
    try:
        h, m = raw.split(":")
        hm = (int(h), int(m))
        if not (0 <= hm[0] < 24 and 0 <= hm[1] < 60):
            raise ValueError(raw)
    except (ValueError, TypeError):
        hm = _DEFAULT_DEADLINE
    if hm[0] * 60 + hm[1] >= _HARD_STOP_MINUTES:
        hm = (7, 59)
    return hm


def before_deadline(now: "Optional[datetime]" = None) -> bool:
    now = now or timestamp_indian()
    return (now.hour, now.minute) < deadline_hm()


async def _claude_row_today() -> bool:
    from backend.api.background_tasks.market_content import _market_row_today_info
    today, by = await _market_row_today_info()
    return bool(today and by == "claude")


async def claude_gate_active(quota_blocked: bool = False,
                             now: "Optional[datetime]" = None) -> bool:
    """True while the Gemini market attempt must be skipped: feature enabled,
    before the deadline, no 'claude' row yet today. A quota-blocked Gemini day
    never defers (nothing left to wait for on that side)."""
    if quota_blocked or not claude_primary_enabled() or not before_deadline(now):
        return False
    return not await _claude_row_today()

