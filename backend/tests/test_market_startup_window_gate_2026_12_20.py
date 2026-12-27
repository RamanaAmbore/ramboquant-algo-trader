"""Startup spawn of the daily content cycle is gated to 05:30-08:00 IST."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api import background as bg


def _at(h, m):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime(2026, 12, 20, h, m, tzinfo=ZoneInfo("Asia/Kolkata"))


@pytest.mark.parametrize("h,m,expected", [
    (0, 26, False), (5, 29, False), (5, 30, True), (5, 45, True),
    (7, 59, True), (8, 0, False), (14, 0, False),
])
def test_window_predicate(h, m, expected):
    assert bg._startup_spawn_window_open(_at(h, m)) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("h,m", [(0, 26), (14, 0)])
async def test_out_of_window_restart_hydrates_but_never_spawns_or_calls_genai(h, m):
    row = MagicMock(content="old", cycle_date="2026-12-19")
    with patch.object(bg, "_load_market_from_db", new=AsyncMock(return_value=row)), \
         patch.object(bg, "timestamp_indian", return_value=_at(h, m)), \
         patch("backend.shared.helpers.genai_api.get_market_update") as gen, \
         patch.object(bg, "_spawn_daily_content_refresh") as spawn:
        await bg._task_market({})
    spawn.assert_not_called()
    gen.assert_not_called()
    from backend.api.cache import _store
    assert _store["market"][1] is row


@pytest.mark.asyncio
async def test_in_window_restart_spawns():
    with patch.object(bg, "_load_market_from_db", new=AsyncMock(return_value=None)), \
         patch.object(bg, "timestamp_indian", return_value=_at(5, 45)), \
         patch.object(bg, "_spawn_daily_content_refresh") as spawn:
        await bg._task_market({})
    spawn.assert_called_once()


@pytest.mark.asyncio
async def test_cycle_does_not_start_before_0530():
    with patch.object(bg, "_daily_content_generation_enabled", return_value=True), \
         patch.object(bg, "timestamp_indian", return_value=_at(0, 26)), \
         patch.object(bg, "_dc_market_step", new=AsyncMock()) as step, \
         patch.object(bg, "_perform_market_refresh_once", new=AsyncMock()) as refresh:
        await bg._daily_content_refresh_cycle()
    step.assert_not_called()
    refresh.assert_not_called()


def test_holiday_refresh_catchup_spawn_is_window_gated():
    """The 05:30 body (`_hr_run_once`, also the restart catch-up path) only
    spawns the Gemini content cycle inside the 05:30-08:00 window; a catch-up
    after 08:00 makes no Gemini call."""
    import re
    from pathlib import Path
    src = Path("backend/api/background_tasks/data_refresh.py").read_text(encoding="utf-8")
    start = src.index("async def _hr_run_once(")
    body = src[start:src.index("_spawn_daily_pnl_sync()", start)]
    assert re.search(
        r"if not owned and _startup_spawn_window_open\(now_ist\):[^\n]*\n\s+_spawn_daily_content_refresh\(\)", body)
