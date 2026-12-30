"""#112 (a): a HELD expiry close whose position was partly reduced by hand is
cut to the live net and released, in its second hold too.

Characterised first: #110 D5 cut the row in its first hold (`release_held_order`).
A close that was released, rejected twice on price and held again
(repeated-rejection hold) went through `release_repeated_rejection_hold`,
whose position check refused "remaining 10, net 4" on every sweep. The row
stayed HELD, counted as in flight, and cycle 2 could not supersede it (it
carries a broker order id), so the leg was never staged again.
"""
import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_stale_hold as sh, order_release
from backend.api.algo.expiry_close_resume import EXPIRY_HOLD_REASON, staging_detail

SYM = "GOLDM26DEC130000CE"
CLOSE = datetime(2026, 12, 29, 23, 55, tzinfo=ZoneInfo("Asia/Kolkata"))
EXPIRY_DETAIL = staging_detail(EXPIRY_HOLD_REASON, "CHASE_HIGH") + " · released by auto-release"


def _row(qty=10, filled=0, side="SELL", detail=EXPIRY_DETAIL):
    return SimpleNamespace(
        id=21, status="HELD", account="ZG0790", symbol=SYM, exchange="MCX", product="NRML",
        transaction_type=side, quantity=qty, filled_quantity=filled, intent="close",
        detail=detail + " · price rejected twice", broker_order_id="B77", agent_id=7,
        created_at=CLOSE - timedelta(minutes=70),
        hold_json=json.dumps({"category": "agent_order", "price_policy": "CHASE_HIGH"}))


def _session(row):
    result = MagicMock()
    result.scalar_one_or_none.return_value = row
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=result)
    return s


async def _release(row, net, unreliable=False):
    """Run the real release with the broker book showing `net` contracts."""
    resumed, alerts = [], MagicMock()

    async def _resume(*args, **kwargs):
        resumed.append(args)
    with patch("backend.api.database.async_session", return_value=_session(row)), \
            patch("backend.brokers.broker_apis.fetch_positions", return_value=object()), \
            patch.object(order_release, "_positions_data_unreliable", return_value=unreliable), \
            patch.object(order_release, "_positions_net_rows_from_dfs", return_value=[
                {"tradingsymbol": SYM, "exchange": "MCX", "quantity": net}]), \
            patch.object(order_release, "_resume_chase_after_hold", _resume), \
            patch("backend.api.algo.order_events.write_event", AsyncMock()), \
            patch("backend.shared.helpers.alert_utils.send_order_failure_alert", alerts), \
            patch("backend.api.algo.chase._ch_mark_chase_active"):
        out = await order_release.release_repeated_rejection_hold(row.id, actor="auto-release")
        await asyncio.sleep(0)
    return out, resumed, alerts


@pytest.mark.asyncio
async def test_characterise_the_second_hold_position_check_refuses_a_smaller_position():
    with patch("backend.brokers.broker_apis.fetch_positions", return_value=object()), \
            patch.object(order_release, "_positions_data_unreliable", return_value=False), \
            patch.object(order_release, "_positions_net_rows_from_dfs", return_value=[
                {"tradingsymbol": SYM, "exchange": "MCX", "quantity": 4}]):
        ok, why, net = await order_release._verify_close_still_valid_with_net(
            "ZG0790", SYM, "MCX", "SELL", 10)
    assert ok is False and net == 4 and "no longer supports close" in why


@pytest.mark.asyncio
@pytest.mark.parametrize("side,qty,filled,net,new_qty", [
    ("SELL", 10, 0, 4, 4),        # sold 6 by hand
    ("BUY", 10, 0, -4, 4),        # bought back 6 by hand
    ("SELL", 10, 3, 4, 7),        # 3 already filled by the chase, 4 left in the book
])
async def test_partly_reduced_expiry_close_is_cut_to_the_net_and_released(side, qty, filled, net,
                                                                          new_qty):
    row = _row(qty=qty, filled=filled, side=side)
    out, resumed, alerts = await _release(row, net)
    assert out["ok"] is True and out["status"] == "OPEN"
    assert row.status == "OPEN" and row.hold_json is None and row.quantity == new_qty
    assert f"quantity cut {qty} to {new_qty}" in row.detail
    # the resumed chase gets the cut quantity and what was already filled
    assert resumed[0][5] == new_qty and resumed[0][8] == filled
    alerts.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("net,why", [(-4, "flipped"), (0, "flat")])
async def test_a_flipped_or_flat_position_is_still_refused(net, why):
    row = _row()
    out, resumed, alerts = await _release(row, net)
    assert out["ok"] is False and out["status"] == "HELD", why
    assert row.status == "HELD" and row.quantity == 10 and resumed == []
    alerts.assert_called_once()


@pytest.mark.asyncio
async def test_stale_position_data_never_cuts_the_row():
    row = _row()
    out, resumed, _alerts = await _release(row, 4, unreliable=True)
    assert out["ok"] is False and row.status == "HELD" and row.quantity == 10 and resumed == []


@pytest.mark.asyncio
async def test_a_close_that_is_not_an_expiry_close_is_still_refused():
    row = _row(detail="Pending: agent close")
    out, resumed, alerts = await _release(row, 4)
    assert out["ok"] is False and row.status == "HELD" and row.quantity == 10 and resumed == []
    alerts.assert_called_once()


@pytest.mark.asyncio
async def test_a_position_that_still_covers_the_row_is_released_uncut():
    row = _row()
    out, resumed, _alerts = await _release(row, 12)
    assert out["ok"] is True and row.quantity == 10 and resumed[0][5] == 10
    assert "quantity cut" not in row.detail


def test_a_placed_held_row_is_only_cancelled_on_its_verified_order_id():
    """Why the release still has to shrink it: cycle 2 cancels a placed row only
    when its broker order is confirmed dead (#181), and `_system_cancel` matches
    that exact order id (empty by default: never placed)."""
    import inspect
    src = inspect.getsource(sh._system_cancel)
    assert 'broker_id: str = ""' in src
    assert 'coalesce(AlgoOrder.broker_order_id, "") == broker_id' in src
