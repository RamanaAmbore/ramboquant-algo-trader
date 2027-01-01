"""
WebSocket endpoint — pushes live performance data to connected clients.

Background worker publishes to Redis pub/sub channel 'performance:update'.
This handler subscribes and fans out to all connected browser sessions.

Usage (client JS):
    const ws = new WebSocket("ws://localhost:8000/ws/performance");
    ws.onmessage = (e) => {
        const data = JSON.parse(e.data);
        // data.event === "performance_updated"
        // data.refreshed_at — display timestamp
        // Re-fetch from /api/holdings/, /api/positions/, /api/funds/ as needed
    };

Ping/pong for connection health:
    ws.send("ping")  →  receives "pong"
"""

import asyncio
import json

from litestar import WebSocket, websocket as ws_handler
from litestar.exceptions import WebSocketDisconnect

from backend.api.middleware.viewer_payload import redact_text
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Module-level registry — each active WS connection has a dedicated asyncio.Queue.
# broadcast() puts messages into every queue; each connection's send-loop drains it.
_connection_queues: set[asyncio.Queue] = set()


# Queues of sockets that proved a valid JWT (first frame `auth <jwt>`).
# Producers broadcast REAL account ids; a queue NOT in this set belongs to an
# anonymous/demo visitor and gets the frame redacted at send time (operator rule
# 2026-12-24, issue #33: mask only when the caller is not signed in).
_signed_in_queues: set[asyncio.Queue] = set()


def mask_ws_message(message: str) -> str:
    """A broadcast frame as a limited viewer may see it: account and client
    ids masked anywhere in it, raw broker payloads dropped. A frame with
    nothing to hide passes through byte-identical."""
    return redact_text(message)


def _frame_for(queue: asyncio.Queue, message: str) -> str:
    return message if queue in _signed_in_queues else mask_ws_message(message)


def _auth_frame_valid(data: str) -> bool:
    """True for an `auth <jwt>` frame carrying a valid token."""
    if not isinstance(data, str) or not data.startswith("auth "):
        return False
    try:
        from backend.api.routes.auth import verify_token
        return verify_token(data[5:].strip()) is not None
    except Exception:
        return False


# Queues that dropped an event since their last send: one WARNING per episode,
# and the next send is preceded by a resync marker so the UI refetches (#56).
# `performance_updated` is the event every page already refetches on.
_overflowed_queues: set[asyncio.Queue] = set()
RESYNC_FRAME = json.dumps({"event": "performance_updated", "resync": True})


# Order events are kept ahead of routine frames (#197): other frames are
# refused past SOFT_LIMIT queued, order events only at the queue's own size.
ORDER_EVENTS = frozenset({
    "order_update", "position_filled", "fill_event", "book_changed",
    "positions_refreshed",
})
SOFT_LIMIT = 10
HARD_LIMIT = 1000


def _is_order_event(message: str) -> bool:
    try:
        return json.loads(message).get("event") in ORDER_EVENTS
    except (ValueError, AttributeError):
        return False


def _evict_routine_frame(q: asyncio.Queue) -> bool:
    """Drop the oldest non-order frame from a full queue; order is kept."""
    frames = [q.get_nowait() for _ in range(q.qsize())]
    victim = next((i for i, m in enumerate(frames) if not _is_order_event(m)), None)
    for i, m in enumerate(frames):
        if i != victim:
            q.put_nowait(m)
    return victim is not None


def _mark_overflowed(q: asyncio.Queue) -> None:
    if q not in _overflowed_queues:
        _overflowed_queues.add(q)
        logger.warning("WS client queue full: events dropped; resync marker queued for it")


def broadcast(message: str) -> None:
    """Fan out a message to every connected WebSocket client (non-blocking)."""
    order = _is_order_event(message)
    for q in list(_connection_queues):
        if not order and q.qsize() >= SOFT_LIMIT:
            _mark_overflowed(q)          # never block the producer
            continue
        if q.full():
            _mark_overflowed(q)
            if not (order and _evict_routine_frame(q)):
                continue
        q.put_nowait(message)


@ws_handler("/ws/performance")
async def performance_ws_handler(socket: WebSocket) -> None:
    await socket.accept()

    queue: asyncio.Queue = asyncio.Queue(maxsize=HARD_LIMIT)
    _connection_queues.add(queue)
    logger.info(
        f"WS client connected: {socket.client}  total={len(_connection_queues)}"
    )

    async def _send_loop() -> None:
        """Wait for queued messages and push them to the client."""
        while True:
            msg = await queue.get()
            if queue in _overflowed_queues:
                _overflowed_queues.discard(queue)
                await socket.send_data(RESYNC_FRAME)
            await socket.send_data(_frame_for(queue, msg))

    async def _recv_loop() -> None:
        """Handle incoming frames — only ping/pong for now."""
        while True:
            data = await socket.receive_data(mode="text")
            if data == "ping":
                await socket.send_data("pong")
            elif _auth_frame_valid(data):
                _signed_in_queues.add(queue)

    send_task = asyncio.create_task(_send_loop())
    recv_task = asyncio.create_task(_recv_loop())

    try:
        _done, pending = await asyncio.wait(
            [send_task, recv_task],
            return_when=asyncio.FIRST_EXCEPTION,
        )
        for task in pending:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, WebSocketDisconnect, Exception):
                pass
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        _connection_queues.discard(queue)
        _signed_in_queues.discard(queue)
        _overflowed_queues.discard(queue)
        logger.info(
            f"WS client disconnected: {socket.client}  total={len(_connection_queues)}"
        )
        try:
            await socket.close()
        except Exception:
            pass
