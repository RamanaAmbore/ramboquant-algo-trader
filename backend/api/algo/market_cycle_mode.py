"""Per-bucket cutover settings (framework F, section I correction 1).

`market_cycle.<bucket>_mode` in {off, shadow, on} (default off: legacy schedulers own
the bucket) and `market_cycle.<bucket>_since` are resolved from the DB once per
process, so the framework and the legacy entry points always agree. `since` is written
on the first boot at mode on and cleared by a boot at any other mode: earlier cycle
dates are never materialised for the bucket, and legacy keeps them."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta

from backend.shared.helpers.date_time_utils import timestamp_indian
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


async def since_of(bucket: str, trigger, now: datetime) -> date:
    """The first cycle date the framework runs `bucket` for, persisted once: today
    only when today's trigger is still ahead."""
    key = f"market_cycle.{bucket}_since"
    found = await marker_date(key)
    if found is not None:
        return found
    today = now.date()
    since = today if now < trigger(today) else today + timedelta(days=1)
    await _write_since(key, since.isoformat(), bucket)
    return since


async def _write_since(key: str, value: str, bucket: str) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(key, value, category="market_cycle",
                     description=f"First cycle date the market cycle runs bucket {bucket}.")


async def _read(bucket: str, now: datetime) -> tuple:
    raw = (await marker_fresh(f"market_cycle.{bucket}_mode") or "off").strip().lower()
    mode = raw if raw in MODES else "off"
    if mode != "on":
        # A later `on` must pick a new first date, never reuse the old one mid-day.
        key = f"market_cycle.{bucket}_since"
        if await marker_fresh(key):
            await _write_since(key, "", bucket)
        return mode, None
    from backend.api.algo.market_cycle_buckets import CYCLE
    return mode, await since_of(bucket, CYCLE.buckets[bucket].trigger, now)


async def resolve(bucket: str, now: "datetime | None" = None) -> tuple:
    """(mode, since) resolved once per process, the single answer for the framework
    and every legacy gate. Any DB error resolves to off for BOTH: one owner."""
    async with _lock:
        if bucket not in _resolved:
            try:
                _resolved[bucket] = await _read(bucket, now or timestamp_indian())
            except Exception as e:
                logger.warning("[MARKET-CYCLE] mode of %s unreadable, legacy keeps it: %s", bucket, e)
                _resolved[bucket] = ("off", None)
    return _resolved[bucket]


async def cycle_owns(bucket: str, day: "date | None" = None) -> bool:
    """True when the legacy entry points of `bucket` stand down for `day`: mode on AND
    `day` on or after the bucket's first framework date."""
    mode, since = await resolve(bucket)
    return mode == "on" and (day or timestamp_indian().date()) >= since


async def load_modes(cycle, now: datetime) -> dict:
    return {key: await resolve(key, now) for key in cycle.buckets}
