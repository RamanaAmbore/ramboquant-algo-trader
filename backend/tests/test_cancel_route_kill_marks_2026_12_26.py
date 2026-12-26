"""#56: DELETE /orders/{id}: a failed broker cancel marks nothing killed; a
successful one marks both the broker id and the algo-order id so a chase that
already replaced the id stops too."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.algo.chase import is_killed, is_order_killed

pytestmark = pytest.mark.asyncio


def _req():
    return SimpleNamespace(state=SimpleNamespace(is_demo=False))


def _session(row):
    res = MagicMock(); res.scalar_one_or_none = MagicMock(return_value=row)
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s); s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=res)
    return s


async def _call(broker, row, order_id):
    from backend.api.routes.orders import OrdersController
    with patch("backend.api.routes.orders.is_admin_request", return_value=True), \
         patch("backend.api.routes.orders._broker_for", return_value=broker), \
         patch("backend.api.routes.orders.invalidate"), \
         patch("backend.api.database.async_session", return_value=_session(row)):
        return await OrdersController.cancel_order.fn(
            OrdersController(owner=None), order_id=order_id, request=_req(),
            account="ZG0790", variety="regular")


async def test_failed_cancel_marks_nothing_killed():
    broker = MagicMock(); broker.cancel_order = MagicMock(side_effect=RuntimeError("broker down"))
    row = SimpleNamespace(id=880011, exchange="NFO")
    with pytest.raises(HTTPException) as ei:
        await _call(broker, row, "KILLFAIL0001")
    assert ei.value.status_code == 400
    assert is_killed("KILLFAIL0001") is False
    assert is_order_killed(880011) is False


async def test_successful_cancel_marks_broker_id_and_algo_order_id():
    broker = MagicMock(); broker.cancel_order = MagicMock()
    row = SimpleNamespace(id=880012, exchange="NFO")
    resp = await _call(broker, row, "KILLOK0001")
    assert resp.order_id == "KILLOK0001"
    assert is_killed("KILLOK0001") is True
    assert is_order_killed(880012) is True


async def test_exchange_lookup_reaches_the_broker_cancel():
    broker = MagicMock(); broker.cancel_order = MagicMock()
    await _call(broker, SimpleNamespace(id=880013, exchange="MCX"), "KILLEXCH0001")
    broker.cancel_order.assert_called_once_with("KILLEXCH0001", variety="regular", exchange="MCX")
