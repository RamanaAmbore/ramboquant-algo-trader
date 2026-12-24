"""GAP-19 (#25): the winter close-summary window is a full 60 minutes (it ran
past midnight and was cut to one minute), the marker/latch belong to the
trading day, and a raise after the send started is never retried (double send)."""
from __future__ import annotations

import asyncio
from datetime import datetime, time as dtime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd

from backend.api.helpers import post_market_markers as pmm
from backend.tests.test_post_market_restart_markers_2026_12_20 import (
    MCX_WINTER, _run_close,
)

IST = ZoneInfo("Asia/Kolkata")


def test_active_window_after_midnight_belongs_to_previous_day():
    now = datetime(2026, 12, 19, 0, 20, tzinfo=IST)
    day, trig, dl = pmm.active_close_window(now, dtime(23, 55), 15)
    assert day.isoformat() == "2026-12-18"
    assert trig == datetime(2026, 12, 18, 23, 59, tzinfo=IST)
    assert dl == datetime(2026, 12, 19, 0, 59, tzinfo=IST)


def test_active_window_before_trigger_is_today():
    now = datetime(2026, 12, 18, 12, 0, tzinfo=IST)
    day, trig, _ = pmm.active_close_window(now, dtime(23, 55), 15)
    assert day.isoformat() == "2026-12-18" and trig.hour == 23


def test_summary_catches_up_after_midnight_and_marks_prior_day():
    send, _, set_str = _run_close(datetime(2026, 12, 19, 0, 20, tzinfo=IST), MCX_WINTER)
    send.assert_called_once()
    assert set_str.await_args.args[1] == "2026-12-18"


def test_marker_for_prior_day_blocks_after_midnight_catchup():
    send, fetch_h, _ = _run_close(datetime(2026, 12, 19, 0, 20, tzinfo=IST),
                                  MCX_WINTER, marker="2026-12-18")
    send.assert_not_called()
    fetch_h.assert_not_called()


def test_raise_mid_send_is_not_retried_on_next_tick():
    from backend.api.background import _run_close_once, _default_seg_state
    state = {"close_seg_state": _default_seg_state()}
    df = pd.DataFrame()
    calls = MagicMock(side_effect=RuntimeError("email failed after telegram sent"))

    async def _mock_run(fn, *a):
        return fn(*a)

    now = datetime(2026, 12, 18, 23, 59, 10, tzinfo=IST)
    with (
        patch("backend.shared.helpers.utils.is_enabled", return_value=True),
        patch("backend.api.background._get_segments", return_value=[MCX_WINTER]),
        patch("backend.api.background.timestamp_indian", return_value=now),
        patch("backend.api.background.timestamp_display", return_value="x"),
        patch("backend.api.background._run", side_effect=_mock_run),
        patch("backend.api.background._fetch_holdings_direct", MagicMock(return_value=(df, df))),
        patch("backend.api.background._fetch_positions_direct", return_value=(df, df)),
        patch("backend.api.background._fetch_margins_direct", return_value=df),
        patch("backend.api.routes.positions._override_stale_close_from_snapshot", new=AsyncMock()),
        patch("backend.api.background._rebuild_positions_summary", return_value=df),
        patch("backend.shared.helpers.alert_utils.send_summary", calls),
        patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()),
        patch("backend.brokers.broker_apis.fetch_special_sessions_async", new=AsyncMock(return_value=[])),
        patch("backend.shared.helpers.settings.get_string", return_value=""),
        patch("backend.shared.helpers.settings.set_string", AsyncMock()),
    ):
        from backend.api.background import _run_close_once as run
        asyncio.run(run(state))
        asyncio.run(run(state))
    assert calls.call_count == 1
