"""#197 stage 4: database checkout waits are counted per priority level."""
import asyncio

import pytest
from sqlalchemy.util import greenlet_spawn

from backend.api import database
from backend.api.persistence.timed_pool import TimedQueuePool
from backend.brokers.priority import at_level
from backend.shared.helpers import wait_stats


@pytest.fixture(autouse=True)
def _reset():
    wait_stats.reset()
    yield
    wait_stats.reset()


class _Conn:
    def rollback(self):
        pass

    def close(self):
        pass


def test_main_engine_uses_the_timed_pool():
    assert isinstance(database.engine.pool, TimedQueuePool)
    assert (database.engine.pool.size(), database.engine.pool._max_overflow) == (5, 10)


def test_checkout_wait_is_counted_at_the_callers_level():
    pool = TimedQueuePool(_Conn, pool_size=1, max_overflow=0, timeout=2)

    async def go():
        held = await greenlet_spawn(pool.connect)

        async def waiter():
            with at_level(1):
                conn = await greenlet_spawn(pool.connect)
                await greenlet_spawn(conn.close)

        waiting = asyncio.ensure_future(waiter())
        await asyncio.sleep(0.1)
        await greenlet_spawn(held.close)
        await waiting

    asyncio.run(go())
    rows = {r["level"]: r for r in wait_stats.snapshot() if r["resource"] == "db-pool"}
    assert rows["L3"]["waited"] == 0
    assert rows["L1"]["waited"] == 1 and rows["L1"]["max_ms"] >= 50
