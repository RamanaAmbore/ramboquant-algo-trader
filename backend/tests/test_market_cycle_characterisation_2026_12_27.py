"""Legacy day_start behaviour that must survive the cut-over to the market cycle.
Written and green against the legacy schedulers; the `drive_*` adapters are the only
part that changes when the framework takes over."""
import asyncio
from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.background_tasks import data_refresh as dr
from backend.api.background_tasks import market_content as mc
from backend.api.background_tasks import session_cycle as sc
from backend.tests.market_cycle_helpers import DAY, when
from backend.tests.market_cycle_world import World

pytestmark = pytest.mark.asyncio


class _Stop(BaseException):
    pass


# -- P&L sync: 05:30 spawn and resume after restart ---------------------------
async def drive_holiday_loop(now, marker, *, wakes=0):
    """Start the daily loop at `now`; allow `wakes` wake-ups, then stop it."""
    spawn, resume = MagicMock(), AsyncMock(return_value=False)
    left = [wakes]

    async def sleep(_s):
        if not left[0]:
            raise _Stop
        left[0] -= 1

    extra = [patch.object(dr, n, v, create=True) for n, v in (
        ("cycle_owns", AsyncMock(return_value=False)), ("_spawn_daily_content_refresh", MagicMock()),
        ("_resolve_market_status_today", AsyncMock()), ("conn_service_enabled", lambda: True))]
    with World(), patch.object(dr, "timestamp_indian", return_value=now), \
         patch.object(dr, "_hr_marker_date", AsyncMock(return_value=marker)), \
         patch.object(dr, "_hr_mark_done", AsyncMock()), \
         patch.object(dr, "_spawn_daily_pnl_sync", spawn), \
         patch.object(dr, "_pnl_sync_resume_after_restart", resume), \
         patch.object(dr.asyncio, "sleep", sleep):
        for p in extra:
            p.start()
        try:
            await dr._task_holiday_refresh()
        except _Stop:
            pass
        finally:
            for p in extra:
                p.stop()
    return spawn.call_count, resume.await_count


@pytest.mark.parametrize("hour,marker,expected", [
    (6, None, (1, 0)),        # today's wake-up missed: run it now
    (14, None, (1, 0)),
    (10, DAY, (0, 1)),        # marker written (by anyone): only the resume check
    (4, None, (0, 1)),        # before 05:30: nothing to catch up
])
async def test_pnl_spawn_or_resume_at_boot(hour, marker, expected):
    assert await drive_holiday_loop(when(hour), marker) == expected


async def test_pnl_spawns_at_every_daily_wake_up():
    assert await drive_holiday_loop(when(10), DAY, wakes=2) == (2, 1)


async def test_resume_predicate_needs_the_calendar_marker_and_an_unfinished_cycle():
    from backend.api.background_tasks.pnl_sync import _pnl_sync_needs_resume
    from datetime import time, timedelta
    old = DAY - timedelta(days=1)
    assert _pnl_sync_needs_resume(when(7), DAY, old, time(5, 30))
    assert not _pnl_sync_needs_resume(when(7), DAY, DAY, time(5, 30))


# -- startup cache hydration ---------------------------------------------------
async def test_market_cache_is_hydrated_at_startup():
    from backend.api import cache
    row = MagicMock(cycle_date="2026-12-28")
    extra = [patch.object(mc, n, v, create=True) for n, v in (
        ("cycle_owns", AsyncMock(return_value=False)), ("_spawn_daily_content_refresh", MagicMock()))]
    for p in extra:
        p.start()
    try:
        with patch.object(mc, "_load_market_from_db", AsyncMock(return_value=row)), \
             patch.dict(cache._store, {}, clear=True):
            await mc._task_market({})
            assert cache._store["market"][1] is row
    finally:
        for p in extra:
            p.stop()


# -- Claude publish gate, admin refresh, retention purge -----------------------
async def drive_content_pass(*, gate=False, news_fresh=True, market_fresh=False):
    """One content attempt at 06:00: (market fetches, purges)."""
    fetch, purge = AsyncMock(return_value=True), AsyncMock()
    with patch.object(mc, "_daily_content_generation_enabled", return_value=True), \
         patch.object(mc, "timestamp_indian", return_value=when(6)), \
         patch.object(mc, "_market_needs_refresh_today", AsyncMock(return_value=not market_fresh)), \
         patch.object(mc, "_dc_market_digest_only", AsyncMock(return_value=False)), \
         patch.object(mc, "_perform_market_refresh_once", fetch), \
         patch.object(mc, "_attempt_outlook_refresh_if_ready", AsyncMock(return_value=True)), \
         patch.object(mc, "_dc_news_step", AsyncMock(return_value=True)), \
         patch.object(mc, "_dc_retention_purge_step", purge), \
         patch.object(mc, "_daily_content_quota_blocked_today", return_value=False), \
         patch.object(mc, "claude_gate_active", AsyncMock(return_value=gate)), \
         patch.object(mc, "gate_sleep", AsyncMock(side_effect=_Stop)):
        try:
            await mc._daily_content_refresh_cycle()
        except _Stop:
            pass
    return fetch.await_count, purge.await_count


async def test_claude_gate_holds_the_gemini_market_call():
    assert (await drive_content_pass(gate=True))[0] == 0
    assert (await drive_content_pass(gate=False))[0] == 1


async def test_news_is_purged_even_when_everything_is_fresh():
    assert await drive_content_pass(market_fresh=True) == (0, 1)


@pytest.mark.parametrize("ai,expected", [(True, "ai"), (False, "digest")])
async def test_admin_refresh_ignores_the_quota_marker(ai, expected):
    fetch = AsyncMock(return_value=ai)
    with patch.object(mc, "_daily_content_quota_blocked_today", return_value=True), \
         patch.object(mc, "_perform_market_refresh_once", fetch), \
         patch.object(mc, "_daily_content_note_quota_failure", AsyncMock(return_value=True)), \
         patch.object(mc, "_publish_market_digest", AsyncMock(return_value=True)):
        assert await mc.run_admin_market_refresh_attempt() == expected
    fetch.assert_awaited_once()


# -- market status report ------------------------------------------------------
async def drive_status(ticks, *, paused=False, idle=False):
    """`ticks` = [(hour, minute, new_process)]; returns the number of sends."""
    sent, marker, box = AsyncMock(), {}, [None]

    async def mark(d):
        marker["d"] = d

    with patch.object(sc, "cycle_owns", AsyncMock(return_value=False), create=True), \
         patch.object(sc, "_msr_marker_date", AsyncMock(side_effect=lambda: marker.get("d"))), \
         patch.object(sc, "_msr_mark_done", mark), \
         patch.object(sc, "_market_status_agent_is_active", AsyncMock(return_value=not paused)), \
         patch("backend.api.algo.actions_live._action_live_send_market_status", sent), \
         patch("backend.shared.helpers.utils.is_engine_idle", return_value=idle):
        for hour, minute, restart in ticks:
            if restart:
                box = [None]
            await sc._ds_tick_market_status_report(when(hour, minute), DAY, box)
    return sent.await_count


_DAY_TICKS = [(5, 31, False), (5, 36, False), (5, 37, False), (6, 0, True), (8, 59, True)]


async def test_status_report_is_sent_once_across_restarts():
    assert await drive_status(_DAY_TICKS) == 1


@pytest.mark.parametrize("kw", [{"paused": True}, {"idle": True}])
async def test_status_report_honours_pause_and_idle(kw):
    assert await drive_status(_DAY_TICKS, **kw) == 0


@pytest.mark.parametrize("hour", [9, 10, 22])
async def test_status_report_is_never_late(hour):
    assert await drive_status([(hour, 0, True)]) == 0


# -- shutdown ------------------------------------------------------------------
async def drive_shutdown():
    """A hung content call must be cancelled by shutdown; returns True if it was."""
    started, cancelled = asyncio.Event(), []

    async def hang():
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    with patch.object(mc, "_daily_content_refresh_cycle", hang):
        mc._spawn_daily_content_refresh()
        await started.wait()
        mc._DAILY_CONTENT_TASK.cancel()
        await asyncio.gather(mc._DAILY_CONTENT_TASK, return_exceptions=True)
        mc._DAILY_CONTENT_TASK = None
    return bool(cancelled)


async def test_shutdown_cancels_running_content_work():
    assert await drive_shutdown()
