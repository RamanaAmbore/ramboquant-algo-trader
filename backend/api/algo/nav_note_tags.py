"""Carry-forward tag for ``nav_daily`` rows written on a non-trading day (GAP-32, #25).

Weekend/holiday NAV rows are kept (the 2026-12-21 carry-forward policy relies on
them) but must never read as a real close. The understated path already writes
a ``carry-forward of <date> NAV ...`` note; this tags the CLEAN compute path the
same way, in the existing ``note`` column (no schema change). The marker never
contains the word the carry-forward source filter excludes on (``UNDERSTATED``).
"""
from __future__ import annotations

from datetime import date
from typing import Optional

NON_TRADING_TAG = "[non-trading day: carry-forward of the last session, not a real close]"
CARRY_MARK = "carry-forward"


def tag_non_trading_note(target: date, note: Optional[str]) -> Optional[str]:
    """Prefix *note* with the carry-forward tag when *target* is not a trading
    day; unchanged on a trading day or when already tagged. Fails open (no tag)
    on an empty schedule cache, like ``_nav_target_is_trading_day``."""
    if note and CARRY_MARK in note:
        return note
    from backend.api.algo.nav_phases import _nav_target_is_trading_day
    if _nav_target_is_trading_day(target):
        return note
    return f"{NON_TRADING_TAG} {note}" if note else NON_TRADING_TAG
