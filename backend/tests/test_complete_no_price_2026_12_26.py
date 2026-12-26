"""#56: a Kite COMPLETE postback with no price falls back to broker truth /
trade_fills average (marked estimated) and runs the fill side effects; 0 is never booked."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from backend.api.routes import orders_postback as pb
from backend.api.routes.orders_fill_price import EST_FILL_MARKER, estimate_missing_fill_price


def _row(**kw):
    base = dict(id=7, status="OPEN", fill_price=None, filled_at=None, detail=None,
                created_at=None, quantity=50, filled_quantity=0, broker_order_id="B1")
    base.update(kw)
    return SimpleNamespace(**base)


def test_characterise_old_behaviour_priceless_complete_is_filled_but_not_reported():
    r = _row()
    assert pb._pb_apply_status_to_row(r, new_status="FILLED", price=0) is False
    assert r.status == "FILLED" and r.fill_price is None and r.filled_quantity == 50


def test_estimate_from_broker_truth():
    r = _row(status="FILLED")
    truth = SimpleNamespace(available=True, average_price=101.25)
    with patch("backend.api.routes.orders_helpers.get_broker_order_truth", AsyncMock(return_value=truth)):
        assert asyncio.run(estimate_missing_fill_price(MagicMock(), r)) is True
    assert r.fill_price == 101.25 and EST_FILL_MARKER in r.detail and r.filled_at


def test_estimate_falls_back_to_trade_fills_vwap():
    r = _row(status="FILLED")
    truth = SimpleNamespace(available=False, average_price=None)
    with patch("backend.api.routes.orders_helpers.get_broker_order_truth", AsyncMock(return_value=truth)), \
         patch("backend.api.routes.orders_fill_price._trade_fills_vwap", AsyncMock(return_value=99.5)):
        assert asyncio.run(estimate_missing_fill_price(MagicMock(), r)) is True
    assert r.fill_price == 99.5


def test_never_books_zero_when_nothing_found():
    r = _row(status="FILLED")
    truth = SimpleNamespace(available=False, average_price=None)
    with patch("backend.api.routes.orders_helpers.get_broker_order_truth", AsyncMock(return_value=truth)), \
         patch("backend.api.routes.orders_fill_price._trade_fills_vwap", AsyncMock(return_value=None)):
        assert asyncio.run(estimate_missing_fill_price(MagicMock(), r)) is False
    assert not r.fill_price and r.detail is None


def test_kite_postback_priceless_complete_runs_ledger_and_hook():
    r = _row()
    sess = MagicMock()
    res = MagicMock(); res.scalars.return_value.all.return_value = [r]
    sess.execute = AsyncMock(return_value=res)
    sess.commit = AsyncMock()

    @asynccontextmanager
    async def _ctx():
        yield sess

    led = AsyncMock()
    hook = MagicMock()
    est = AsyncMock(side_effect=lambda s, rows: rows)
    with patch("backend.api.database.async_session", _ctx), \
         patch.object(pb, "_pb_write_ledger_fills", led), \
         patch.object(pb, "_pb_write_timeline_events", AsyncMock()), \
         patch.object(pb, "_pb_dispatch_take_profit_and_template", hook), \
         patch.object(pb, "_pb_schedule_followup_verify", MagicMock()), \
         patch("backend.api.routes.orders_fill_price.estimate_priceless_fills", est):
        asyncio.run(pb._pb_event_kite(order_id="B1", tradingsymbol="X", txn="BUY", qty=50,
                                      price=0, status="COMPLETE", status_msg="", account="A"))
    assert led.call_args.args[1] == [r]
    hook.assert_called_once_with([r])
