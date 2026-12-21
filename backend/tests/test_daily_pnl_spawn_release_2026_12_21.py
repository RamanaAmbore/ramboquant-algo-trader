"""Spawn test moved from test_daily_pnl_sync.py (size cap); stubs the session-roll gate."""

from __future__ import annotations

from unittest.mock import patch

import pytest


@pytest.mark.asyncio
async def test_spawns_a_task_on_prod():
    # `_spawn_daily_pnl_sync` is sync but calls `asyncio.create_task`,
    # which needs a running loop -- this test must itself be async
    # (pytest-asyncio supplies the loop) even though the function
    # under test is not a coroutine.
    from backend.api import background as bg

    async def _noop():
        pass

    async def _no_gate(cycle, now_fn):
        # the session-roll gate waits for the 08:00 marker; this test is
        # about spawning, so it must not depend on the wall clock.
        await cycle()

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
            patch("backend.api.background_tasks.pnl_sync.run_after_session_roll", _no_gate):
        with patch.object(bg, "_daily_pnl_sync_cycle", _noop):
            bg._PNL_SYNC_TASK = None
            bg._spawn_daily_pnl_sync()
            assert bg._PNL_SYNC_TASK is not None
            await bg._PNL_SYNC_TASK
