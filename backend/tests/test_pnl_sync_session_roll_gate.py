"""The daily P&L sync waits for the 08:00 IST session roll (prev-close-fix
marker) on trading days so realized P&L is never imported while the same
session's Day P&L is still live (NAV double count)."""
from __future__ import annotations

from datetime import date, datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.background_tasks import pnl_sync_guard as g

_IST = ZoneInfo("Asia/Kolkata")
_D = date(2026, 12, 21)


def _at(h, m, d=21):
    return datetime(2026, 12, d, h, m, tzinfo=_IST)


async def _verdict(h, m, *, trading, marker):
    with patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=trading), \
         patch("backend.api.background_tasks.session_cycle._pcf_marker_date",
               AsyncMock(return_value=marker)):
        return await g.session_roll_gate(_at(h, m))


@pytest.mark.asyncio
@pytest.mark.parametrize("h,m,trading,marker,want", [
    (5, 30, True, None, "wait"),
    (5, 30, True, _D, "wait"),          # marker can't pre-empt 08:00
    (7, 59, True, None, "wait"),
    (8, 5, True, None, "wait"),
    (8, 5, True, _D, "go"),
    (8, 5, True, date(2026, 12, 18), "wait"),  # stale marker
    (5, 30, False, None, "wait"),       # no close reset on a weekend/holiday: never 'go'
    (8, 5, False, None, "wait"),
    (12, 0, True, None, "wait"),        # marker never landed: no release, no refresh
    (21, 0, True, None, "wait"),
    (22, 0, True, _D, "fallback"),      # past the day's deadline
])
async def test_gate_matrix(h, m, trading, marker, want):
    assert await _verdict(h, m, trading=trading, marker=marker) == want


@pytest.mark.asyncio
async def test_an_unreadable_marker_waits_it_does_not_release():
    clock = [_at(9, 0)]
    with patch("backend.api.background_tasks.session_cycle._pcf_marker_date",
               AsyncMock(side_effect=RuntimeError("db"))):
        assert await g.session_roll_gate(clock[0]) == "wait"
