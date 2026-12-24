"""GAP-34 (#25): market-open-nse catches a late first cycle and follows a
special session's start time."""
from __future__ import annotations

from datetime import date, datetime, time as dtime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from backend.api.algo.agent_engine import _cycle_outside_fire_at

IST = ZoneInfo("Asia/Kolkata")
OPEN = SimpleNamespace(slug="market-open-nse", fire_at_time="09:15")
OTHER = SimpleNamespace(slug="some-other", fire_at_time="09:15")


def _skip(agent, h, m, special=None):
    now = datetime(2026, 12, 24, h, m, tzinfo=IST)
    with patch("backend.brokers.broker_apis.fetch_special_sessions", return_value=special or []):
        return _cycle_outside_fire_at(agent, now, bypass_schedule=False)


def test_late_first_cycle_after_restart_still_fires():
    assert _skip(OPEN, 9, 22) is False      # was outside the 360 s window
    assert _skip(OPEN, 9, 29) is False


def test_far_too_late_does_not_fire():
    assert _skip(OPEN, 9, 31) is True


def test_before_open_does_not_fire():
    assert _skip(OPEN, 9, 14) is True


def test_other_agents_keep_the_short_window():
    assert _skip(OTHER, 9, 22) is True
    assert _skip(OTHER, 9, 16) is False


def test_special_session_start_replaces_0915():
    sp = [{"date": date(2026, 12, 24), "start": dtime(18, 0), "end": dtime(19, 0)}]
    assert _skip(OPEN, 9, 15, sp) is True
    assert _skip(OPEN, 18, 3, sp) is False


def test_special_session_for_other_date_ignored():
    sp = [{"date": date(2026, 12, 25), "start": dtime(18, 0), "end": dtime(19, 0)}]
    assert _skip(OPEN, 9, 16, sp) is False
