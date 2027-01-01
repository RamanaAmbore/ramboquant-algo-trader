"""#197 stage 4: a full or stopping order event queue loses no row."""
import asyncio

import pytest

from backend.api.algo.order_events import order_event_queue
from backend.api.persistence.event_queue import EventQueue


class _Db:
    def __init__(self):
        self.rows, self.down, self.gate = [], False, None

    def __call__(self):
        db = self

        class _Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def execute(self, stmt, batch):
                if db.down:
                    raise ConnectionError("database down")
                if db.gate is not None:
                    await db.gate.wait()
                db.pending = list(batch)

            async def commit(self):
                db.rows.extend(db.pending)

        return _Session()


def _queue(db, **kw):
    from backend.api.models import AlgoOrderEvent
    return EventQueue(AlgoOrderEvent, name="t", session_factory=db, **kw)


def test_order_event_queue_keeps_rows():
    assert order_event_queue.on_full == "keep"


async def test_overflow_while_the_database_is_down_loses_nothing():
    db = _Db()
    q = _queue(db, max_queue=3, batch_size=4, on_full="keep")
    db.down = True
    for i in range(5):
        await q.enqueue(i=i)
        await q._flush()
    for i in range(5, 10):
        q.enqueue_nowait(i=i)
    assert q.get_health()["dropped"] == 0 and q.get_health()["depth"] == 10
    db.down = False
    await q.stop()
    assert [r["i"] for r in db.rows] == list(range(10))


async def test_stop_during_a_flush_lets_it_finish():
    db = _Db()
    db.gate = asyncio.Event()
    q = _queue(db, flush_interval_s=0.01)
    await q.start()
    await q.enqueue(i=1)
    await asyncio.sleep(0.05)              # the flush has popped the row
    stopping = asyncio.ensure_future(q.stop())
    await asyncio.sleep(0.01)
    db.gate.set()
    await stopping
    assert db.rows == [{"i": 1}]


async def test_stop_does_not_wait_for_the_next_interval():
    db = _Db()
    q = _queue(db, flush_interval_s=60.0)
    await q.start()
    await q.enqueue(i=1)
    await asyncio.wait_for(q.stop(), 1)
    assert db.rows == [{"i": 1}]


async def test_cancelled_flush_puts_its_batch_back():
    db = _Db()
    db.gate = asyncio.Event()
    q = _queue(db)
    await q.enqueue(i=1)
    flush = asyncio.ensure_future(q._flush())
    await asyncio.sleep(0.01)
    flush.cancel()
    with pytest.raises(asyncio.CancelledError):
        await flush
    assert q.get_health()["depth"] == 1
