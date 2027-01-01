"""#56 G6: an order that part-filled and then ended CANCELLED/UNFILLED/REJECTED
reaches the row's filled_quantity and the lot ledger through the truth writer."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.api.routes.orders_helpers as oh
from backend.api.routes.orders_helpers import OrderTruth


def _session(row):
    res = MagicMock()
    res.scalar_one_or_none.return_value = row
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=res)
    s.commit = AsyncMock()
    s.begin_nested = MagicMock(return_value=nullcontext())
    return s


def _row(**kw):
    d = dict(id=9, status="OPEN", quantity=100, filled_quantity=0, fill_price=None,
             strategy_id=4, account="A", symbol="S", exchange="NFO",
             transaction_type="BUY", detail="")
    d.update(kw)
    return SimpleNamespace(**d)


@pytest.mark.asyncio
async def test_truth_carries_filled_quantity():
    t = await oh.get_broker_order_truth("X", broker_status_by_id={
        "X": {"status": "CANCELLED", "average_price": 50.0, "filled_quantity": 30}})
    assert t.filled_quantity == 30 and t.algo_status == "CANCELLED"


@pytest.mark.asyncio
@pytest.mark.parametrize("st", ["CANCELLED", "UNFILLED", "REJECTED"])
async def test_partial_fill_on_terminal_writes_quantity_and_ledger(st):
    row = _row()
    rec = AsyncMock()
    with patch("backend.api.database.async_session", return_value=_session(row)), \
         patch("backend.api.algo.lot_ledger.record_fill", rec):
        ok = await oh.apply_order_truth(9, OrderTruth(
            available=True, algo_status=st, average_price=50.0, filled_quantity=30))
    assert ok is True and row.status == st
    assert row.filled_quantity == 30 and row.fill_price == 50.0
    assert rec.await_args.kwargs["qty"] == 30
    assert rec.await_args.kwargs["fill_price"] == 50.0


@pytest.mark.asyncio
async def test_no_partial_fill_writes_no_ledger_and_keeps_larger_recorded_qty():
    rec = AsyncMock()
    row = _row()
    with patch("backend.api.database.async_session", return_value=_session(row)), \
         patch("backend.api.algo.lot_ledger.record_fill", rec):
        await oh.apply_order_truth(9, OrderTruth(available=True, algo_status="CANCELLED"))
    rec.assert_not_awaited()
    assert row.filled_quantity == 0
    row2 = _row(filled_quantity=60)
    with patch("backend.api.database.async_session", return_value=_session(row2)), \
         patch("backend.api.algo.lot_ledger.record_fill", rec):
        await oh.apply_order_truth(9, OrderTruth(
            available=True, algo_status="CANCELLED", average_price=5.0, filled_quantity=30))
    assert row2.filled_quantity == 60
