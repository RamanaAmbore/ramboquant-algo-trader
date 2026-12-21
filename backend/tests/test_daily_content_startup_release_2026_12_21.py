"""_task_market startup hydration + spawn (moved from test_daily_content_refresh.py
to keep that file under its size cap; 2026-12-20 startup-window gate pins)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _at(h, m):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime(2026, 12, 20, h, m, tzinfo=ZoneInfo("Asia/Kolkata"))


class TestTaskMarketStartup:
    def teardown_method(self):
        from backend.api import background as bg
        bg._DAILY_CONTENT_TASK = None

    @pytest.mark.asyncio
    async def test_hydrates_stale_row_and_spawns(self):
        from backend.api import background as bg

        stale_row = MagicMock(content="old", cycle_date="2026-09-01")
        with patch.object(bg, "_load_market_from_db", new=AsyncMock(return_value=stale_row)), \
             patch.object(bg, "timestamp_indian", return_value=_at(5, 45)), \
             patch.object(bg, "_spawn_daily_content_refresh") as mock_spawn:
            await bg._task_market({})

        mock_spawn.assert_called_once()
        from backend.api.cache import _store as _cache_store
        assert _cache_store.get("market") is not None
        assert _cache_store["market"][1] is stale_row

    @pytest.mark.asyncio
    async def test_no_row_at_all_still_spawns_no_inline_fetch(self):
        """First-ever boot (empty DB) must NOT do a synchronous inline
        Gemini fetch from _task_market itself — that fallback lives in
        market._db_or_gemini's own "no row at all" branch, triggered by
        the first real request, not duplicated here."""
        from backend.api import background as bg

        with patch.object(bg, "_load_market_from_db", new=AsyncMock(return_value=None)), \
             patch.object(bg, "timestamp_indian", return_value=_at(5, 45)), \
             patch.object(bg, "_spawn_daily_content_refresh") as mock_spawn, \
             patch.object(bg, "_run") as mock_run:
            await bg._task_market({})

        mock_spawn.assert_called_once()
        mock_run.assert_not_called()
