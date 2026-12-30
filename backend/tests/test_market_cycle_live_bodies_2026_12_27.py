"""The `0530-all-start` content bodies run for real (see market_cycle_live_world)."""
import pytest

from backend.tests.market_cycle_helpers import DAY, when
from backend.tests.market_cycle_live_world import Outside, World

pytestmark = pytest.mark.asyncio

ALL_DONE = {k: "done" for k in ("calendar_refresh", "content_market", "content_news",
                                "content_outlook", "content_digest",
                                "market_status_report", "prev_close_marker", "draft_sweep",
                                "pnl_kite", "entry_baseline", "pnl_dhan", "pnl_dhan_derive",
                                "tradebook_gap_check", "pnl_sync_done",
                                "trade_fill_reconcile")}


async def test_healthy_day_publishes_everything_and_sends_only_the_status_report(tmp_path):
    async with World(tmp_path / "db") as w:
        await w.tick(when(5, 30), boot=True)
        for t in (when(5, 35), when(8), when(9), when(23, 59)):
            await w.tick(t)
        assert w.status() == ALL_DONE, w.rows
        assert await w.content() == {"market": "ai", "outlook": "AI outlook", "news": 1,
                                     "calendar": True}
        assert dict(w.outside.sends) == {"market_status": 1}, w.outside.sends
        assert dict(w.outside.fetches) == {"market": 1, "news": 1, "outlook": 1}
        assert not w.alerted, w.alerted


async def test_failed_market_fetch_is_retried_and_no_digest_is_published(tmp_path):
    ok = [False]
    async with World(tmp_path / "db", Outside(ai=lambda: ok[0])) as w:
        await w.tick(when(5, 30), boot=True)
        assert (await w.content())["market"] is None
        ok[0] = True
        await w.tick(when(6, 1))
        assert (await w.content())["market"] == "ai"
        assert w.status()["content_outlook"] == "done", w.rows
        assert w.outside.sends["daily_content_giveup"] == 0


@pytest.mark.parametrize("quota", [True, False])
async def test_give_up_publishes_one_digest_and_one_alert_then_ai_replaces_it(tmp_path, quota):
    ok = [False]
    async with World(tmp_path / "db", Outside(ai=lambda: ok[0], quota=quota)) as w:
        await w.tick(when(5, 30), boot=True)
        if not quota:
            assert (await w.content())["market"] is None, "no digest before 08:00"
        for t in (when(8), when(8, 31), when(9, 1)):
            await w.tick(t)
        assert (await w.content())["market"] == "digest"
        assert w.outside.sends["daily_content_giveup"] == 1, w.outside.sends
        ok[0] = True
        await w.tick(when(10), boot=True)
        got = await w.content()
        assert (got["market"], got["outlook"]) == ("ai", "AI outlook"), w.rows
        assert w.outside.sends["daily_content_giveup"] == 1, w.outside.sends


async def test_restart_after_the_day_is_done_fetches_and_sends_nothing(tmp_path):
    async with World(tmp_path / "db") as w:
        for t in (when(5, 30), when(5, 35), when(8)):
            await w.tick(t, boot=t == when(5, 30))
        before = (dict(w.outside.fetches), dict(w.outside.sends))
        await w.tick(when(8, 30), boot=True)
        assert (dict(w.outside.fetches), dict(w.outside.sends)) == before
        assert DAY == when(8).date()
