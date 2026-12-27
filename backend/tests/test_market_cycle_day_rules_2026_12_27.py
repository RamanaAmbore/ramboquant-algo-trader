"""day_start rules carried over from the retired schedulers, on the real bodies over a
SQLite database (only network fetches and sends replaced)."""
import logging
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from backend.api import cache, models
from backend.api.background_tasks import market_content as mc
from backend.shared.helpers import alert_utils
from backend.tests.market_cycle_helpers import DAY, when
from backend.tests.market_cycle_live_world import CLOCK, Outside, World

pytestmark = pytest.mark.asyncio


@contextmanager
def records(event):
    got = []

    class Grab(logging.Handler):
        def emit(self, r):
            if getattr(r, "alert_event", None) == event:
                got.append(r.getMessage())

    logs = [getattr(x, "logger", x) for x in (mc.logger, alert_utils._DISPATCH_LOGGER)]
    handler = Grab()
    for log in logs:
        log.addHandler(handler)
    try:
        yield got
    finally:
        for log in logs:
            log.removeHandler(handler)


async def test_no_status_send_before_its_start_time(tmp_path):
    async with World(tmp_path / "db") as w:
        await w.tick(when(5, 30), boot=True)
        await w.tick(when(5, 34))
        assert w.outside.sends["market_status"] == 0
        await w.tick(when(5, 35))
        assert w.outside.sends["market_status"] == 1


async def test_status_report_also_sends_on_a_closed_day(tmp_path):
    async with World(tmp_path / "db") as w:
        with patch("backend.brokers.broker_apis.fetch_holidays", lambda e: {DAY}), \
             records("market_status") as got:
            await w.tick(when(5, 35), boot=True)
        assert w.outside.sends["market_status"] == 1
        assert got and "NSE/Equity: CLOSED (Holiday)" in got[0], got


async def test_no_stored_row_at_startup_means_no_inline_fetch(tmp_path):
    async with World(tmp_path / "db") as w:
        await w.boot()
        await mc._task_market({})
        assert not w.outside.fetches and "market" not in cache._store


async def test_yesterdays_outlook_row_is_stale(tmp_path):
    async with World(tmp_path / "db") as w:
        CLOCK.now = when(6, day=DAY - timedelta(days=1))
        async with w.factory() as s:
            s.add(models.MarketOutlook(id=1, content="old", cycle_date="x", refreshed_at="x"))
            await s.commit()
        await w.tick(when(5, 30), boot=True)
        assert w.outside.fetches["outlook"] == 1
        assert (await w.content())["outlook"] == "AI outlook"


class NewsDown(Outside):
    def __init__(self, fails):
        super().__init__()
        self.fails = fails

    def fetch_rss(self):
        if self.fails:
            self.fails -= 1
            self.fetches["news"] += 1
            return []
        return super().fetch_rss()


async def test_a_failed_news_fetch_is_retried(tmp_path):
    async with World(tmp_path / "db", NewsDown(1)) as w:
        await w.tick(when(5, 30), boot=True)
        assert (await w.content())["news"] == 0
        await w.tick(when(6, 1))
        assert (await w.content())["news"] == 1 and w.outside.fetches["news"] == 2
        assert w.status()["content_news"] == "done", w.rows
        assert w.status()["content_outlook"] == "done", w.rows


async def test_news_still_failed_after_08_00_gives_up_once_without_a_digest(tmp_path):
    async with World(tmp_path / "db", NewsDown(10_000)) as w:
        with records("daily_content_giveup") as got:
            await w.tick(when(5, 30), boot=True)
            for hour, minute in ((6, 1), (6, 32), (7, 3), (7, 34), (8, 5), (8, 36), (9, 0)):
                await w.tick(when(hour, minute))
        assert len(got) == 1 and "news, outlook not generated" in got[0], got
        assert (await w.content())["market"] == "ai"
        assert w.status()["content_digest"] == "done", w.rows


async def test_content_does_not_depend_on_the_calendar_refresh(tmp_path):
    async with World(tmp_path / "db") as w:
        with patch("backend.brokers.broker_apis._fetch_holidays_from_nse", lambda e: set()), \
             patch("backend.brokers.broker_apis.warm_special_sessions_cache", AsyncMock()):
            await w.tick(when(5, 30), boot=True)
        got = await w.content()
        assert not got["calendar"] and w.status()["calendar_refresh"] != "done", w.rows
        assert (got["market"], got["outlook"], got["news"]) == ("ai", "AI outlook", 1)
