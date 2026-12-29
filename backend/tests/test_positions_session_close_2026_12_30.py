"""#172: after the close and before the book write of that close, the grid must show the
session's close as LTP, not the price of the older batch (the previous close)."""
from datetime import date, datetime
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.helpers import price_for
from backend.api.routes import positions_session_close as sc
from backend.api.schemas import PositionRow
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

SYM = "GOLDM27JANFUT"
D = date(2026, 12, 29)
CLOSE = datetime(2026, 12, 29, 23, 55, tzinfo=INDIAN_TIMEZONE)
NOW = datetime(2026, 12, 29, 23, 55, 34, tzinfo=INDIAN_TIMEZONE)
OLD = datetime(2026, 12, 29, 0, 11, tzinfo=INDIAN_TIMEZONE)


def _row(last=123882.0, qty=-10):
    return PositionRow(account="A", tradingsymbol=SYM, exchange="MCX", product="NRML",
                       quantity=qty, average_price=122000.0, pnl=-500.0,
                       last_price=last, prev_close=124533.0)


async def _apply(row, stamp, view):
    with patch.object(price_for, "views", AsyncMock(return_value={("MCX", SYM): view})), \
         patch.object(price_for, "phase",
                      AsyncMock(return_value=price_for.Phase("closed", D))), \
         patch.object(price_for, "clock", lambda: NOW), \
         patch.object(sc.ps, "close_at", lambda m, d: CLOSE):
        return (await sc.with_session_close([row], {("A", SYM): stamp}))[0]


@pytest.mark.asyncio
async def test_an_older_batch_row_takes_the_session_close():
    out = await _apply(_row(), OLD, price_for.View("closed", 122953.0, 123882.0))
    assert out.last_price == 122953.0 and out.prev_close == 123882.0
    assert out.day_change_val == (122953.0 - 123882.0) * -10
    assert out.pnl == -500.0 + out.day_change_val
    assert out.pnl - out.prev_settlement_pnl == out.day_change_val


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp, view", [
    (CLOSE, price_for.View("closed", 122953.0, 123882.0)),          # close write landed
    (OLD, price_for.View("closed", None, 123882.0)),                # nothing stored yet
    (OLD, price_for.View("open", 122953.0, 123882.0)),
])
async def test_other_rows_are_left_alone(stamp, view):
    row = _row()
    assert await _apply(row, stamp, view) == row


@pytest.mark.asyncio
async def test_a_failure_leaves_the_rows():
    rows = [_row()]
    with patch.object(price_for, "views", AsyncMock(side_effect=RuntimeError)):
        assert await sc.with_session_close(rows, {}) is rows


def test_the_snapshot_route_applies_it():
    import inspect
    from backend.api.routes import positions
    assert "with_session_close(rows" in inspect.getsource(positions._positions_snapshot)
