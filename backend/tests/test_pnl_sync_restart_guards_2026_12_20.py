"""Restart guards for the daily P&L sync (audit F4, 2026-12-20): the spawn is
gated on the cycle's own done marker, resume is bounded to the IST day, and a
cancelled step kills its child process."""
from __future__ import annotations

import asyncio
import pathlib
from datetime import date, datetime, time as dtime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.background_tasks import pnl_sync as ps

_IST = ZoneInfo("Asia/Kolkata")
_NOW = datetime(2026, 12, 21, 6, 0, tzinfo=_IST)
_TODAY = _NOW.date()


def _spawn(marker: str) -> MagicMock:
    ps._PNL_SYNC_TASK = None
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch.object(ps, "timestamp_indian", return_value=_NOW), \
         patch("backend.shared.helpers.settings.get_string", return_value=marker), \
         patch("asyncio.create_task") as ct:
        ps._spawn_daily_pnl_sync()
    ps._PNL_SYNC_TASK = None
    return ct


def test_spawn_skipped_when_cycle_already_finished_today():
    _spawn(_TODAY.isoformat()).assert_not_called()


def test_spawn_runs_when_marker_is_yesterday_or_absent():
    # create_task receives a coroutine we never await; close it to avoid a warning
    for marker in ((_TODAY - timedelta(days=1)).isoformat(), ""):
        ct = _spawn(marker)
        ct.assert_called_once()
        ct.call_args.args[0].close()


def test_resume_bounded_to_the_ist_day():
    yday = _TODAY - timedelta(days=1)
    tgt = dtime(5, 30)
    d = lambda h, m: datetime(2026, 12, 21, h, m)  # noqa: E731
    assert ps._pnl_sync_needs_resume(d(21, 59), _TODAY, yday, tgt) is True
    assert ps._pnl_sync_needs_resume(d(22, 0), _TODAY, yday, tgt) is False
    assert ps._pnl_sync_needs_resume(d(23, 55), _TODAY, yday, tgt) is False


@pytest.mark.asyncio
async def test_cancelled_step_kills_and_reaps_the_child():
    proc = MagicMock()
    proc.kill = MagicMock()
    proc.wait = AsyncMock(return_value=0)

    async def _hang():
        await asyncio.sleep(3600)

    proc.communicate = _hang
    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)):
        task = asyncio.create_task(
            ps._run_pnl_sync_step("label", ["python"], root=pathlib.Path("/tmp"))
        )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    proc.kill.assert_called_once()
    proc.wait.assert_awaited()
