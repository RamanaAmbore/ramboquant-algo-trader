"""
Issue #24 - Draft mode creates a draft POSITION, never a broker order.

Backend contract pinned here (the browser half lives in
frontend/e2e/order_ticket_draft_issue24.spec.js):

  1. POST /api/orders/drafts works with every market segment CLOSED: the row
     is created (mode='draft', status='OPEN') and carries the price the client
     sent (the last LTP) - the route has no market-hours gate and never calls a
     broker (broker getters raise here, so any broker touch fails the test).
  2. A draft created with no price (cold symbol) is still created, price NULL
     (never a fabricated 0).
  3. No draft ever reaches chase: the expiry/agent-close in-flight check
     (`_exp_leg_in_flight_this_session`) ignores a draft row on the same leg,
     so a draft can never suppress a real close; a live OPEN row still blocks.
     (GET /chases/active exclusion is pinned in test_orders_drafts.py.)
"""
from __future__ import annotations

from unittest.mock import patch, MagicMock

import pytest

# Reuse the in-process SQLite AlgoOrder table fixture of the draft CRUD tests.
from backend.tests.test_orders_drafts import sqlite_session_factory  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _exp_leg_in_flight_this_session(account, symbol, exchange, side, product=None):
    """#224: these tests drive `position_busy` (side-free, keyed by product)."""
    from backend.api.algo.order_inflight import position_busy
    return await position_busy(account, exchange, symbol, product) is not None


def _boom(*_a, **_k):
    raise AssertionError("a draft must never touch the broker layer")


async def test_draft_created_with_market_closed_priced_at_last_ltp(async_client, sqlite_session_factory):  # noqa: F811
    with patch("backend.api.database.async_session", sqlite_session_factory), \
         patch("backend.api.helpers.snapshot_gate._any_segment_open", return_value=False), \
         patch("backend.brokers.connections.Connections.get_broker", new=_boom, create=True):
        resp = await async_client.post(
            "/api/orders/drafts",
            json={"symbol": "NIFTY26DEC24000CE", "transaction_type": "BUY",
                  "quantity": 50, "exchange": "NFO", "price": 123.45},
            headers={"Authorization": "Bearer test"},
        )
    assert resp.status_code in (200, 201), resp.text
    draft_id = resp.json()["id"]

    from backend.api.models import AlgoOrder
    from sqlalchemy import select
    async with sqlite_session_factory() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == draft_id))).scalar_one()
    assert row.mode == "draft" and row.status == "OPEN"
    assert float(row.initial_price) == pytest.approx(123.45)
    # No broker order, no chase bookkeeping.
    assert not row.broker_order_id
    assert row.next_attempt_at is None
    assert row.engine == "manual"


async def test_draft_without_price_is_created_with_null_price(async_client, sqlite_session_factory):  # noqa: F811
    with patch("backend.api.database.async_session", sqlite_session_factory), \
         patch("backend.api.helpers.snapshot_gate._any_segment_open", return_value=False):
        resp = await async_client.post(
            "/api/orders/drafts",
            json={"symbol": "GOLDM26DEC120000CE", "transaction_type": "SELL",
                  "quantity": 10, "exchange": "MCX"},
            headers={"Authorization": "Bearer test"},
        )
    assert resp.status_code in (200, 201), resp.text
    from backend.api.models import AlgoOrder
    from sqlalchemy import select
    async with sqlite_session_factory() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == resp.json()["id"]))).scalar_one()
    assert row.initial_price is None


async def _seed_leg(factory, mode, status="OPEN"):
    from backend.api.models import AlgoOrder
    async with factory() as s:
        s.add(AlgoOrder(
            account="ZG0790", symbol="NIFTY26DEC24000CE", exchange="NFO",
            transaction_type="BUY", quantity=50, status=status,
            engine="manual" if mode == "draft" else "live", mode=mode,
        ))
        await s.commit()


async def test_draft_never_counts_as_in_flight_order(sqlite_session_factory):  # noqa: F811
    await _seed_leg(sqlite_session_factory, "draft")
    with patch("backend.api.database.async_session", sqlite_session_factory):
        in_flight = await _exp_leg_in_flight_this_session(
            "ZG0790", "NIFTY26DEC24000CE", "NFO", "BUY")
    assert in_flight is False, "a draft must not suppress an expiry/agent close"


async def test_live_open_row_still_counts_as_in_flight(sqlite_session_factory):  # noqa: F811
    await _seed_leg(sqlite_session_factory, "live")
    with patch("backend.api.database.async_session", sqlite_session_factory):
        in_flight = await _exp_leg_in_flight_this_session(
            "ZG0790", "NIFTY26DEC24000CE", "NFO", "BUY")
    assert in_flight is True
