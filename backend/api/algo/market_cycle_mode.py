"""Per-bucket cutover settings (framework F, section I correction 1).

`market_cycle.<bucket>_mode` in {off, shadow, on} (default off: legacy schedulers own
the bucket) is read from the DB once per process, so the framework and the legacy
entry points always agree. `market_cycle.<bucket>_since` is written on the first boot
at mode on: earlier cycle dates are never materialised for the bucket."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

MODES = ("off", "shadow", "on")
_resolved: dict = {}
_lock = asyncio.Lock()


async def marker_fresh(key: str) -> "str | None":
    """One setting read straight from the DB (never the per-process cache). Raises on
    a DB error: an unreadable marker must block, not look unset."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import Setting
    async with async_session() as s:
        return (await s.execute(select(Setting.value).where(Setting.key == key))).scalar_one_or_none()


async def marker_date(key: str) -> "date | None":
    raw = await marker_fresh(key)
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


async def mode_of(bucket: str) -> str:
    async with _lock:
        if bucket not in _resolved:
            try:
                raw = (await marker_fresh(f"market_cycle.{bucket}_mode") or "off").strip().lower()
            except Exception as e:
                logger.warning("[MARKET-CYCLE] mode of %s unreadable, legacy keeps it: %s", bucket, e)
                raw = "off"
            _resolved[bucket] = raw if raw in MODES else "off"
    return _resolved[bucket]


async def cycle_owns(bucket: str) -> bool:
    """True when the legacy entry points of `bucket` must stand down."""
    return await mode_of(bucket) == "on"


async def since_of(bucket: str, trigger, now: datetime) -> date:
    """The first cycle date the framework runs `bucket` for, persisted once."""
    key = f"market_cycle.{bucket}_since"
    found = await marker_date(key)
    if found is not None:
        return found
    today = now.date()
    since = today if now < trigger(today) else today + timedelta(days=1)
    from backend.shared.helpers.settings import set_string
    await set_string(key, since.isoformat(), category="market_cycle",
                     description=f"First cycle date the market cycle runs bucket {bucket}.")
    return since


async def load_modes(cycle, now: datetime) -> dict:
    out: dict = {}
    for key, bucket in cycle.buckets.items():
        mode = await mode_of(key)
        since = await since_of(key, bucket.trigger, now) if mode == "on" else None
        out[key] = (mode, since)
    return out
