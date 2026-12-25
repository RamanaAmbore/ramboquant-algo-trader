"""#56 G9: a late postback for an order the chase superseded is not an orphan,
a fuzzy re-bind or a follow-up verify."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.routes import orders_postback as pb
from backend.api.routes.orders_postback_superseded import is_superseded_order_id


def _sess(first_result):
    res = MagicMock()
    res.first.return_value = first_result
    res.scalars.return_value.all.return_value = []
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=res)
    s.commit = AsyncMock()
    return s


@pytest.mark.asyncio
async def test_detects_a_superseded_id():
    assert await is_superseded_order_id(_sess((12,)), "OLD1") is True
    assert await is_superseded_order_id(_sess(None), "OLD1") is False
    assert await is_superseded_order_id(_sess((12,)), "") is False


@pytest.mark.asyncio
async def test_dhan_groww_path_creates_no_orphan_for_a_superseded_id():
    orphan, fb = AsyncMock(), AsyncMock()
    with patch("backend.api.database.async_session", return_value=_sess((12,))), \
         patch.object(pb, "_create_postback_orphan_row", orphan), \
         patch.object(pb, "_pb_fallback_lookup_row", fb):
        out = await pb._sync_algo_order_rows(
            broker_id="dhan", order_id="OLD1", status="CANCELLED", account="A",
            symbol="S", txn="BUY", qty=5, price=0, status_message="")
    assert out == []
    orphan.assert_not_awaited()
    fb.assert_not_awaited()


@pytest.mark.asyncio
async def test_kite_path_skips_fallback_and_followup_for_a_superseded_id():
    fb, fu = AsyncMock(), MagicMock()
    with patch("backend.api.database.async_session", return_value=_sess((12,))), \
         patch.object(pb, "_pb_fallback_lookup_row", fb), \
         patch.object(pb, "_pb_schedule_followup_verify", fu):
        await pb._pb_event_kite(
            order_id="OLD1", tradingsymbol="S", txn="BUY", qty=5, price=0,
            status="CANCELLED", status_msg="", account="A")
    fb.assert_not_awaited()
    fu.assert_not_called()
