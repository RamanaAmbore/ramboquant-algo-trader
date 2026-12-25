"""#56 G12: a successful modify updates the AlgoOrder row's quantity and limit."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.routes.orders_modify_sync import sync_row_after_modify


def _session(row):
    res = MagicMock()
    res.scalars.return_value.first.return_value = row
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=res)
    s.commit = AsyncMock()
    return s


def _row(**kw):
    d = dict(id=3, status="OPEN", quantity=100, filled_quantity=0, current_limit=10.0, detail="")
    d.update(kw)
    return SimpleNamespace(**d)


async def _sync(row, **kw):
    with patch("backend.api.database.async_session", return_value=_session(row)), \
         patch("backend.api.algo.chase.is_chase_active", return_value=kw.pop("active", False)):
        return await sync_row_after_modify("B1", **kw)


@pytest.mark.asyncio
async def test_quantity_and_price_land_on_the_row():
    r = _row()
    assert await _sync(r, quantity=150, price=12.5) is True
    assert r.quantity == 150 and r.current_limit == 12.5


@pytest.mark.asyncio
async def test_quantity_not_below_what_already_filled():
    r = _row(filled_quantity=60)
    await _sync(r, quantity=40)
    assert r.quantity == 100


@pytest.mark.asyncio
async def test_final_or_missing_row_untouched():
    r = _row(status="FILLED")
    assert await _sync(r, quantity=150) is False and r.quantity == 100
    with patch("backend.api.database.async_session", return_value=_session(None)):
        assert await sync_row_after_modify("B1", quantity=5) is False


@pytest.mark.asyncio
async def test_chased_row_is_noted():
    r = _row()
    await _sync(r, quantity=120, active=True)
    assert "modified while chasing" in r.detail


@pytest.mark.asyncio
async def test_nothing_to_sync_and_failures_never_raise():
    assert await sync_row_after_modify("B1") is False
    with patch("backend.api.database.async_session", side_effect=RuntimeError("db")):
        assert await sync_row_after_modify("B1", quantity=5) is False


@pytest.mark.asyncio
async def test_modify_route_syncs_the_row_after_the_broker_accepts():
    from litestar import Request
    from backend.api.routes.orders import OrdersController, ModifyOrderRequest
    broker = MagicMock()
    req = MagicMock(spec=Request)
    req.state = SimpleNamespace(is_demo=False)
    sync = AsyncMock(return_value=True)
    data = ModifyOrderRequest(account="A", price=11.0)
    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders._refuse_broker_mutation_on_dev"), \
         patch("backend.api.routes.orders._broker_for", return_value=broker), \
         patch("backend.api.routes.orders.invalidate"), \
         patch("backend.api.routes.orders_modify_sync.sync_row_after_modify", sync):
        await OrdersController.modify_order.fn(OrdersController.__new__(OrdersController), "B1", data, req)
    sync.assert_awaited_once_with("B1", quantity=None, price=11.0)
