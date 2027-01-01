"""#197 audit: the order event queue loses no row to a cancel, does not retry
a row the database can never take, and has a hard limit that alerts."""
import asyncio
import inspect

import asyncpg
import pytest
from sqlalchemy.exc import CompileError, DBAPIError, IntegrityError, InterfaceError, OperationalError

from backend.api import app as api_app
from backend.api.persistence import event_queue
from backend.api.persistence.event_queue import EventQueue, _is_bad_row


class _Orig(Exception):
    def __init__(self, sqlstate=None, cause=None):
        super().__init__(sqlstate)
        self.sqlstate, self.__cause__ = sqlstate, cause


def _err(cls=DBAPIError, sqlstate=None, cause=None, **kw):
    return cls("insert", {}, _Orig(sqlstate, cause), **kw)


@pytest.mark.parametrize("exc,bad", [
    (_err(sqlstate="22001"), True), (_err(sqlstate="22021"), True),
    (_err(sqlstate="54000"), True), (_err(IntegrityError, "23503"), True),
    (_err(InterfaceError, cause=asyncpg.exceptions._base.DataError("invalid input")), True),
    (_err(sqlstate=asyncpg.exceptions.DataError.sqlstate), True),
    (CompileError("unconsumed column"), True),
    (_err(InterfaceError), False), (_err(OperationalError, "08006"), False),
    (_err(sqlstate="57P01"), False), (_err(sqlstate="22001", connection_invalidated=True), False),
    (ConnectionError("down"), False),
])
def test_which_errors_name_the_row(exc, bad):
    assert _is_bad_row(exc) is bad


class _Db:
    """Fails per `fault(batch)`; records committed rows."""

    def __init__(self, fault):
        self.rows, self.fault = [], fault

    def __call__(self):
        db = self

        class _Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def execute(self, stmt, batch):
                await db.fault(batch)
                self.batch = list(batch)

            async def commit(self):
                db.rows.extend(self.batch)

        return _Session()


def _queue(db, **kw):
    from backend.api.models import AlgoOrderEvent
    return EventQueue(AlgoOrderEvent, name="t", session_factory=db, on_full="keep", **kw)


async def test_a_too_long_value_is_dropped_and_the_rest_land():
    async def fault(batch):
        if any(r["i"] == 1 for r in batch):
            raise _err(sqlstate="22001")

    db = _Db(fault)
    q = _queue(db)
    for i in range(3):
        await q.enqueue(i=i)
    await q._flush()
    assert [r["i"] for r in db.rows] == [0, 2] and q.get_health()["depth"] == 0
    assert q.get_health()["dropped"] == 1


async def test_cancel_during_the_per_row_fallback_keeps_the_unwritten_rows():
    hang = asyncio.Event()

    async def fault(batch):
        if len(batch) > 1:
            raise _err(sqlstate="22001")        # forces the per-row fallback
        if batch[0]["i"] == 1:
            await hang.wait()

    db = _Db(fault)
    q = _queue(db)
    for i in range(4):
        await q.enqueue(i=i)
    flush = asyncio.ensure_future(q._flush())
    await asyncio.sleep(0.02)
    flush.cancel()
    with pytest.raises(asyncio.CancelledError):
        await flush
    assert [r["i"] for r in db.rows] == [0]
    assert [r["i"] for r in q._queue] == [1, 2, 3]


def test_hard_limit_drops_with_an_error(monkeypatch):
    errors = []
    monkeypatch.setattr(event_queue.logger, "error", errors.append)
    q = _queue(_Db(None), max_queue=2, hard_limit=4)
    for i in range(7):
        q.enqueue_nowait(i=i)
    assert q.get_health()["depth"] == 4 and q.get_health()["dropped"] == 3
    assert len(errors) == 1 and "DROPPED" in errors[0]
    assert _queue(_Db(None)).hard_limit == 100_000


def test_shutdown_drains_the_order_queue_again_last():
    src = inspect.getsource(api_app._stop_event_queues)
    first, loop = src.split("await order_event_queue.stop()", 1)
    assert "mcp_audit_queue, order_event_queue):" in loop
