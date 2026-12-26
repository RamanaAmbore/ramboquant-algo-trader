"""#112: an operator cancel of a held expiry close sticks for the session,
and a SYSTEM cancel of the same row shape does not suppress the leg.

Characterisation: the older check keys on `CANCELLED` + empty broker id only,
so a hold auto-resolved by the system, or a chase killed before its first
placement, suppressed the leg exactly like an operator cancel.
"""
import inspect
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import actions_live, expiry_terminal_check as tc, order_release
from backend.api.algo.expiry_operator_cancel import OPERATOR_CANCEL_MARK, is_operator_cancelled_hold

NOW = datetime.now(timezone.utc)
SYM = "GOLD26DEC130000CE"


def _row(detail, status="CANCELLED", broker_order_id="", created_at=None, i=1):
    return SimpleNamespace(id=i, status=status, broker_order_id=broker_order_id, detail=detail,
                           created_at=created_at or NOW, account="ZG0790", symbol=SYM,
                           exchange="MCX", transaction_type="SELL", quantity=2,
                           filled_quantity=0, hold_json='{"category": "expiry_close"}')


def _session_returning(row):
    s = MagicMock()
    result = MagicMock()
    result.scalars.return_value.first.return_value = row
    result.scalar_one_or_none.return_value = row
    s.execute = AsyncMock(return_value=result)
    s.commit = AsyncMock()
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=s)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return ctx


async def _suppressed(row, **kw):
    with patch("backend.api.database.async_session", return_value=_session_returning(row)):
        return await actions_live._al_agent_close_recently_cancelled_this_session(
            7, "ZG0790", SYM, "MCX", "SELL", **kw)


OPERATOR = _row(f"expiry close (held by default) · {OPERATOR_CANCEL_MARK} at 2026-12-31T17:30:00")
SYSTEM_ROWS = [
    _row("expiry close · auto-resolved by auto-release at 2026-12-31: position flat"),
    _row("chase #0 · killed by operator"),                 # chase kill before first placement
    _row("x · force-resolved by operator: order predates current trading session"),
    _row("Cancelled by agent expiry-day-mcx-itm-auto-close"),
    _row("cancelled at the exchange"),                       # external cancel
]


@pytest.mark.asyncio
async def test_real_operator_cancel_writes_the_mark_and_only_from_held():
    row = _row("expiry close (held by default)", status="HELD")
    with patch("backend.api.database.async_session", return_value=_session_returning(row)), \
         patch("backend.api.algo.order_events.write_event", new=AsyncMock()):
        result = await order_release.cancel_held_order(1, actor="operator")
    assert result["ok"] is True and row.status == "CANCELLED" and row.hold_json is None
    assert is_operator_cancelled_hold(row)


@pytest.mark.asyncio
@pytest.mark.parametrize("row", SYSTEM_ROWS)
async def test_characterise_shape_only_check_treats_system_cancels_as_operator(row):
    assert await _suppressed(row) is True                    # the older behaviour


@pytest.mark.asyncio
@pytest.mark.parametrize("row", SYSTEM_ROWS)
async def test_system_cancels_do_not_suppress_the_expiry_leg(row):
    assert await _suppressed(row, operator_only=True) is False


@pytest.mark.asyncio
async def test_operator_cancel_suppresses_for_the_session_only():
    assert await _suppressed(OPERATOR, operator_only=True) is True
    old = _row(OPERATOR.detail, created_at=NOW - timedelta(days=3))
    assert await _suppressed(old, operator_only=True) is False
    assert await _suppressed(None, operator_only=True) is False


@pytest.mark.parametrize("row,expected", [
    (OPERATOR, True),
    (_row(OPERATOR.detail, status="CANCEL_FAILED"), False),
    (_row(OPERATOR.detail, broker_order_id="2612310001"), False),   # reached the broker
    (_row(OPERATOR.detail, status="HELD"), False),
    (_row(None), False),
])
def test_marker_predicate(row, expected):
    assert is_operator_cancelled_hold(row) is expected


def test_close_positions_asks_for_the_operator_only_check():
    from backend.api.algo.expiry import ExpiryEngine
    src = inspect.getsource(ExpiryEngine.close_positions)
    assert "operator_only=True" in src
    assert src.index("_exp_leg_in_flight_this_session(") < src.index("operator_only=True")


def test_generic_agent_close_path_keeps_the_older_check():
    src = inspect.getsource(actions_live._al_maybe_stage_agent_close_hold)
    assert "operator_only" not in src


def test_terminal_report_lists_an_operator_cancelled_leg_as_still_open():
    rows = [_row("held", status="HELD", i=1), _row(OPERATOR.detail, i=2),          # same leg
            SimpleNamespace(**{**vars(SYSTEM_ROWS[0]), "id": 3, "symbol": "GOLDM26DEC130000PE"})]
    legs = tc.open_legs(rows, "MCX")
    assert [r.id for r in legs] == [2]
    title, body = tc.render_legs(legs, "urgent", "MCX")
    assert "[operator-cancelled, still open]" in body and "ZG0790" not in body
    _t, post = tc.render_legs(legs, "post", "MCX")
    assert "[operator-cancelled, still open]" in post


def test_a_later_filled_row_hides_the_cancelled_one():
    rows = [_row(OPERATOR.detail, i=1), _row("filled", status="FILLED", broker_order_id="1", i=2)]
    assert tc.open_legs(rows, "MCX") == []


def test_operator_release_does_not_wait_for_the_hold_countdown():
    src = inspect.getsource(order_release.release_held_order)
    assert "auto_release_at" not in src, "a manual release must not depend on the countdown"
    from backend.api.routes import orders_held
    route = inspect.getsource(orders_held)
    assert "get_release_handler(_category)" in route and 'actor="operator"' in route
