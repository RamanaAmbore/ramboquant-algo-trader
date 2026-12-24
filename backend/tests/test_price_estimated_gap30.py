"""GAP-30 (#25, operator 2026-12-24): an expiry-frozen snapshot row serves
the last snapshot (no exchange final settlement price is fetched), so it is
tagged `price_estimated`."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest

from backend.tests.test_positions_snapshot_expiry_freeze import _make_dispatching_session


def _utc(y, m, d, h, mi, s=0):
    return datetime(y, m, d, h, mi, s, tzinfo=timezone.utc)


MAIN = ("ZG0790", "CRUDEOIL26OCTFUT", "MCX", 100, Decimal("8500.00"), Decimal("8600.00"),
        Decimal("1000.00"), Decimal("2000.00"), "{}", _utc(2026, 9, 27, 10, 0),
        Decimal("8550.00"), None, None)
FROZEN = ("ZG0790", "GOLDM26SEP155000PE", "MCX", -100, Decimal("120.00"), Decimal("4300.00"),
          Decimal("500.00"), Decimal("800.00"), "{}", _utc(2026, 9, 25, 18, 30, 19),
          Decimal("4014.50"), None)


@pytest.mark.asyncio
async def test_frozen_row_flagged_live_row_not():
    from backend.api.routes.positions import _positions_snapshot

    async def _status(symbol, captured_at, exchange, now_ist):
        return "frozen" if symbol.startswith("GOLDM") else "not_expiry"

    with (
        patch("backend.api.database.async_session",
              return_value=_make_dispatching_session([MAIN], [FROZEN])),
        patch("backend.api.algo.expiry_freeze.expiry_status", side_effect=_status),
        patch("backend.api.algo.expiry_freeze.is_live_row_past_freeze_window",
              AsyncMock(return_value=False)),
    ):
        resp = await _positions_snapshot()
    by = {r.tradingsymbol: r for r in resp.rows}
    assert by["GOLDM26SEP155000PE"].price_estimated is True
    assert by["CRUDEOIL26OCTFUT"].price_estimated is False


def test_tag_helper_noop_without_keys():
    from backend.api.routes.positions import _tag_expiry_frozen_estimates
    rows = [object()]
    assert _tag_expiry_frozen_estimates(rows, set()) is rows


def test_ssot_helpers():
    import pandas as pd
    from backend.api.helpers.price_estimate import (
        PRICE_ESTIMATED_FIELD, mark_estimated_frame, mark_estimated_row)
    from backend.api.schemas import PositionRow
    assert PRICE_ESTIMATED_FIELD == "price_estimated"
    df = pd.DataFrame({"a": [1, 2]})
    mark_estimated_frame(df, pd.Series([True, False]))
    assert df[PRICE_ESTIMATED_FIELD].tolist() == [True, False]
    r = PositionRow(account="A", tradingsymbol="X", exchange="NSE", product="CNC",
                    quantity=1, average_price=1.0, pnl=0.0)
    assert mark_estimated_row(r, {"last_price": 2.0}).price_estimated is True
    assert mark_estimated_row(object()) is not None
