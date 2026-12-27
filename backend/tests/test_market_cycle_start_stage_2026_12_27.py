"""day_start task declarations and body / probe rules."""
from datetime import date, datetime, time as dtime
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle as cyc
from backend.api.algo import market_cycle_start as ds
from backend.api.algo.market_cycle_store import Row
from backend.api.algo.market_cycle_types import Ctx, NotApplicableNow
from backend.api.background_tasks import market_content as mc
from backend.tests.market_cycle_helpers import DAY, when


def ctx(h, m=0, boot=False):
    return Ctx(DAY, when(h, m), boot=boot)


def test_declared_once_in_the_start_stage():
    c = cyc.engine().cycle
    a = c.tasks
    assert c.stages["0530-all-start"] is ds.start
    assert a["content_outlook"].needs == ("content_market", "content_news")
    assert a["content_digest"].after == ("content_market", "content_news", "content_outlook")
    assert all(a[k].prod_only and a[k].stage == "0530-all-start" for k in
               ("content_market", "content_news", "content_outlook", "content_digest"))
    assert ds.start.at(DAY) == when(5, 30)
    assert ds.start.until(DAY) == when(8)
    assert a["content_digest"].until(DAY) > ds.start.until(DAY)          # correction 2
    assert cyc.late_cap(c, a["content_market"], Row(DAY, "content_market", "0530-all-start")) == datetime.combine(
        date(2026, 12, 29), dtime.min, tzinfo=when(0).tzinfo)                  # correction 3
    msr = a["market_status_report"]
    assert msr.kind.on_interrupt == "fail" and msr.kind.max_attempts == 3 and msr.kind.idle
    assert not msr.kind.late and not a["calendar_refresh"].prod_only


@pytest.mark.asyncio
async def test_market_skips_quota_blocked_but_boot_retries_once():
    m = AsyncMock(return_value=False)
    with patch.object(mc, "_daily_content_quota_blocked_today", return_value=True), \
         patch.object(mc, "_perform_market_refresh_once", m), \
         patch.object(mc, "_daily_content_note_quota_failure", AsyncMock(return_value=True)), \
         patch("backend.api.background_tasks.claude_market.claude_gate_active", AsyncMock(return_value=False)):
        assert isinstance(await ds.content_market(ctx(14)), NotApplicableNow)
        m.assert_not_awaited()
        assert isinstance(await ds.content_market(ctx(14, boot=True)), NotApplicableNow)
        m.assert_awaited_once()


@pytest.mark.asyncio
async def test_digest_only_at_giveup_point_and_done_by_marker():
    with patch.object(mc, "_daily_content_quota_blocked_today", return_value=False):
        assert not await ds._digest_gate(ctx(6))
        assert await ds._digest_gate(ctx(8))
    with patch.object(mc, "_daily_content_quota_blocked_today", return_value=True):
        assert await ds._digest_gate(ctx(6))
    with patch.object(ds, "marker_date", AsyncMock(return_value=DAY)):
        with patch.object(ds, "_row_date", AsyncMock(return_value=(DAY, "digest"))):
            assert await ds._digest_done(DAY)
        with patch.object(ds, "_row_date", AsyncMock(return_value=(None, None))), \
             patch.object(ds, "_news_done", AsyncMock(return_value=True)):
            assert not await ds._digest_done(DAY)       # alerted, but nothing published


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
async def test_done_probes_honour_their_date_and_digest_row():
    with patch.object(ds, "_row_date", AsyncMock(return_value=(DAY, "digest"))):
        assert not await ds._market_done(DAY)
    with patch.object(ds, "_row_date", AsyncMock(return_value=(DAY, "ai"))):
        assert await ds._market_done(DAY) and await ds._outlook_done(DAY)
        assert not await ds._market_done(date(2026, 12, 29))
    with patch.object(ds, "marker_date", AsyncMock(return_value=DAY)):
        assert await ds._news_done(DAY) and await ds._calendar_done(DAY)
        assert await ds._status_report_done(date(2026, 12, 27))          # marker >= cycle date
        assert not await ds._status_report_done(date(2026, 12, 29))
    with patch.object(ds, "marker_date", AsyncMock(side_effect=OSError("db"))):
        with pytest.raises(OSError):
            await ds._status_report_done(DAY)


@pytest.mark.asyncio
async def test_status_report_sends_then_marks_the_cycle_date():
    from backend.api.background_tasks import session_cycle as sc
    mark, send = AsyncMock(), AsyncMock()
    with patch.object(sc, "_market_status_agent_is_active", AsyncMock(return_value=True)), \
         patch.object(sc, "_msr_mark_done", mark), \
         patch("backend.api.algo.actions_live._action_live_send_market_status", send):
        await ds.market_status_report(ctx(6))
    send.assert_awaited_once()
    mark.assert_awaited_once_with(DAY)
