"""nav_daily write policy (GAP-61, GAP-62, GAP-06; Sprint 4 of #25).

Three kinds of writer hit `nav_daily` for one session date:

* ``final``   - the scheduled EOD run (`_run_nav_compute_once`), the only
                writer that sets the `NAV_KEY` done-marker.
* ``interim`` - everything else (the `nse:close` lifecycle hook, the admin
                `POST /api/nav/compute`, the retired 16:00 task).

Rules (no migration: the tag channel is the existing `nav_daily.note`):

* an interim write never overwrites a CLEAN final row (GAP-61);
* a row tagged interim / estimated / understated / carry-forward never
  counts as final, so a later final or forced write replaces it (GAP-62);
* a row built on a stale holdings/positions batch is written with an
  ``ESTIMATED:`` note (never refused, never blank) so the UI shows a "*"
  (`price_estimated`, see `helpers/price_estimate.py`) (GAP-06).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

INTERIM_TAG = "[INTERIM]"
ESTIMATED_TAG = "ESTIMATED:"
_REPLACEABLE_MARKERS = (INTERIM_TAG, ESTIMATED_TAG, "UNDERSTATED", "carry-forward")


def tag_note(note: Optional[str], kind: str) -> Optional[str]:
    """Interim writers stamp their row so it never counts as the final NAV."""
    if kind == "final":
        return note
    return f"{note or ''} {INTERIM_TAG}".strip()


def is_replaceable(note: object) -> bool:
    """True when an existing row is interim / estimated / understated / carried."""
    return isinstance(note, str) and any(m in note for m in _REPLACEABLE_MARKERS)


def is_interim(note: object) -> bool:
    return isinstance(note, str) and INTERIM_TAG in note


def is_estimated(note: object) -> bool:
    """Row-level `price_estimated` flag derived from the stored note."""
    return isinstance(note, str) and ESTIMATED_TAG in note


def protected_final(marker_set: bool, existing_note: object, row_exists: bool) -> bool:
    """An interim write is refused only for a clean final row of its date."""
    return bool(marker_set and row_exists and not is_replaceable(existing_note))


async def gate_write(target: date, kind: str) -> Optional[dict]:
    """Skip-overlay for an interim write onto a protected final row, else None.

    The DB is read only when the scheduled run already marked the date done,
    so the common path costs one settings read.
    """
    if kind == "final":
        return None
    from backend.api.helpers.post_market_markers import NAV_KEY, marker_is
    if not marker_is(NAV_KEY, target):
        return None
    from sqlalchemy import func, select
    from backend.api.database import async_session
    from backend.api.models import NavDaily
    async with async_session() as s:
        note = await s.scalar(
            select(func.coalesce(NavDaily.note, "")).where(NavDaily.as_of_date == target)
        )
    if not protected_final(True, note, note is not None):
        return None
    logger.warning(
        f"nav_daily: {kind} write for {target.isoformat()} REFUSED - the "
        f"scheduled final row is already in place and clean"
    )
    return {"skipped_write": True, "protected_final": True}


def baseline_staleness(
    as_of_iso: str, now: datetime, is_trading_day=None,
) -> Optional[date]:
    """Session date of a closed-hours holdings/positions batch when it is OLDER
    than the last trading session at `now` (else None).

    The last NSE-or-any-segment trading session is walked back from the
    current session date, so a holiday never flags a correct batch. A blank
    or unparseable `as_of` means "unknown" and is not flagged (fail open).
    """
    from datetime import timedelta
    from backend.api.algo.expiry_freeze import session_date_of
    if not isinstance(as_of_iso, str) or not as_of_iso:
        return None
    try:
        batch = session_date_of(datetime.fromisoformat(as_of_iso))
    except ValueError:
        return None
    if is_trading_day is None:
        from backend.api.helpers.exchange_clock import is_trading_day_today as is_trading_day
    expected = session_date_of(now)
    for _ in range(10):
        if is_trading_day(expected):
            break
        expected -= timedelta(days=1)
    return batch if batch < expected else None


def stale_baseline_error(
    label: str, as_of_iso: str, now: Optional[datetime] = None,
) -> Optional[str]:
    """`errors` entry for a stale batch (not UNDERSTATED-tagged, so the row is
    still written, just flagged ESTIMATED), or None when fresh/unknown."""
    if now is None:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        now = timestamp_indian()
    stale = baseline_staleness(as_of_iso, now)
    if stale is None:
        return None
    return (f"{ESTIMATED_TAG} {label} batch is from session {stale.isoformat()}, "
            f"older than the last trading session")
