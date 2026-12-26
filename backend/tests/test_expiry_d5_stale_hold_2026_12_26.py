"""#110 D5: a stale HELD expiry close never blocks the leg.

Characterised first: a HELD row for 4 with the position down to 2 was refused
by the release position check on every sweep, stayed HELD, and (being in
flight) stopped cycle 2 from staging the leg.
"""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_cycles as ec, expiry_stale_hold as sh, order_release
from backend.api.algo.expiry_close_resume import EXPIRY_HOLD_REASON, staging_detail
from backend.api.algo.expiry_operator_cancel import OPERATOR_CANCEL_MARK, is_operator_cancelled_hold

IST = ZoneInfo("Asia/Kolkata")
CLOSE = datetime(2026, 12, 29, 23, 55, tzinfo=IST)
SYM = "GOLDM26DEC130000CE"
EXPIRY_DETAIL = staging_detail(EXPIRY_HOLD_REASON, "CHASE_MED")


def _held(qty=4, side="SELL", detail=EXPIRY_DETAIL, status="HELD", mins=70, broker="", i=11):
    return SimpleNamespace(id=i, account="ZG0790", symbol=SYM, exchange="MCX", quantity=qty,
                           transaction_type=side, detail=detail, status=status,
                           broker_order_id=broker, created_at=CLOSE - timedelta(minutes=mins))


def _pos(residual=2):
    return SimpleNamespace(account="ZG0790", tradingsymbol=SYM, exchange="MCX",
                           residual_qty=residual)


def test_characterise_the_position_check_refuses_a_shrunk_position():
    ok, why = order_release.position_matches("SELL", 4, 2)
    assert ok is False and "position changed" in why


@pytest.mark.parametrize("side,held,net,expected", [
    ("SELL", 4, 2, 2), ("BUY", 4, -1, 1),          # same sign, smaller: cut to |net|
    ("SELL", 4, -2, None), ("BUY", 4, 3, None),    # flipped: refuse
    ("SELL", 4, 0, None), ("SELL", 4, 4, None), ("SELL", 4, 9, None),
])
def test_shrunk_quantity(side, held, net, expected):
    assert sh.shrunk_quantity(side, held, net) == expected


@pytest.mark.asyncio
async def test_shrunk_expiry_row_is_cut_to_the_net_and_released():
    row = _held(qty=4)
    with patch("backend.api.algo.order_events.write_event", AsyncMock()) as ev:
        assert await sh.shrink_or_refuse(row, 2, "position changed: net 2") is None
    assert row.quantity == 2 and "quantity cut 4 to 2" in row.detail
    assert ev.await_args.args[0] == 11


@pytest.mark.asyncio
async def test_flipped_position_or_a_non_expiry_row_is_still_refused():
    row = _held(qty=4)
    out = await sh.shrink_or_refuse(row, -2, "position changed: net -2")
    assert out == {"ok": False, "reason": "position changed: net -2", "status": "HELD"}
    other = _held(qty=4, detail="Pending: agent close")
    assert (await sh.shrink_or_refuse(other, 2, "why"))["status"] == "HELD"
    assert row.quantity == 4 and other.quantity == 4


@pytest.mark.asyncio
async def test_release_position_check_lets_a_shrunk_expiry_row_through():
    row = _held(qty=4)
    with patch("backend.brokers.broker_apis.fetch_positions", return_value=object()), \
            patch.object(order_release, "_positions_data_unreliable", return_value=False), \
            patch.object(order_release, "_positions_net_rows_from_dfs", return_value=[
                {"tradingsymbol": SYM, "exchange": "MCX", "quantity": 2}]), \
            patch("backend.api.algo.order_events.write_event", AsyncMock()):
        assert await order_release._release_verify_position(None, row, 11, "auto") is None
    assert row.quantity == 2


def test_stale_rows_are_earlier_cycle_holds_and_unplaced_cancel_failed():
    c1_held = _held(mins=70, i=1)
    c2_held = _held(mins=20, i=2)
    cf_unplaced = _held(status="CANCEL_FAILED", mins=60, i=3)
    cf_placed = _held(status="CANCEL_FAILED", mins=60, broker="B77", i=4)
    other_leg = _held(mins=70, i=5)
    other_leg.symbol = "GOLDM26DEC131000CE"
    rows = [c1_held, c2_held, cf_unplaced, cf_placed, other_leg, _held(status="OPEN", i=6)]
    assert [r.id for r in sh.stale_rows(rows, [_pos()], 2, CLOSE)] == [1, 3]
    assert [r.id for r in sh.stale_rows(rows, [_pos()], 1, CLOSE)] == [3]


@pytest.mark.asyncio
async def test_supersede_cancels_as_system_never_as_operator():
    cancel = AsyncMock(return_value=True)
    done = await sh.supersede_stale_rows([_held(i=1)], [_pos()], 2, CLOSE, cancel=cancel)
    assert done == [1]
    row_id, status, note = cancel.await_args.args
    assert (row_id, status) == (1, "HELD") and note.startswith(sh.SUPERSEDED_MARK)
    assert OPERATOR_CANCEL_MARK not in note
    cancelled = _held(status="CANCELLED", detail=f"{EXPIRY_DETAIL} · {note}")
    assert not is_operator_cancelled_hold(cancelled)


@pytest.mark.asyncio
async def test_supersede_failure_never_stops_staging():
    boom = AsyncMock(side_effect=RuntimeError("db"))
    assert await sh.supersede_stale_rows([_held(i=1)], [_pos()], 2, CLOSE, cancel=boom) == []
    lost = AsyncMock(return_value=False)  # a release won the race
    assert await sh.supersede_stale_rows([_held(i=1)], [_pos()], 2, CLOSE, cancel=lost) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mins,cycle,superseded", [(24, 2, [1]), (55, 1, [])])
async def test_cycle_2_supersedes_a_stale_cycle_1_hold_then_stages(mins, cycle, superseded):
    order = []
    engine = SimpleNamespace(close_positions=AsyncMock(side_effect=lambda *a, **k: order.append("stage")))

    async def _cancel(row_id, status, note):
        order.append(("cancel", row_id))
        return True
    rows = [_held(mins=70, i=1)] if cycle == 2 else []
    with patch.object(sh, "_system_cancel", _cancel):
        ran = await ec.run_close_cycles(
            SimpleNamespace(id=7, slug="x", name="x"), engine, [_pos()],
            SimpleNamespace(now=CLOSE - timedelta(minutes=mins)),
            fetch_rows=AsyncMock(return_value=rows),
            minutes_resolvers={"MCX": lambda ctx, row: float(mins)},
            close_resolver=lambda e, d: CLOSE)
    assert ran == {"MCX": cycle}
    assert order == [("cancel", i) for i in superseded] + ["stage"]
    assert engine.close_positions.call_args.kwargs["release_policy"]["cycle"] == cycle
