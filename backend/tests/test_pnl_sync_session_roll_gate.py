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
async def test_restart_at_0600_does_not_run_cycle_until_marker():
    cycle = AsyncMock()
    clock = [_at(6, 0)]
    marker = [None]
    sleeps = []

    async def sleep(_):
        cycle.assert_not_awaited()
        sleeps.append(clock[0])
        clock[0] = _at(8, 5)
        marker[0] = _D if len(sleeps) > 1 else None

    with patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=True), \
         patch("backend.api.background_tasks.session_cycle._pcf_marker_date",
               AsyncMock(side_effect=lambda: marker[0])):
        assert await g.wait_for_session_roll(lambda: clock[0], sleep=sleep) is True
    assert len(sleeps) == 2 and sleeps[0] == _at(6, 0)  # 06:00 and 08:05(no marker) waited


@pytest.mark.asyncio
async def test_day_rollover_while_waiting_skips():
    cycle = AsyncMock()
    clock = [_at(21, 0)]
    async def sleep(_):
        clock[0] = _at(0, 5, d=22)
    with patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=True), \
         patch("backend.api.background_tasks.session_cycle._pcf_marker_date",
               AsyncMock(return_value=None)):
        # 21:00 with no marker keeps waiting; the day rolling over ends it without a refresh
        assert await g.wait_for_session_roll(lambda: clock[0], sleep=sleep) is False
        clock[0] = _at(23, 0)
        await g.run_after_session_roll(cycle, lambda: clock[0])
    cycle.assert_not_awaited()  # >= 22:00 deadline: skipped


@pytest.mark.asyncio
async def test_non_trading_day_never_runs_the_cycle_without_a_close_reset():
    """Weekend/holiday: the close reset (marker) never lands, so the Kite, Dhan
    and Groww refresh never starts and there is no calendar check to keep."""
    cycle = AsyncMock()
    clock = [_at(5, 30)]

    async def sleep(_):
        clock[0] = _at(0, 5, d=22) if clock[0].hour == 23 else clock[0].replace(hour=clock[0].hour + 6)

    with patch("backend.api.background_tasks.session_cycle._pcf_marker_date",
               AsyncMock(return_value=None)):
        assert await g.wait_for_session_roll(lambda: clock[0], sleep=sleep) is False
    cycle.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unreadable_marker_waits_it_does_not_release():
    clock = [_at(9, 0)]
    with patch("backend.api.background_tasks.session_cycle._pcf_marker_date",
               AsyncMock(side_effect=RuntimeError("db"))):
        assert await g.session_roll_gate(clock[0]) == "wait"
