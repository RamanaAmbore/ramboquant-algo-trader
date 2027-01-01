"""#56 G8: past-session OPEN rows are settled by a targeted status read while
every segment is closed; unreadable or still-live ones alert once."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import backend.api.algo.order_tail_sweep as ts


@pytest.fixture(autouse=True)
def _clean():
    ts._LAST_CHECK.clear(); ts._ALERTED.clear()
    yield
    ts._LAST_CHECK.clear(); ts._ALERTED.clear()


def _row(i=1):
    return SimpleNamespace(id=i, account="A", symbol="S", exchange="NFO", status="OPEN",
                           transaction_type="BUY", quantity=10, broker_order_id=f"B{i}",
                           created_at=datetime(2026, 1, 1, tzinfo=timezone.utc))


async def _sweep(rows, status, recon=None):
    recon = recon or AsyncMock(return_value=object())
    alert = MagicMock()
    with patch.object(ts, "_stale_rows", AsyncMock(return_value=rows)), \
         patch("backend.api.algo.chase._run", AsyncMock(
             side_effect=status if isinstance(status, Exception) else None,
             return_value=None if isinstance(status, Exception) else status)), \
         patch("backend.api.algo.order_poll.reconcile_row_and_followup", recon), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert", alert):
        n = await ts.tail_sweep_once()
    return n, recon, alert


@pytest.mark.asyncio
async def test_cancelled_at_broker_is_settled_through_reconcile():
    n, recon, alert = await _sweep([_row()], {"status": "CANCELLED", "filled_quantity": 4,
                                              "average_price": 9.5})
    assert n == 1 and not alert.called
    snap = recon.await_args.args[1]["B1"]
    assert snap["status"] == "CANCELLED" and snap["filled_quantity"] == 4
    assert recon.await_args.kwargs["source"] == "tail-sweep"


@pytest.mark.asyncio
async def test_unreadable_status_alerts_once_and_rechecks_only_after_an_hour():
    n, _, alert = await _sweep([_row()], RuntimeError("boom"))
    assert n == 0 and alert.call_count == 1
    n, _, alert = await _sweep([_row()], RuntimeError("boom"))
    assert alert.call_count == 0  # inside the recheck window, and already alerted


@pytest.mark.asyncio
async def test_still_live_at_broker_alerts_once():
    n, _, alert = await _sweep([_row()], {"status": "OPEN"}, recon=AsyncMock(return_value=None))
    assert n == 0 and alert.call_count == 1


@pytest.mark.asyncio
async def test_query_failure_is_swallowed():
    with patch.object(ts, "_stale_rows", AsyncMock(side_effect=RuntimeError("db"))):
        assert await ts.tail_sweep_once() == 0
