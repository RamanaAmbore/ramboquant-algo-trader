"""#56: a full per-client WS queue logs ONE warning per episode, never blocks the
producer, and the next frame to that client is preceded by a resync marker."""
import asyncio
import json
from unittest.mock import patch

import pytest

from backend.api.routes import ws

pytestmark = pytest.mark.asyncio


async def test_overflow_warns_once_marks_queue_and_never_blocks():
    q = asyncio.Queue(maxsize=2)
    ws._connection_queues.add(q)
    try:
        with patch.object(ws, "logger") as log:
            for i in range(6):
                ws.broadcast(f'{{"event":"x","i":{i}}}')
        assert q in ws._overflowed_queues
        assert q.qsize() == 2
        assert log.warning.call_count == 1
    finally:
        ws._connection_queues.discard(q); ws._overflowed_queues.discard(q)


async def test_send_loop_emits_resync_marker_before_next_frame():
    sent = []

    class FakeSocket:
        client = "t"
        async def accept(self): pass
        async def send_data(self, d): sent.append(d)
        async def receive_data(self, mode="text"): await asyncio.sleep(3600)
        async def close(self): pass

    task = asyncio.create_task(ws.performance_ws_handler.fn(FakeSocket()))
    await asyncio.sleep(0.05)
    q = next(iter(ws._connection_queues))
    ws._overflowed_queues.add(q)
    ws.broadcast('{"event":"order_update"}')
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except BaseException:
        pass
    assert json.loads(sent[0]) == {"event": "performance_updated", "resync": True}
    assert json.loads(sent[1])["event"] == "order_update"
    assert q not in ws._overflowed_queues
