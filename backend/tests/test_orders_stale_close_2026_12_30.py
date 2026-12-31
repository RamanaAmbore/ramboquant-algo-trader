"""A close sent again for a filled leg is refused; a fill announces itself."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.routes import orders, orders_basket as ob, orders_close_guard as guard, orders_place as op
from backend.api.schemas import BasketGroup, BasketLeg, BasketOrderRequest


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


# ── #191: the basket route refuses the same stale close the ticket does ──────

async def _basket(nets, legs, eff_mode="live"):
    """Run `legs` through POST /basket. `nets` is what the refreshed position
    read returns per call; the cached verify read always says the close is backed."""
    broker = MagicMock()
    broker.place_order = MagicMock(return_value="OID1")
    broker.translate_qty = MagicMock(side_effect=lambda e, q, ls: q)
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.add = MagicMock(side_effect=lambda o: setattr(o, "id", 1))
    preflight = AsyncMock(return_value={"ok": True, "blocked": []})
    chase = AsyncMock(return_value="OID1")
    data = BasketOrderRequest(mode=eff_mode, groups=[BasketGroup(account="ZG0000", legs=legs)])
    req = MagicMock()
    req.state = SimpleNamespace(is_demo=False)
    with patch.object(ob, "_broker_for", return_value=broker), \
         patch.object(ob, "_start_live_chase", chase), \
         patch.object(ob, "_ticket_seed_broker_order_id", AsyncMock()), \
         patch.object(ob, "_verify_close_intent", AsyncMock(return_value=True)), \
         patch.object(ob, "confirm_basket", AsyncMock()), \
         patch.object(ob, "_bk_validate_strategy_scope", AsyncMock()), \
         patch.object(ob, "_bk_validate_account_scope", AsyncMock()), \
         patch.object(ob, "_bk_resolve_effective_mode", return_value=eff_mode), \
         patch.object(op, "_fetch_net_position_qty", AsyncMock(side_effect=nets)), \
         patch("backend.brokers.registry._loaded_accounts", return_value=["ZG0000"]), \
         patch("backend.brokers.adapters.kite.get_lot_size", AsyncMock(return_value=10)), \
         patch("backend.brokers.adapters.kite.instrument_listing_status", AsyncMock(return_value="listed")), \
         patch("backend.api.algo.actions.run_preflight", preflight), \
         patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=True), \
         patch("backend.api.algo.agent_engine._prewarm_special_sessions_for_exchange", AsyncMock()), \
         patch("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=False)), \
         patch("backend.api.database.async_session", return_value=session):
        out = await ob.basket_order_handler(data, req)
    return out.groups[0].results, SimpleNamespace(
        broker=broker.place_order, chase=chase, preflight=preflight, rows=session.add)


def _leg(sym="SYM", intent="close"):
    return BasketLeg(tradingsymbol=sym, exchange="MCX", transaction_type="BUY", quantity=1,
                     order_type="LIMIT", price=1.0, intent=intent, chase=True)


@pytest.mark.asyncio
async def test_basket_refuses_a_stale_close_the_cached_position_still_backs():
    results, calls = await _basket([0.0], [_leg()])
    assert results[0].status == "error" and "Nothing was placed" in results[0].error
    for name in ("broker", "chase", "preflight", "rows"):
        getattr(calls, name).assert_not_called()


@pytest.mark.asyncio
async def test_basket_stale_leg_keeps_the_result_of_the_leg_placed_before_it():
    results, calls = await _basket([-10.0, 0.0], [_leg("AAA"), _leg("BBB")])
    assert [r.status for r in results] == ["OPEN", "error"]
    assert calls.chase.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("net,intent", [(-10.0, "close"), (None, "close"), (0.0, None)])
async def test_basket_backed_unreadable_and_opening_legs_still_place(net, intent):
    results, calls = await _basket([net], [_leg(intent=intent)])
    assert results[0].status == "OPEN", results[0].error
    assert calls.chase.await_count == 1


@pytest.mark.asyncio
async def test_a_flat_broker_row_reads_as_zero_and_refuses_the_close():
    """The real lookup: a position closed today stays as a zero-quantity row."""
    import pandas as pd
    frame = pd.DataFrame([{"tradingsymbol": "SYM", "quantity": 0, "account": "ZG0000",
                           "exchange": "MCX", "product": "NRML"}])
    with patch("backend.brokers.broker_apis.fetch_positions", return_value=[frame]):
        with pytest.raises(HTTPException) as e:
            await guard.refuse_stale_close(_data(), "ZG0000", "SYM", "BUY", 70)
    assert e.value.status_code == 409
