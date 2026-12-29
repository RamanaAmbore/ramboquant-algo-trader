"""A cancelled P&L sync step kills its child process (audit F4, 2026-12-20)."""
from __future__ import annotations

import asyncio
import pathlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.background_tasks import pnl_sync as ps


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
