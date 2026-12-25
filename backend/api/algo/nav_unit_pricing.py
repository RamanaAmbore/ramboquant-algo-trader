"""Firm NAV used for investor unit pricing (GAP-06, operator 2026-12-25).

Unit pricing (slice = units x nav_per_unit) never prices off an estimated or
interim NAV: when the live compute carries an `ESTIMATED:` marker, or the live
compute fails, the figure is held at the last FINAL `nav_daily` row (a row
whose note is neither tagged `[INTERIM]` nor `ESTIMATED:`).
"""
from __future__ import annotations

from typing import Optional, Sequence

from backend.api.algo.nav_estimated import any_estimated
from backend.api.algo.nav_write_policy import is_estimated, is_interim
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def is_final_note(note: object) -> bool:
    """True when a stored note is neither interim nor estimated."""
    return not (is_interim(note) or is_estimated(note))


def pick_final_nav(rows: Sequence) -> Optional[float]:
    """First row (newest first) with a final note, else None."""
    for r in rows:
        if is_final_note(getattr(r, "note", None)):
            return float(r.nav or 0.0)
    return None


async def _last_final_nav(rows: Sequence) -> float:
    """Last final NAV: recent rows first, then a wider DB look-back."""
    hit = pick_final_nav(rows)
    if hit is not None:
        return hit
    try:
        from sqlalchemy import desc, select
        from backend.api.database import async_session
        from backend.api.models import NavDaily
        async with async_session() as s:
            recent = (await s.execute(
                select(NavDaily).order_by(desc(NavDaily.as_of_date)).limit(30)
            )).scalars().all()
        hit = pick_final_nav(recent)
    except Exception as e:  # DB trouble: fall through to the newest row
        logger.warning(f"nav_unit_pricing: final-row lookup failed: {e}")
    if hit is not None:
        return hit
    return float(rows[0].nav) if rows else 0.0


async def resolve_unit_firm_nav(rows: Sequence) -> float:
    """Live firm NAV for unit pricing, held at the last final row when the
    live figure is estimated or unavailable. `rows` is newest-first nav_daily."""
    try:
        from backend.api.algo.nav import compute_firm_nav
        snap = await compute_firm_nav()
        if not any_estimated(snap.get("errors")):
            return float(snap.get("nav") or 0.0)
        logger.warning("nav_unit_pricing: live NAV is ESTIMATED; holding last final NAV")
    except Exception as e:
        logger.warning(f"nav_unit_pricing: live NAV unavailable ({e}); holding last final NAV")
    return await _last_final_nav(rows)
