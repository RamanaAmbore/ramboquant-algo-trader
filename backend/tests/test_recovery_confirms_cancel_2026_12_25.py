"""#56 G3: restart recovery trusts a cancel only after the order is confirmed
gone by the same multi-read confirm the chase uses, even when the cancel call
returned normally; otherwise it skips the restart (no duplicate order)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo.chase import ChaseConfig
from backend.api.background_tasks.order_tasks import _recover_query_and_cancel_resting

@pytest.fixture(autouse=True)
def _fresh_alerts():
    """Recovery alerts once per row id for the life of the process (#212)."""
    from backend.api.algo.chase_recovery_guard import _ALERTED
    _ALERTED.clear()


ROW = SimpleNamespace(id=1, account="A1", symbol="S", exchange="NFO",
                      transaction_type="BUY", quantity=50, filled_quantity=0,
                      broker_order_id="B1", agent_id=None)


def _st(state):
    return {"status": state, "quantity": 50, "filled_quantity": 0, "average_price": 0.0}


async def _run(states):
    seq = iter(states)
    with patch("backend.api.algo.chase._order_status",
               side_effect=lambda a, o: _st(next(seq))), \
         patch("backend.api.algo.chase._cancel_order", return_value=None), \
         patch("backend.api.background_tasks.order_tasks.asyncio.sleep", AsyncMock()), \
         patch("backend.shared.helpers.alert_utils.send_order_failure_alert") as alert:
        out = await _recover_query_and_cancel_resting(
            ROW, ChaseConfig(exchange="NFO"), "B1")
    return out, alert


@pytest.mark.asyncio
async def test_cancel_returned_but_order_still_resting_skips_restart():
    out, alert = await _run(["OPEN"] * 6)
    assert out is None
    alert.assert_called_once()


@pytest.mark.asyncio
async def test_order_gone_on_a_later_confirm_read_proceeds():
    out, alert = await _run(["OPEN", "OPEN", "CANCELLED"])
    assert out["status"] == "CANCELLED"
    alert.assert_not_called()


@pytest.mark.asyncio
async def test_already_gone_needs_no_cancel():
    out, _ = await _run(["COMPLETE"])
    assert out["status"] == "COMPLETE"
