"""Dev persists prod's proxied market / outlook payload into its OWN DB rows (#48 c).

Dev never generates content; it reads prod over loopback HTTP
(`dev_content_proxy.fetch_from_prod`). Each successful fetch is also written
into dev's own `market_report` / `market_outlook` id=1 row so a cold dev boot
during a prod restart serves the last prod copy from dev's own database
instead of an older unrelated row. Loopback HTTP only: no cross-database access.

Rules: keyed by `cycle_date` (ISO strings compare chronologically); a row with
a NEWER cycle_date is never overwritten; an identical copy is a no-op
(idempotent); a prod digest never replaces an AI copy of the same cycle.
Never raises, never runs on prod.
"""
from datetime import datetime, timezone

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _should_write(row, incoming) -> bool:
    if row is None:
        return True
    if row.cycle_date > incoming.cycle_date:
        return False
    if row.cycle_date == incoming.cycle_date:
        if row.content == incoming.content:
            return False
        if (getattr(incoming, "generated_by", None) == "digest"
                and (getattr(row, "generated_by", None) or "ai") != "digest"):
            return False
    return True


async def persist_proxied(kind: str, payload, session_factory=None) -> bool:
    """Upsert dev's own row from a successfully proxied prod payload.
    kind: 'market' | 'outlook'. Returns True when a write happened."""
    try:
        from backend.shared.helpers.utils import is_prod_branch
        if session_factory is None and is_prod_branch():
            return False
        from backend.api.database import async_session
        from backend.api.models import MarketOutlook, MarketReport
        model = MarketReport if kind == "market" else MarketOutlook
        async with (session_factory or async_session)() as s:
            row = await s.get(model, 1)
            if not _should_write(row, payload):
                return False
            vals = dict(content=payload.content, cycle_date=payload.cycle_date,
                        refreshed_at=payload.refreshed_at,
                        generated_at=datetime.now(timezone.utc))
            if kind == "market":
                vals["generated_by"] = getattr(payload, "generated_by", None)
            if row is None:
                s.add(model(id=1, **vals))
            else:
                for k, v in vals.items():
                    setattr(row, k, v)
            await s.commit()
        logger.info(f"[DEV-CONTENT-PROXY] persisted prod {kind} copy (cycle {payload.cycle_date}) into dev DB")
        return True
    except Exception as e:
        logger.warning(f"[DEV-CONTENT-PROXY] persist {kind} failed: {type(e).__name__}")
        return False
