"""Close behaviour of an expiry-close row survives its hold (#110 D3).

A HELD expiry close used to carry its category and tier only in `hold_json`,
which the release clears, and no `intent`. So the chase rebuilt after a
restart (stuck-OPEN recovery) ran at MED with no rejection-hold deadline, and
the chase resumed after a second (repeated-rejection) hold lost `intent=close`
and the expiry-only rejection-hold fields that deadline-close pricing keys on.

The row itself now says what it is: `intent="close"` and a tier mark in
`detail`, both written at staging. Everything here reads the row only.
"""

from __future__ import annotations

import re

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

EXPIRY_HOLD_REASON = "expiry close (held by default)"
_TIER_RE = re.compile(r"chase tier (LOW|MED|HIGH)\b")


def staging_detail(reason: str, price_policy: str | None) -> str:
    """`detail` text of a HELD row; an expiry close also records its tier."""
    detail = f"Pending: {reason}"
    tier = (price_policy or "").upper().removeprefix("CHASE_")
    if reason == EXPIRY_HOLD_REASON and tier in ("LOW", "MED", "HIGH"):
        detail += f" · chase tier {tier}"
    return detail


def is_expiry_close_row(row) -> bool:
    return EXPIRY_HOLD_REASON in (getattr(row, "detail", None) or "")


def row_tier(row) -> str | None:
    m = _TIER_RE.search(getattr(row, "detail", None) or "")
    return m.group(1).lower() if m else None


def apply_expiry_close_fields(cfg, exchange: str) -> None:
    """The expiry-only rejection-hold fields `_chase_released` sets. A
    resolver failure never stops a close: the chase runs without a deadline."""
    try:
        from backend.api.algo.expiry import (
            EXPIRY_REJECTION_HOLD_RELEASE_POLICY, _resolve_exchange_close_utc)
        cfg.rejection_hold_policy = EXPIRY_REJECTION_HOLD_RELEASE_POLICY
        cfg.rejection_hold_close_time_utc = _resolve_exchange_close_utc(exchange)
    except Exception as e:
        logger.warning(f"[EXPIRY-RESUME] rejection-hold fields not restored on {exchange}: {e}")


def recovery_config(row, cfg):
    """ChaseConfig for a restart / HALT recovery of `row`, from the default
    `cfg`. An expiry close keeps its tier and rejection-hold fields."""
    expiry = is_expiry_close_row(row)
    if expiry:
        from backend.api.routes.orders_helpers import _live_chase_config
        cfg = _live_chase_config(row_tier(row) or "high", intent="close")
    intent = getattr(row, "intent", None)
    if intent is not None:
        cfg.intent = intent
    cfg.exchange = getattr(row, "exchange", None) or cfg.exchange
    cfg.product = getattr(row, "product", None) or cfg.product
    if expiry:
        apply_expiry_close_fields(cfg, cfg.exchange)
    return cfg


async def _load_row(row_id):
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        return (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id))).scalar_one_or_none()


async def resume_kwargs(row_id, *, load_row=None) -> dict:
    """Keyword arguments for `_chase_released` when a released row is retried
    (restart recovery): the row's own tier and, for an expiry close, the
    rejection-hold eligibility. Any other row, or a failed read, gets the
    previous behaviour (MED, not eligible)."""
    try:
        row = await (load_row or _load_row)(row_id)
    except Exception as e:
        logger.warning(f"[EXPIRY-RESUME] order {row_id}: row read failed, resuming at MED: {e}")
        row = None
    if row is None or not is_expiry_close_row(row):
        return {"level": "med"}
    return {"level": row_tier(row) or "high", "rejection_hold_eligible": True}


async def restore_after_hold(cfg, row_id, exchange: str, *, load_row=None) -> None:
    """Called by `_resume_chase_after_hold`: an expiry-close row released from
    a repeated-rejection hold gets its close intent and rejection-hold fields
    back, so the next rejection hold is bounded and pricing stays deadline."""
    try:
        row = await (load_row or _load_row)(row_id)
    except Exception as e:
        logger.warning(f"[EXPIRY-RESUME] order {row_id}: row read failed: {e}")
        return
    if row is None or not is_expiry_close_row(row):
        return
    cfg.intent = "close"
    apply_expiry_close_fields(cfg, exchange)
