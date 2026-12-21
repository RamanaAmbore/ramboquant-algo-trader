"""Light ASGI middleware: wall time per heavy route -> latency_log.

Always on (two perf_counter reads + a deque append per heavy request, no DB).
"""
from __future__ import annotations

import time

from litestar.middleware import ASGIMiddleware
from litestar.types import ASGIApp, Receive, Scope, Send

from backend.api.helpers import latency_log


class RouteLatencyMiddleware(ASGIMiddleware):
    async def handle(self, scope: Scope, receive: Receive, send: Send,
                     next_app: ASGIApp) -> None:
        if scope.get("type") != "http":
            await next_app(scope, receive, send)
            return
        path = scope.get("path") or ""
        if (not path.startswith(latency_log.HEAVY_ROUTE_PREFIXES)
                or path.startswith(latency_log.EXCLUDED_ROUTE_PREFIXES)):
            await next_app(scope, receive, send)
            return
        status = {"v": 0}

        async def _send(message) -> None:  # type: ignore[no-untyped-def]
            if message.get("type") == "http.response.start":
                status["v"] = int(message.get("status") or 0)
            await send(message)

        t0 = time.perf_counter()
        try:
            await next_app(scope, receive, _send)
        finally:
            try:
                latency_log.note_route(scope.get("method") or "GET", path,
                                       (time.perf_counter() - t0) * 1000.0, status["v"])
            except Exception:  # noqa: BLE001
                pass
