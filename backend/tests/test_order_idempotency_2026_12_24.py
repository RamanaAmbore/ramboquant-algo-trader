"""GAP-23 / GAP-75 / GAP-68: ticket client-key idempotency and draft dedup."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes import order_idempotency as oi
from backend.tests.test_orders_drafts import sqlite_session_factory  # noqa: F401  (fixture)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _clean():
    oi._done.clear()
    oi._inflight.clear()
    yield
    oi._done.clear()
    oi._inflight.clear()


def _req(key=None):
    r = MagicMock()
    r.headers = {oi.HEADER: key} if key else {}
    return r


def test_client_key_validation():
    assert oi.client_key(_req()) is None
    assert oi.client_key(MagicMock()) is None  # in-process caller (MCP): no real header
    assert oi.client_key(_req("abcdefgh-1234")) == "abcdefgh-1234"
    with pytest.raises(HTTPException) as e:
        oi.client_key(_req("bad key!"))
    assert e.value.status_code == 400


async def test_no_key_runs_every_time():
    calls = []

    async def f():
        calls.append(1)
        return len(calls)
    assert await oi.run_once(None, ("a",), f) == 1
    assert await oi.run_once(None, ("a",), f) == 2


async def test_concurrent_double_click_places_once():
    calls = []

    async def f():
        calls.append(1)
        await asyncio.sleep(0.05)
        return "ORDER-1"
    r = await asyncio.gather(*[oi.run_once("key-12345678", ("x",), f) for _ in range(3)])
    assert r == ["ORDER-1"] * 3
    assert len(calls) == 1


async def test_replay_after_success_served_from_cache():
    f = AsyncMock(return_value="R")
    assert await oi.run_once("key-12345678", ("x",), f) == "R"
    assert await oi.run_once("key-12345678", ("x",), f) == "R"
    assert f.await_count == 1


async def test_same_key_different_payload_is_409():
    f = AsyncMock(return_value="R")
    await oi.run_once("key-12345678", ("x",), f)
    with pytest.raises(HTTPException) as e:
        await oi.run_once("key-12345678", ("y",), f)
    assert e.value.status_code == 409


async def test_failure_frees_the_key_for_a_deliberate_retry():
    f = AsyncMock(side_effect=[HTTPException(status_code=503, detail="x"), "OK"])
    with pytest.raises(HTTPException):
        await oi.run_once("key-12345678", ("x",), f)
    assert await oi.run_once("key-12345678", ("x",), f) == "OK"


async def test_concurrent_duplicate_sees_first_failure():
    async def f():
        await asyncio.sleep(0.02)
        raise HTTPException(status_code=422, detail="blocked")
    res = await asyncio.gather(
        oi.run_once("key-12345678", ("x",), f),
        oi.run_once("key-12345678", ("x",), f),
        return_exceptions=True,
    )
    assert all(isinstance(x, HTTPException) and x.status_code == 422 for x in res)


async def test_ticket_once_wires_header_to_handler():
    data = MagicMock(mode="live", side="buy", tradingsymbol="x", exchange="NFO",
                     quantity=1, price=1.0, account="A", order_type="LIMIT", product="NRML")
    h = AsyncMock(return_value="RESP")
    req = _req("key-abcdefgh")
    assert await oi.ticket_once(data, req, h) == "RESP"
    assert await oi.ticket_once(data, req, h) == "RESP"
    assert h.await_count == 1


async def test_ticket_controller_double_post_places_once():
    from backend.api.routes.orders import OrdersController
    data = MagicMock(mode="paper", side="BUY", tradingsymbol="NIFTYX", exchange="NFO",
                     quantity=1, price=None, account="ZG0790", order_type="LIMIT", product="NRML")
    h = AsyncMock(return_value="RESP")
    req = _req("route-key-0001")
    fn = OrdersController.ticket_order.fn
    with patch("backend.api.routes.orders_place.ticket_order_handler", new=h):
        r1 = await fn(OrdersController(owner=None), data, req)
        r2 = await fn(OrdersController(owner=None), data, req)
    assert r1 == r2 == "RESP"
    assert h.await_count == 1


async def _post_draft(client, factory, key=None, qty=50):
    hd = {"Authorization": "Bearer test"}
    if key:
        hd[oi.HEADER] = key
    with patch("backend.api.database.async_session", factory):
        return await client.post(
            "/api/orders/drafts", headers=hd,
            json={"symbol": "NIFTYFUT", "transaction_type": "BUY", "quantity": qty,
                  "exchange": "NFO", "price": 10.5})


async def _count(factory):
    from sqlalchemy import select, func
    from backend.api.models import AlgoOrder
    async with factory() as s:
        return (await s.execute(select(func.count()).select_from(AlgoOrder)
                                .where(AlgoOrder.mode == "draft"))).scalar_one()


async def test_draft_double_click_without_key_makes_one_row(async_client, sqlite_session_factory):
    a = await _post_draft(async_client, sqlite_session_factory)
    b = await _post_draft(async_client, sqlite_session_factory)
    assert a.json()["id"] == b.json()["id"]
    assert await _count(sqlite_session_factory) == 1


async def test_draft_different_quantity_is_a_new_row(async_client, sqlite_session_factory):
    await _post_draft(async_client, sqlite_session_factory)
    await _post_draft(async_client, sqlite_session_factory, qty=75)
    assert await _count(sqlite_session_factory) == 2


async def test_draft_with_key_replays(async_client, sqlite_session_factory):
    a = await _post_draft(async_client, sqlite_session_factory, key="draft-key-0001")
    b = await _post_draft(async_client, sqlite_session_factory, key="draft-key-0001")
    assert a.json()["id"] == b.json()["id"]
