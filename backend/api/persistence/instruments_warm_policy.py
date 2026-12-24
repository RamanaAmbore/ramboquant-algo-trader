"""Skip a redundant instruments warm (GAP-53, #25).

The startup warm re-downloads every exchange's instrument dump 120 s after each
API restart even when the in-process cache already holds today's dump. A warm is
skipped only when the cached entry is unexpired, non-empty and carries today's
IST cycle date; the 08:00 daily refresh always warms.

Not covered (open question in the audit): the dump is process memory only, so a
fresh process still downloads once; skipping that needs a persisted copy of the
dump (a new table or file), which is a schema decision.
"""
from __future__ import annotations

import time as _time
from typing import Optional


def warm_fresh(entry: Optional[tuple], today_iso: Optional[str] = None) -> bool:
    """True when `entry` (`_store['instruments']` = (expiry_monotonic, result)) is
    still valid, non-empty and from today."""
    if not entry:
        return False
    expires_at, result = entry
    if expires_at <= _time.monotonic():
        return False
    if today_iso is None:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        today_iso = timestamp_indian().date().isoformat()
    return bool(getattr(result, "count", 0)) and getattr(result, "cycle_date", "") == today_iso
