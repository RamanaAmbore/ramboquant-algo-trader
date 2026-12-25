"""#56 G5: a chase-written FILLED sets filled_quantity, and the kill path that
resolves a CANCEL_FAILED row to FILLED goes through the shared truth writer
(price, time, quantity, ledger) instead of writing only the status."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.tests.test_kill_chase_lifecycle_fix import (
    _live_row, _make_session_ctx, _run_kill_chase)
import backend.api.algo.chase as chase


def test_chase_filled_writes_filled_quantity_from_row_quantity():
    row = SimpleNamespace(status="OPEN", quantity=150, filled_quantity=None,
                          detail="", attempts=0)
    chase._chase_apply_terminal_mutation(row, "FILLED", 2, 101.5, None)
    assert row.filled_quantity == 150
    assert row.fill_price == 101.5


def test_chase_filled_keeps_a_larger_recorded_fill():
    row = SimpleNamespace(status="OPEN", quantity=150, filled_quantity=150,
                          detail="", attempts=0)
    chase._chase_apply_terminal_mutation(row, "FILLED", 1, 10.0, None)
    assert row.filled_quantity == 150


def test_non_filled_terminal_leaves_filled_quantity_alone():
    row = SimpleNamespace(status="OPEN", quantity=150, filled_quantity=40,
                          detail="", attempts=0)
    chase._chase_apply_terminal_mutation(row, "UNFILLED", 3, None, None)
    assert row.filled_quantity == 40


@pytest.mark.asyncio
async def test_kill_resolving_cancel_failed_to_filled_uses_the_truth_writer():
    row = _live_row(status="CANCEL_FAILED", broker_order_id="FILLED_ID")
    ctx, _ = _make_session_ctx(row)
    truth = MagicMock(available=True, algo_status="FILLED")
    apply = AsyncMock(return_value=True)
    with patch("backend.api.routes.orders_helpers.get_broker_order_truth",
               new=AsyncMock(return_value=truth)), \
         patch("backend.api.routes.orders_helpers.apply_order_truth", new=apply):
        result = await _run_kill_chase(row.id, ctx)
    apply.assert_awaited_once_with(row.id, truth)
    assert result["ok"] is False and result["status"] == "FILLED"
    assert row.status == "CANCEL_FAILED"  # written by apply_order_truth, not here


@pytest.mark.asyncio
async def test_kill_resolving_cancel_failed_to_cancelled_still_writes_directly():
    row = _live_row(status="CANCEL_FAILED", broker_order_id="GONE_ID")
    ctx, _ = _make_session_ctx(row)
    truth = MagicMock(available=True, algo_status="CANCELLED")
    apply = AsyncMock()
    with patch("backend.api.routes.orders_helpers.get_broker_order_truth",
               new=AsyncMock(return_value=truth)), \
         patch("backend.api.routes.orders_helpers.apply_order_truth", new=apply):
        result = await _run_kill_chase(row.id, ctx)
    apply.assert_not_awaited()
    assert result["status"] == "CANCELLED" and row.status == "CANCELLED"
