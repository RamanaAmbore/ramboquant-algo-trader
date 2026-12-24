"""Audit F2 + F3 (2026-12-20): the MCX close summary and NAV compute are
restart-safe and the winter 23:55 close no longer starves the summary.

F2: MCX winter non-agri close is 23:55 -> trigger 23:55 + 15 min = 00:10 next day,
    which `now >= trigger` can never reach. Same-day clamp to 23:59 (as NAV has).
F3: DB markers (`task_markers.*`) written AFTER success stop a restart repeating
    the summary (live fetches while MCX closed) or re-running NAV compute.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time as dtime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.helpers import post_market_markers as pmm

IST = ZoneInfo("Asia/Kolkata")
MCX_WINTER = {"name": "MCX", "exchange": "MCX", "hours_end": dtime(23, 55)}
MCX_SUMMER = {"name": "MCX", "exchange": "MCX", "hours_end": dtime(23, 30)}


# ── pure window ──────────────────────────────────────────────────────────────
def test_close_window_winter_clamps_to_2359_same_day():
    now = datetime(2026, 12, 21, 23, 58, tzinfo=IST)
    trig, dl = pmm.close_window(now, dtime(23, 55), 15)
    assert trig == datetime(2026, 12, 21, 23, 59, tzinfo=IST)
    assert dl == datetime(2026, 12, 22, 0, 59, tzinfo=IST)  # GAP-19: full 60 min


def test_close_window_summer_normal_runs_full_window():
    now = datetime(2026, 8, 21, 23, 50, tzinfo=IST)
    trig, dl = pmm.close_window(now, dtime(23, 30), 15)
    assert trig == datetime(2026, 8, 21, 23, 45, tzinfo=IST)
    assert dl == datetime(2026, 8, 22, 0, 45, tzinfo=IST)


# ── _run_close_once harness ──────────────────────────────────────────────────
def _run_close(now, seg, state=None, marker=""):
    from backend.api.background import _run_close_once, _default_seg_state
    state = state if state is not None else {"close_seg_state": _default_seg_state()}
    df = pd.DataFrame()
    send = MagicMock()
    fetch_h = MagicMock(return_value=(df, df))

    async def _mock_run(fn, *a):
        return fn(*a)

    set_str = AsyncMock()
    with (
        patch("backend.shared.helpers.utils.is_enabled", return_value=True),
        patch("backend.api.background._get_segments", return_value=[seg]),
        patch("backend.api.background.timestamp_indian", return_value=now),
        patch("backend.api.background.timestamp_display", return_value="x"),
        patch("backend.api.background._run", side_effect=_mock_run),
        patch("backend.api.background._fetch_holdings_direct", fetch_h),
        patch("backend.api.background._fetch_positions_direct", return_value=(df, df)),
        patch("backend.api.background._fetch_margins_direct", return_value=df),
        patch("backend.api.routes.positions._override_stale_close_from_snapshot", new=AsyncMock()),
        patch("backend.api.background._rebuild_positions_summary", return_value=df),
        patch("backend.shared.helpers.alert_utils.send_summary", send),
        patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()),
        patch("backend.brokers.broker_apis.fetch_special_sessions_async", new=AsyncMock(return_value=[])),
        patch("backend.shared.helpers.settings.get_string", return_value=marker),
        patch("backend.shared.helpers.settings.set_string", set_str),
        patch.object(pmm, "_IO_IN_TESTS", True),
    ):
        asyncio.run(_run_close_once(state))
    return send, fetch_h, set_str


FRI = datetime(2026, 12, 18, 23, 59, 10, tzinfo=IST)


def test_winter_close_summary_fires_at_2359_and_marks_done():
    send, _, set_str = _run_close(FRI, MCX_WINTER)
    send.assert_called_once()
    assert set_str.await_args.args[0] == pmm.CLOSE_KEY
    assert set_str.await_args.args[1] == "2026-12-18"


def test_winter_close_summary_not_before_2359():
    send, fetch_h, _ = _run_close(FRI.replace(hour=23, minute=58), MCX_WINTER)
    send.assert_not_called()
    fetch_h.assert_not_called()


def test_summer_close_summary_still_fires():
    send, _, _ = _run_close(datetime(2026, 8, 21, 23, 45, 30, tzinfo=IST), MCX_SUMMER)
    send.assert_called_once()


def test_close_summary_never_fires_after_window_or_late_restart():
    send, fetch_h, _ = _run_close(datetime(2026, 12, 19, 1, 5, tzinfo=IST), MCX_WINTER)
    send.assert_not_called()
    fetch_h.assert_not_called()


def test_restart_after_summary_sent_makes_no_fetch_and_no_send():
    # fresh state == restarted process; the DB marker says today is done
    send, fetch_h, set_str = _run_close(FRI, MCX_WINTER, marker="2026-12-18")
    send.assert_not_called()
    fetch_h.assert_not_called()
    set_str.assert_not_awaited()


def test_stale_marker_from_yesterday_does_not_block():
    send, _, _ = _run_close(FRI, MCX_WINTER, marker="2026-12-17")
    send.assert_called_once()


# ── NAV compute ──────────────────────────────────────────────────────────────
def _row(close_time=None, open_time=dtime(9, 0)):
    return SimpleNamespace(open_time=open_time, close_time=close_time, snapshot_time=None)


async def _run_nav(marker="", snap=None):
    from backend.api.background import _run_nav_compute_once
    fake_now = SimpleNamespace(date=lambda: date(2026, 12, 18), time=lambda: dtime(23, 50))
    set_str = AsyncMock()
    write = AsyncMock(return_value=snap or {"nav": 1000.0, "cash_total": 0,
                                            "positions_mtm": 0, "holdings_mtm": 0})
    with patch("backend.api.background.timestamp_indian", return_value=fake_now), \
         patch("backend.api.helpers.exchange_clock._effective_gate_rows",
               side_effect=lambda g: [_row(close_time=dtime(23, 30))] if g == "MCX" else []), \
         patch("backend.api.algo.nav.write_nav_snapshot", new=write), \
         patch("backend.shared.helpers.settings.get_string", return_value=marker), \
         patch("backend.shared.helpers.settings.set_string", set_str), \
         patch.object(pmm, "_IO_IN_TESTS", True):
        await _run_nav_compute_once({})  # fresh dict == restarted process
    return write, set_str


@pytest.mark.asyncio
async def test_nav_restart_after_clean_write_does_not_recompute():
    write, set_str = await _run_nav(marker="2026-12-18")
    write.assert_not_awaited()
    set_str.assert_not_awaited()


@pytest.mark.asyncio
async def test_nav_first_run_writes_and_marks_after_success():
    write, set_str = await _run_nav(marker="2026-12-17")
    write.assert_awaited_once()
    assert set_str.await_args.args[:2] == (pmm.NAV_KEY, "2026-12-18")


@pytest.mark.asyncio
async def test_nav_skipped_understated_write_is_not_marked_done():
    write, set_str = await _run_nav(snap={"skipped_write": True, "understated": ["x"]})
    write.assert_awaited_once()
    set_str.assert_not_awaited()  # next poll must retry, never-downgrade rule intact


# ── cron order ───────────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_cron_runs_nav_before_close_summary():
    import backend.api.background_tasks.post_market as pm
    order: list[str] = []

    def rec(name):
        async def _f(state):
            order.append(name)
        return _f

    class _Stop(Exception):
        pass

    async def _late(state):
        raise _Stop

    with patch.object(pm, "_run_nav_compute_once", rec("nav")), \
         patch.object(pm, "_run_close_once", rec("close")), \
         patch.object(pm, "_run_strategy_snapshot_once", rec("strategy")), \
         patch.object(pm, "_run_monthly_statement_once", rec("monthly")), \
         patch.object(pm, "_run_late_night_once", _late), \
         patch.object(pm.asyncio, "sleep", AsyncMock()), \
         patch("backend.shared.helpers.utils.is_engine_idle", return_value=False):
        with pytest.raises(_Stop):
            await pm._task_post_market_cron({})
    assert order.index("nav") < order.index("close")
