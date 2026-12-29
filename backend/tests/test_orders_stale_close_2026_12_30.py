"""A close sent again for a filled leg is refused; a fill announces itself."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.routes import orders, orders_close_guard as guard, orders_place as op


def _data(intent="close", mode="live", exchange="MCX"):
    return SimpleNamespace(intent=intent, mode=mode, exchange=exchange, product="NRML")


async def _guard(net, side="BUY", qty=70, data=None):
    with patch.object(op, "_fetch_net_position_qty", AsyncMock(return_value=net)) as read:
        await guard.refuse_stale_close(data or _data(), "ZG0000", "SYM", side, qty)
    return read


@pytest.mark.asyncio
@pytest.mark.parametrize("net,side", [(0.0, "BUY"), (-30.0, "BUY"), (40.0, "BUY"), (0.0, "SELL")])
async def test_close_the_position_no_longer_backs_is_refused(net, side):
    with pytest.raises(HTTPException) as e:
        await _guard(net, side)
    assert e.value.status_code == 409 and "Nothing was placed" in e.value.detail


@pytest.mark.asyncio
async def test_backed_close_unreadable_position_and_non_close_orders_pass():
    read = await _guard(-100.0)
    assert read.await_args.kwargs["force_refresh"] is True
    await _guard(None)                              # not read: the size cap decides
    await _guard(0.0, data=_data(intent=None))      # an opening order
    await _guard(0.0, data=_data(mode="paper"))
    await _guard(-10.0, side="SELL", data=_data(exchange="NSE"))   # part-sold holding


@pytest.mark.parametrize("mode,calls", [("live", 1), ("paper", 0)])
def test_live_chase_fill_announces_like_a_postback(mode, calls):
    row = SimpleNamespace(id=1, mode=mode, broker_order_id="B1", account="ZG0000", symbol="SYM",
                          transaction_type="BUY", filled_quantity=70, quantity=70,
                          fill_price=100.0, exchange="MCX")
    with patch.object(orders, "_postback_broadcast_fanout") as fan:
        guard.announce_fill(row)
    assert fan.call_count == calls
    if calls:
        kw = fan.call_args.kwargs
        assert (kw["status"], kw["qty"], kw["broker"]) == ("COMPLETE", 70, "chase")


def test_one_fill_event_per_order_when_chase_and_postback_both_report():
    guard._FILL_REPORTED.clear()
    with patch.object(orders, "broadcast") as send:
        for _ in range(2):
            orders._rco_broadcast_position_filled("ZG0000", "MCX", "SYM", "BUY", 70, 1.0, "B9")
    assert send.call_count == 1


@pytest.mark.asyncio
async def test_ticket_handler_refuses_a_stale_close_before_any_broker_call():
    data = SimpleNamespace(
        intent="close", mode="live", exchange="MCX", product="NRML", account="ZG0000",
        tradingsymbol="SYM", side="BUY", quantity=1, order_type="LIMIT", price=1.0,
        strategy_id=None)
    with patch.object(op, "_ticket_reject_non_live_on_prod"), \
         patch.object(op, "_ticket_validate_input", AsyncMock(return_value=("BUY", "SYM", 70, 10))), \
         patch.object(op, "_ticket_validate_account", return_value="ZG0000"), \
         patch.object(op, "_validate_trader_account_scope", AsyncMock()), \
         patch.object(op, "_fetch_net_position_qty", AsyncMock(return_value=0.0)), \
         patch("backend.brokers.registry.get_broker") as broker, \
         patch("backend.api.routes.orders_helpers.log_order_request"):
        with pytest.raises(HTTPException) as e:
            await op.ticket_order_handler(data, object())
    assert e.value.status_code == 409
    broker.assert_not_called()
