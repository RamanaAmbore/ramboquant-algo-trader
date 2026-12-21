"""Best-effort writer for the append-only market summary/outlook history.

One row per cycle_date. A primary row ('ai' Gemini or 'claude' published) may
replace any existing row for the day (regeneration); a non-primary row
(digest/fallback) NEVER replaces a primary row.
A failure here is logged (masked WARNING) and never propagates.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone
from typing import Any, Optional

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

KINDS = ("report", "outlook")
PRIMARY = ("ai", "claude")


def _model_for(kind: str):
    from backend.api.models_market_history import MarketOutlookHistory, MarketReportHistory
    return MarketReportHistory if kind == "report" else MarketOutlookHistory


def input_hash(*parts: Any) -> str:
    """sha256 over prompt inputs; only the digest is ever stored."""
    h = hashlib.sha256()
    for p in parts:
        h.update(repr(p).encode("utf-8", "replace"))
    return h.hexdigest()


def _cycle_day(raw: Any) -> date:
    try:
        return date.fromisoformat(str(raw).strip()[:10])
    except ValueError:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        return timestamp_indian().date()


async def write_market_history(kind: str, resp: Any, session_factory: Any = None) -> bool:
    """Upsert today's history row. Returns True when written/kept; never raises."""
    try:
        from backend.api.database import async_session
        Model = _model_for(kind)
        by = (getattr(resp, "generated_by", None) or "ai")
        vals = dict(
            cycle_date=_cycle_day(resp.cycle_date), content=resp.content, generated_by=by,
            model=getattr(resp, "model", None), status="ok",
            input_hash=getattr(resp, "input_hash", None), created_at=datetime.now(timezone.utc),
        )
        async with (session_factory or async_session)() as s:
            if s.bind.dialect.name == "sqlite":
                from sqlalchemy.dialects.sqlite import insert
            else:
                from sqlalchemy.dialects.postgresql import insert
            ins = insert(Model).values(**vals)
            upd = {k: ins.excluded[k] for k in vals}
            stmt = ins.on_conflict_do_update(
                index_elements=["cycle_date"], set_=upd,
                where=None if by in PRIMARY else Model.generated_by.notin_(PRIMARY))
            await s.execute(stmt)
            await s.commit()
        return True
    except Exception as e:
        logger.warning(f"market history write failed ({kind}): {type(e).__name__}")
        return False
