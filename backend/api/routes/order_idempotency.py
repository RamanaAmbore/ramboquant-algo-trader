"""Client-key idempotency for the order ticket and draft create (GAP-23, GAP-75, GAP-68).

The ticket sends a client-generated `X-Idempotency-Key` header (one key per
operator intent, reused by a double click or a retry). The server runs the
placement once per key: a concurrent duplicate awaits the first run and gets
its response; a duplicate inside `TTL_S` after success gets the stored
response; a failed run frees the key so a deliberate retry can place.
The same key with a different payload is refused (409), never replayed.
Process-local (the API runs one worker); drafts add a DB content window.
"""
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timedelta, timezone

from litestar.exceptions import HTTPException

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.exchanges import exch_or_default

logger = get_logger(__name__)

HEADER = "x-idempotency-key"
TTL_S = 120.0
DRAFT_WINDOW_S = 5
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_done: dict[str, tuple[float, tuple, object]] = {}
_inflight: dict[str, tuple[tuple, "asyncio.Future"]] = {}


def client_key(request) -> str | None:
    """The validated key from the request header, None when absent."""
    raw = None
    try:
        raw = request.headers.get(HEADER)
    except Exception:
        return None
    if not isinstance(raw, str) or not raw.strip():
        return None  # absent, or a non-HTTP caller (MCP) with no real header
    key = raw.strip()
    if not _KEY_RE.match(key):
        raise HTTPException(status_code=400,
                            detail="X-Idempotency-Key must be 8-64 chars of [A-Za-z0-9_-]")
    return key


def ticket_fingerprint(data) -> tuple:
    g = lambda n: getattr(data, n, None)  # noqa: E731
    return (g("mode"), (g("side") or "").upper(), (g("tradingsymbol") or "").upper(),
            (g("exchange") or "").upper(), g("quantity"), g("price"),
            g("account"), g("order_type"), g("product"))


def _purge(now: float) -> None:
    for k in [k for k, v in _done.items() if now - v[0] > TTL_S]:
        _done.pop(k, None)


async def run_once(key: str | None, fingerprint: tuple, factory):
    """Run `factory()` at most once per `key` (see module docstring)."""
    if not key:
        return await factory()
    now = time.monotonic()
    _purge(now)
    hit = _done.get(key)
    if hit is not None:
        if hit[1] != fingerprint:
            raise HTTPException(status_code=409,
                                detail="Idempotency key reused with a different order")
        logger.info("[IDEMPOTENT] key replay served from cache")
        return hit[2]
    pend = _inflight.get(key)
    if pend is not None:
        if pend[0] != fingerprint:
            raise HTTPException(status_code=409,
                                detail="Idempotency key reused with a different order")
        logger.info("[IDEMPOTENT] concurrent duplicate awaits the first request")
        return await asyncio.shield(pend[1])
    fut: asyncio.Future = asyncio.get_running_loop().create_future()
    fut.add_done_callback(lambda f: f.cancelled() or f.exception())  # mark retrieved
    _inflight[key] = (fingerprint, fut)
    try:
        result = await factory()
    except BaseException as e:
        _inflight.pop(key, None)
        if isinstance(e, Exception):
            fut.set_exception(e)
        else:
            fut.cancel()
        raise
    _done[key] = (time.monotonic(), fingerprint, result)
    _inflight.pop(key, None)
    fut.set_result(result)
    return result


async def ticket_once(data, request, handler):
    return await run_once(client_key(request), ticket_fingerprint(data),
                          lambda: handler(data, request))


async def create_draft_once(data, request):
    """POST /drafts: keyed replay plus a short identical-content window so
    two clicks without a key still make one row (GAP-68). A draft is never
    sent to a broker, so no market-hours gate applies (drafts are planned
    while closed)."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.schemas import DraftOrderCreateResponse

    sym = data.symbol.upper().strip()
    side = data.transaction_type.upper()
    exch = exch_or_default(data.exchange).upper()
    acct = (data.account or "").strip()
    price = float(data.price) if data.price is not None else None

    async def _create():
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=DRAFT_WINDOW_S)
        async with async_session() as s:
            q = select(AlgoOrder).where(
                AlgoOrder.mode == "draft", AlgoOrder.account == acct,
                AlgoOrder.symbol == sym, AlgoOrder.exchange == exch,
                AlgoOrder.transaction_type == side,
                AlgoOrder.quantity == int(data.quantity),
                AlgoOrder.created_at >= cutoff,
            ).order_by(AlgoOrder.id.desc()).limit(5)
            for r in (await s.execute(q)).scalars().all():
                rp = float(r.initial_price) if r.initial_price is not None else None
                if rp == price:
                    logger.info("[DRAFT] duplicate create inside %ss returns draft #%s",
                                DRAFT_WINDOW_S, r.id)
                    return DraftOrderCreateResponse(id=r.id)
            row = AlgoOrder(
                account=acct, symbol=sym, exchange=exch, transaction_type=side,
                quantity=int(data.quantity), initial_price=price,
                status="OPEN", engine="manual", mode="draft",
                detail=f"[DRAFT] {side} {int(data.quantity)} {sym}",
            )
            s.add(row)
            await s.commit()
            return DraftOrderCreateResponse(id=row.id)

    fp = ("draft", sym, side, exch, int(data.quantity), price, acct)
    return await run_once(client_key(request), fp, _create)
