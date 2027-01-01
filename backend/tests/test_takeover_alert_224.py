"""A takeover that stops part-way says what it had already cancelled (#224)."""
from unittest.mock import patch

import pytest

from backend.api.algo import chase
from backend.tests.test_takeover_and_replace_224_227 import (  # noqa: F401
    _claim, _row, broker, db,
)

pytestmark = pytest.mark.asyncio


async def test_second_cancel_unconfirmed_names_the_first(db, broker):
    first = await _row(db)
    second = await _row(db, broker_order_id="TP2")
    broker.add("TP1")
    broker.add("TP2")

    def cancel(account, order_id, *a, **k):
        if order_id == "TP1":
            broker.orders[order_id]["status"] = "CANCELLED"
    with patch.object(chase, "_cancel_order", cancel):
        assert await _claim() is False
    reason = broker.alert.await_args.args[-1]
    assert f"already cancelled: profit-booking order #{first.id} (TP1)" in reason
    assert f"#{second.id} (TP2) may also have been cancelled" in reason


async def test_unreadable_position_afterwards_names_what_was_cancelled(db, broker):
    row = await _row(db)
    broker.add("TP1")

    def cancel(account, order_id, *a, **k):
        broker.orders[order_id]["status"] = "CANCELLED"
        broker.net = None
    with patch.object(chase, "_cancel_order", cancel):
        assert await _claim() is False
    assert f"already cancelled: profit-booking order #{row.id} (TP1)" in broker.alert.await_args.args[-1]
