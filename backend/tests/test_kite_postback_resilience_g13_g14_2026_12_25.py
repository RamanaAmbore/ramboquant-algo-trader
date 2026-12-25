"""#56 G13/G14: a Kite postback is not lost when verification transport or the
DB write fails (a follow-up truth check is scheduled), and the WS fan-out waits
for the DB write so a poll after the push sees the new status."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.routes import orders_postback as pb


def _req(body):
    r = MagicMock()
    r.json = AsyncMock(return_value=body)
    return r


BODY = {"order_id": "K1", "order_timestamp": "t", "checksum": "c", "user_id": "AB1234",
        "status": "COMPLETE", "tradingsymbol": "S", "transaction_type": "BUY", "quantity": 5,
        "average_price": 10}


@pytest.mark.asyncio
async def test_verification_transport_failure_schedules_the_followup_check():
    fu = MagicMock()
    with patch.object(pb, "_pb_verify_signature", AsyncMock(side_effect=RuntimeError("uds down"))), \
         patch.object(pb, "_pb_schedule_followup_verify", fu):
        out = await pb.kite_postback_handler(_req(BODY))
    assert out["status"] == "error"
    fu.assert_called_once_with("K1")


@pytest.mark.asyncio
async def test_db_write_failure_schedules_the_followup_check():
    fu = MagicMock()
    with patch("backend.api.database.async_session", side_effect=RuntimeError("db")), \
         patch.object(pb, "_pb_schedule_followup_verify", fu):
        await pb._pb_event_kite(order_id="K1", tradingsymbol="S", txn="BUY", qty=5,
                                price=10, status="COMPLETE", status_msg="", account="AB1234")
    fu.assert_called_once_with("K1")


@pytest.mark.asyncio
async def test_fanout_runs_after_the_db_write_finishes():
    order = []

    async def _write(**k):
        import asyncio
        await asyncio.sleep(0.05)
        order.append("db")

    def _fan(**k):
        order.append("fanout")

    with patch.object(pb, "_pb_verify_signature", AsyncMock(return_value=True)), \
         patch.object(pb, "_pb_write_audit"), \
         patch.object(pb, "_pb_event_kite", _write), \
         patch("backend.api.routes.orders._postback_broadcast_fanout", _fan), \
         patch("backend.api.background.kick_performance"):
        await pb.kite_postback_handler(_req({**BODY, "status": "CANCELLED"}))
    assert order == ["db", "fanout"]
