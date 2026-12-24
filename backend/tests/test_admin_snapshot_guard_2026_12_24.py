"""GAP-08: the manual admin snapshot only accepts today's IST trading day."""
from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes.admin import AdminController
from backend.api.routes.admin_schemas import SnapshotRequest
from backend.api.routes.admin_snapshot_guard import check_snapshot_target
from backend.shared.helpers.date_time_utils import timestamp_indian

TODAY = date(2026, 12, 24)


def test_past_date_refused_409():
    with pytest.raises(HTTPException) as e:
        check_snapshot_target(TODAY - timedelta(days=3), TODAY, lambda d: True)
    assert e.value.status_code == 409 and "past" in e.value.detail


def test_future_date_refused_422():
    with pytest.raises(HTTPException) as e:
        check_snapshot_target(TODAY + timedelta(days=1), TODAY, lambda d: True)
    assert e.value.status_code == 422


def test_non_trading_today_refused():
    with pytest.raises(HTTPException) as e:
        check_snapshot_target(TODAY, TODAY, lambda d: False)
    assert e.value.status_code == 409 and "not a trading day" in e.value.detail


def test_today_trading_day_accepted():
    check_snapshot_target(TODAY, TODAY, lambda d: True)


def test_default_trading_day_check_is_the_exchange_clock():
    with patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=False) as f:
        with pytest.raises(HTTPException):
            check_snapshot_target(TODAY, TODAY)
    f.assert_called_once_with(TODAY)


@pytest.mark.asyncio
async def test_route_with_past_date_never_snapshots():
    snap = AsyncMock()
    past = (timestamp_indian().date() - timedelta(days=2)).isoformat()
    with patch("backend.api.algo.daily_snapshot.snapshot_daily_book", snap):
        with pytest.raises(HTTPException) as e:
            await AdminController.trigger_pnl_snapshot.fn(None, SnapshotRequest(date=past, market_open=True))
    assert e.value.status_code == 409
    snap.assert_not_awaited()


@pytest.mark.asyncio
async def test_route_today_trading_day_reaches_snapshot():
    snap = AsyncMock(return_value={"accounts": [], "holdings_rows": 0, "positions_rows": 0,
                                   "trades_rows": 0, "errors": []})
    with patch("backend.api.algo.daily_snapshot.snapshot_daily_book", snap), \
            patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=True):
        r = await AdminController.trigger_pnl_snapshot.fn(None, SnapshotRequest(date="today", market_open=False))
    snap.assert_awaited_once()
    assert r.holdings_rows == 0
