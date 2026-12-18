"""A2: weekend funds poll must not refill the `funds` cache with live
(weekend-reset) margins; NAV leg stays understated."""
from __future__ import annotations

from backend.tests.bg_source import bg_source
import ast
import inspect
from datetime import date, datetime
from unittest.mock import AsyncMock, patch

import pytest

from backend.api import cache as _cache
from backend.api.helpers import snapshot_gate as sg
from backend.api.schemas import FundsResponse


def _resp() -> FundsResponse:
    return FundsResponse(rows=[], refreshed_at="x", stale_accounts=[])


@pytest.mark.asyncio
async def test_gate_true_same_session():
    fri = datetime(2026, 12, 11, 20, 0)
    with patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=fri), \
         patch("backend.api.routes.brokers._last_completed_trading_session_date",
               new=AsyncMock(return_value=date(2026, 12, 11))):
        assert await sg.funds_same_trading_session_as_now() is True


@pytest.mark.asyncio
async def test_gate_false_weekend():
    sat = datetime(2026, 12, 12, 11, 0)
    with patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=sat), \
         patch("backend.api.routes.brokers._last_completed_trading_session_date",
               new=AsyncMock(return_value=date(2026, 12, 11))):
        assert await sg.funds_same_trading_session_as_now() is False


def test_nav_uses_shared_gate_and_no_local_copy():
    import backend.api.algo.nav as nav
    assert nav._funds_same_trading_session_as_now is sg.funds_same_trading_session_as_now


def _snapshot_fn_src() -> str:
    import backend.api.routes.funds as f
    return inspect.getsource(f)


def test_funds_route_gates_cold_cache_broker_call():
    src = _snapshot_fn_src()
    assert "funds_same_trading_session_as_now()" in src
    assert "_empty_funds_response()" in src


def test_empty_funds_response_shape():
    from backend.api.routes.funds import _empty_funds_response
    r = _empty_funds_response()
    assert r.rows == [] and r.stale_accounts == []
    assert r.source == "empty-cross-session" and r.stale is True


@pytest.mark.asyncio
async def test_weekend_nav_leg_stays_understated_and_no_broker_call():
    """Cold cache + weekend: NAV never calls the broker, leg understated."""
    import backend.api.algo.nav as nav
    _cache.invalidate("funds")
    errors: list[str] = []
    with patch("backend.api.helpers.snapshot_gate._any_segment_open", return_value=False), \
         patch.object(nav, "_funds_same_trading_session_as_now",
                      new=AsyncMock(return_value=False)), \
         patch.object(nav, "_fetch_funds_from_broker", new=AsyncMock()) as broker:
        total = await nav._fetch_funds_phase([], errors)
    assert total == 0.0
    broker.assert_not_called()
    assert any(nav._UNDERSTATED_TAG in e for e in errors)
    assert _cache.peek("funds") is None and _cache.peek_stale("funds") is None


def test_invalidate_removes_stale_entry():
    _cache.put("funds", 1, 30)
    _cache.invalidate("funds")
    assert _cache.peek_stale("funds") is None


def test_closed_hours_task_does_not_invalidate_funds():
    """The 30-min closed-hours bust must keep the stale funds entry."""
    import backend.api.background as bg
    src = inspect.getsource(bg._task_closed_hours_refresh)
    assert 'invalidate("funds")' not in src
    assert 'invalidate("positions")' in src


def test_dead_funds_offhours_task_removed():
    import backend.api.background as bg
    assert not hasattr(bg, "_task_funds_offhours")
    assert "bg-funds-offhours" not in bg_source()


def test_stale_entry_survives_ttl_expiry_for_peek_stale():
    _cache.put("funds", "v", -1)
    assert _cache.peek("funds") is None
    assert _cache.peek_stale("funds") == "v"
    _cache.invalidate("funds")
