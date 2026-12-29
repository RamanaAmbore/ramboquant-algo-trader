"""#171: dropping the positions cache also drops the cached expiry close plan."""
import asyncio

from backend.api import cache
from backend.api.routes.expiry import PLAN_CACHE_KEY


def _run(coro):
    return asyncio.run(coro)


def test_invalidate_positions_drops_every_close_plan_entry():
    keys = [PLAN_CACHE_KEY, f"{PLAN_CACHE_KEY}:GOLDM:2026-12-29"]

    async def scenario():
        for k in keys:
            await cache.get_or_fetch(k, lambda: "old", 60)
        await cache.get_or_fetch("other_171", lambda: "kept", 60)
        cache.invalidate("positions")
        fresh = [await cache.get_or_fetch(k, lambda: "new", 60) for k in keys]
        return fresh, await cache.get_or_fetch("other_171", lambda: "new", 60)

    fresh, other = _run(scenario())
    assert fresh == ["new", "new"]
    assert other == "kept"


def test_invalidate_another_key_keeps_the_plan():
    async def scenario():
        cache.invalidate(PLAN_CACHE_KEY)
        await cache.get_or_fetch(PLAN_CACHE_KEY, lambda: "old", 60)
        cache.invalidate("funds")
        return await cache.get_or_fetch(PLAN_CACHE_KEY, lambda: "new", 60)

    assert _run(scenario()) == "old"
