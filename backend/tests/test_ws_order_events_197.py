"""#197 stage 4: routine browser frames never push out an order event."""
import asyncio
import inspect
import json

import pytest

from backend.api.routes import ws

ORDER = [json.dumps({"event": "order_update", "n": i}) for i in range(30)]
ROUTINE = json.dumps({"event": "performance_updated"})


@pytest.fixture
def queue():
    q = asyncio.Queue(maxsize=ws.HARD_LIMIT)
    ws._connection_queues.add(q)
    yield q
    ws._connection_queues.discard(q)
    ws._overflowed_queues.discard(q)


def _drain(q):
    return [q.get_nowait() for _ in range(q.qsize())]


def test_order_events_queue_past_the_routine_limit(queue):
    for _ in range(ws.SOFT_LIMIT + 5):
        ws.broadcast(ROUTINE)
    for m in ORDER:
        ws.broadcast(m)
    frames = _drain(queue)
    assert frames == [ROUTINE] * ws.SOFT_LIMIT + ORDER
    assert queue in ws._overflowed_queues       # routine drops still resync


def test_full_queue_evicts_the_oldest_routine_frame(queue):
    small = asyncio.Queue(maxsize=3)
    ws._connection_queues.discard(queue)
    ws._connection_queues.add(small)
    try:
        ws.broadcast(ORDER[0])
        ws.broadcast(ROUTINE)
        ws.broadcast(ORDER[1])
        ws.broadcast(ORDER[2])                  # full: ROUTINE goes
        assert _drain(small) == ORDER[:3]
        for m in ORDER[:4]:                     # nothing routine left to drop
            ws.broadcast(m)
        assert _drain(small) == ORDER[:3] and small in ws._overflowed_queues
    finally:
        ws._connection_queues.discard(small)
        ws._overflowed_queues.discard(small)


def test_a_frame_that_is_not_json_is_routine(queue):
    for bad in ("x", "[1]"):
        assert ws._is_order_event(bad) is False


def test_connections_use_the_hard_limit():
    assert "maxsize=HARD_LIMIT" in inspect.getsource(ws)
