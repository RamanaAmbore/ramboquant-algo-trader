"""GAP-51 (#25): the weekly visitor Telegram survives a restart at send time."""
from __future__ import annotations

from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.background_tasks import visitor_weekly as vw

IST = ZoneInfo("Asia/Kolkata")
SUN = date(2026, 12, 20)   # a Sunday


def test_due_sunday_summer_clock():
    d, send = vw.due_sunday(datetime(2026, 12, 21, 0, 30, tzinfo=IST), 23, 35)
    assert d == SUN and send == datetime(2026, 12, 20, 23, 35, tzinfo=IST)


def test_due_sunday_winter_clock_fires_after_midnight():
    # before Monday 00:00 the Sunday send has not happened yet -> previous Sunday
    d, _ = vw.due_sunday(datetime(2026, 12, 20, 23, 50, tzinfo=IST), 0, 0)
    assert d == date(2026, 12, 13)
    d, send = vw.due_sunday(datetime(2026, 12, 21, 0, 10, tzinfo=IST), 0, 0)
    assert d == SUN and send == datetime(2026, 12, 21, 0, 0, tzinfo=IST)


@pytest.mark.asyncio
async def test_restart_after_missed_send_catches_up_once():
    now = datetime(2026, 12, 21, 0, 10, tzinfo=IST)
    with patch("backend.shared.helpers.settings.get_string", return_value=""):
        assert await vw.weekly_catchup_day(now, 23, 35) == SUN


@pytest.mark.asyncio
async def test_marker_says_sent_no_catchup():
    now = datetime(2026, 12, 21, 0, 10, tzinfo=IST)
    with patch("backend.shared.helpers.settings.get_string", return_value="2026-12-20"):
        assert await vw.weekly_catchup_day(now, 23, 35) is None


@pytest.mark.asyncio
async def test_stale_miss_is_skipped():
    now = datetime(2026, 12, 24, 12, 0, tzinfo=IST)   # 3+ days after the send
    with patch("backend.shared.helpers.settings.get_string", return_value=""):
        assert await vw.weekly_catchup_day(now, 23, 35) is None


@pytest.mark.asyncio
async def test_midweek_startup_sends_nothing():
    now = datetime(2026, 12, 23, 10, 0, tzinfo=IST)
    with patch("backend.shared.helpers.settings.get_string", return_value=""):
        assert await vw.weekly_catchup_day(now, 23, 35) is None


@pytest.mark.asyncio
async def test_startup_due_day_never_raises():
    def bad(*a):
        raise ValueError("x")
    assert await vw.startup_due_day(datetime(2026, 12, 21, 0, 10, tzinfo=IST), bad) is None


@pytest.mark.asyncio
async def test_mark_sent_writes_report_day(monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.delenv("PYTEST_RUNNING", raising=False)
    setter = AsyncMock()
    with patch("backend.shared.helpers.settings.set_string", setter):
        await vw.mark_sent(SUN)
    assert setter.await_args.args == (vw.MARKER_KEY, "2026-12-20")
