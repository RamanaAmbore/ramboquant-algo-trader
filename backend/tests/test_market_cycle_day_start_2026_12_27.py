"""day_start bucket: content activities keep the retired catch-up/cycle rules."""
from datetime import date, datetime, time as dtime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import market_cycle as cyc
from backend.api.algo import market_cycle_day_start as ds
from backend.api.background_tasks import market_content as mc

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 28)


def ctx(h, m=0, heal=False):
    return cyc.Ctx(DAY, datetime(2026, 12, 28, h, m, tzinfo=IST), heal)


def test_declared_once_in_day_start_bucket():
    assert cyc.MARKET_CYCLE["day_start"] is ds.day_start
    a = cyc.ACTIVITIES
    assert a["content_outlook"].needs == ("content_market", "content_news")
    assert a["content_digest"].after == ("content_market", "content_news", "content_outlook")
    assert all(a[k].prod_only and a[k].bucket == "day_start" for k in
               ("content_market", "content_news", "content_outlook", "content_digest"))
    assert ds.day_start.trigger(DAY) == dtime(5, 30)


@pytest.mark.asyncio
async def test_market_skips_quota_blocked_but_self_heal_retries_once():
    m = AsyncMock(return_value=False)
    with patch.object(mc, "_daily_content_quota_blocked_today", return_value=True), \
         patch.object(mc, "_perform_market_refresh_once", m), \
         patch.object(mc, "_daily_content_note_quota_failure", AsyncMock()), \
         patch("backend.api.background_tasks.claude_market.claude_gate_active", AsyncMock(return_value=False)):
        await ds.content_market(ctx(14))
        m.assert_not_awaited()
        await ds.content_market(ctx(14, heal=True))
        m.assert_awaited_once()


@pytest.mark.asyncio
async def test_digest_only_at_giveup_point_and_done_by_marker():
    with patch.object(mc, "_daily_content_quota_blocked_today", return_value=False):
        assert not await ds._digest_gate(ctx(6))
        assert await ds._digest_gate(ctx(8))
    with patch.object(mc, "_daily_content_quota_blocked_today", return_value=True):
        assert await ds._digest_gate(ctx(6))
    with patch.object(ds, "get_string", return_value=DAY.isoformat()):
        assert await ds._digest_done(DAY)


@pytest.mark.asyncio
async def test_digest_run_publishes_then_alerts_without_overwriting_ai():
    pub, giveup = AsyncMock(return_value=True), AsyncMock()
    with patch.object(ds, "_market_done", AsyncMock(return_value=False)), \
         patch.object(ds, "_news_done", AsyncMock(return_value=True)), \
         patch.object(ds, "_outlook_done", AsyncMock(return_value=False)), \
         patch.object(mc, "_publish_market_digest", pub), \
         patch.object(mc, "_dc_market_digest_only", AsyncMock(return_value=True)), \
         patch.object(mc, "_daily_content_quota_blocked_today", return_value=False), \
         patch.object(mc, "_dc_giveup", giveup):
        await ds.content_digest(ctx(8, 1))
    pub.assert_awaited_once()
    giveup.assert_awaited_once_with(False, True, True, False, True)
    # AI report already there: no digest call
    pub.reset_mock()
    with patch.object(ds, "_market_done", AsyncMock(return_value=True)), \
         patch.object(ds, "_news_done", AsyncMock(return_value=False)), \
         patch.object(ds, "_outlook_done", AsyncMock(return_value=False)), \
         patch.object(mc, "_publish_market_digest", pub), \
         patch.object(mc, "_daily_content_quota_blocked_today", return_value=False), \
         patch.object(mc, "_dc_giveup", giveup):
        await ds.content_digest(ctx(8, 1))
    pub.assert_not_awaited()


@pytest.mark.asyncio
async def test_market_done_requires_ai_row_not_digest():
    with patch.object(mc, "_market_row_today_info", AsyncMock(return_value=(True, "digest"))):
        assert not await ds._market_done(DAY)
    with patch.object(mc, "_market_row_today_info", AsyncMock(return_value=(True, "ai"))):
        assert await ds._market_done(DAY)
