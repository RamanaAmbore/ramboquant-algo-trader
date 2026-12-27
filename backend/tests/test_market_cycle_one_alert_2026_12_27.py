"""One alert per content failure: the give-up alert covers a failed content task; the
engine alerts only where no give-up could be raised. Real bodies over SQLite."""
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle_start as ds
from backend.api.algo.market_cycle_store import Row
from backend.api.background_tasks import market_content as mc
from backend.tests.market_cycle_helpers import DAY, when
from backend.tests.market_cycle_live_world import Outside, World

pytestmark = pytest.mark.asyncio
EVENING = ((8, 0), (8, 31), (9, 2), (9, 33), (12, 0), (23, 1), (23, 45))


async def run_day(w, *, restart_at=None):
    await w.tick(when(5, 30), boot=True)
    for h in (6, 7):
        await w.tick(when(h))
        await w.tick(when(h, 30))
    for h, m in EVENING:
        await w.tick(when(h, m), boot=(h, m) == restart_at)


@pytest.mark.parametrize("restart_at", [None, (8, 31)])
async def test_failed_content_raises_only_the_give_up_alert(tmp_path, restart_at):
    async with World(tmp_path / "db", Outside(ai=lambda: False)) as w:
        await run_day(w, restart_at=restart_at)
        assert w.status()["content_market"] == "failed", w.rows
        assert w.outside.sends["daily_content_giveup"] == 1, w.outside.sends
        assert not [k for k in w.alerted if k.startswith("content_")], w.alerted


async def test_failed_news_raises_only_the_give_up_alert(tmp_path):
    async with World(tmp_path / "db") as w:
        with patch.object(mc, "_dc_news_step", AsyncMock(return_value=False)), \
             patch.object(ds, "_news_done", AsyncMock(return_value=False)):
            await run_day(w)
        assert w.status()["content_news"] == "failed", w.rows
        assert w.outside.sends["daily_content_giveup"] == 1, w.outside.sends
        assert not [k for k in w.alerted if k.startswith("content_")], w.alerted


@pytest.mark.parametrize("broken", ["_dc_market_step", "_daily_content_giveup_alert"])
async def test_engine_alerts_stay_when_no_give_up_can_be_raised(tmp_path, broken):
    real = mc._dc_market_step

    async def step(quota_blocked):
        if quota_blocked and broken == "_dc_market_step":      # the digest's call
            raise RuntimeError("boom")
        return await real(quota_blocked)

    patched = step if broken == "_dc_market_step" else AsyncMock(side_effect=RuntimeError("x"))
    async with World(tmp_path / "db", Outside(ai=lambda: False)) as w:
        with patch.object(mc, broken, patched):
            await run_day(w)
        assert not w.outside.sends["daily_content_giveup"]
        assert w.alerted["content_market"] == 1, w.alerted
        assert w.alerted["content_digest"] == 1, w.alerted


def failed(task="content_market", at=when(8, 5)):
    return Row(DAY, task, "0530-all-start", status="failed", updated_at=at)


@pytest.mark.parametrize("now,digest,expected", [
    (when(8, 10), None, None),
    (when(8, 10), {"status": "waiting", "wait_reason": "after"}, None),
    (when(8, 10), {"status": "done"}, True),
    (when(8, 10), {"status": "waiting", "last_finished_at": when(8, 6)}, False),
    (when(8, 10), {"status": "waiting", "last_finished_at": when(8, 6),
                   "last_error": "interrupted by shutdown"}, None),
    (when(9, 20), {"status": "running"}, False),
])
async def test_cover_verdict(now, digest, expected):
    rows = {} if digest is None else {
        (DAY, "content_digest"): Row(DAY, "content_digest", "0530-all-start", **digest)}
    with patch.object(ds, "marker_date", AsyncMock(return_value=None)), \
         patch.dict(mc._GIVEUP_SENT, clear=True):
        assert await ds._content_covered(failed(), rows, now) is expected


async def test_unreadable_marker_is_never_covered():
    with patch.object(ds, "marker_date", AsyncMock(side_effect=RuntimeError("db"))), \
         patch.dict(mc._GIVEUP_SENT, clear=True):
        assert await ds._content_covered(failed(), {}, when(8, 10)) is None
        assert await ds._content_covered(failed(), {}, when(8, 5) + timedelta(hours=2)) is False


async def test_a_marker_of_today_covers():
    with patch.object(ds, "marker_date", AsyncMock(return_value=DAY)):
        assert await ds._content_covered(failed(), {}, when(8, 10)) is True
        assert await ds._digest_covered(failed("content_digest"), {}, when(8, 10)) is True


async def test_digest_that_never_publishes_adds_no_second_alert(tmp_path):
    real = mc._save_market_to_db

    async def save(resp):
        return False if resp.generated_by == "digest" else await real(resp)

    async with World(tmp_path / "db", Outside(ai=lambda: False)) as w:
        with patch.object(mc, "_save_market_to_db", save):
            await run_day(w)
            await w.tick(when(23, 59))
        assert w.status()["content_digest"] == "failed", w.rows
        assert w.outside.sends["daily_content_giveup"] == 1, w.outside.sends
        assert not [k for k in w.alerted if k.startswith("content_")], w.alerted
