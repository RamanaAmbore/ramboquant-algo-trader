"""GAP-34 (#25): market-open alerts are per exchange. The NSE alert fires only on
NSE trading days, the MCX alert on MCX trading days (including an NSE holiday),
both catch a late first cycle and follow a special session's start."""
from __future__ import annotations

from datetime import date, datetime, time as dtime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo.agent_engine import _cycle_outside_fire_at

IST = ZoneInfo("Asia/Kolkata")
NSE = SimpleNamespace(slug="market-open-nse", fire_at_time="09:15")
MCX = SimpleNamespace(slug="market-open-mcx", fire_at_time="09:00")
OTHER = SimpleNamespace(slug="some-other", fire_at_time="09:15")

THU = date(2026, 12, 24)        # normal weekday
SAT = date(2026, 12, 26)


def _skip(agent, day, h, m, *, special=None, holidays=None):
    now = datetime(day.year, day.month, day.day, h, m, tzinfo=IST)

    def hol(exch="NSE"):
        return set((holidays or {}).get(exch, set()))

    with patch("backend.brokers.broker_apis.fetch_special_sessions",
               side_effect=lambda e="NSE": (special or {}).get(e, [])), \
         patch("backend.brokers.broker_apis.fetch_holidays", side_effect=hol), \
         patch("backend.api.algo.agent_fire_at._gate_row_open", return_value=True):
        return _cycle_outside_fire_at(agent, now, bypass_schedule=False)


def test_late_first_cycle_after_restart_still_fires():
    assert _skip(NSE, THU, 9, 22) is False      # was outside the 360 s window
    assert _skip(NSE, THU, 9, 29) is False
    assert _skip(MCX, THU, 9, 10) is False


def test_far_too_late_or_early_does_not_fire():
    assert _skip(NSE, THU, 9, 31) is True
    assert _skip(NSE, THU, 9, 14) is True
    assert _skip(MCX, THU, 8, 59) is True


def test_other_agents_keep_the_short_window():
    assert _skip(OTHER, THU, 9, 22) is True
    assert _skip(OTHER, THU, 9, 16) is False


def test_nse_alert_skipped_on_nse_holiday_but_mcx_fires():
    hol = {"NSE": {THU}}                         # NSE holiday, MCX trades
    assert _skip(NSE, THU, 9, 16, holidays=hol) is True
    assert _skip(MCX, THU, 9, 1, holidays=hol) is False


def test_mcx_holiday_with_evening_session_fires_at_1700():
    hol = {"MCX": {THU}}
    assert _skip(MCX, THU, 9, 1, holidays=hol) is True
    assert _skip(MCX, THU, 17, 2, holidays=hol) is False
    assert _skip(NSE, THU, 9, 16, holidays=hol) is False   # NSE unaffected


def test_weekend_neither_fires():
    assert _skip(NSE, SAT, 9, 16) is True
    assert _skip(MCX, SAT, 9, 1) is True


def test_special_session_start_replaces_seeded_time_and_overrides_holiday():
    sp = {"NSE": [{"date": SAT, "start": dtime(18, 0), "end": dtime(19, 0)}]}
    assert _skip(NSE, SAT, 9, 15, special=sp) is True
    assert _skip(NSE, SAT, 18, 3, special=sp) is False
    assert _skip(MCX, SAT, 9, 1, special=sp) is True       # NSE special does not open MCX


def test_special_session_for_other_date_ignored():
    sp = {"NSE": [{"date": date(2026, 12, 25), "start": dtime(18, 0), "end": dtime(19, 0)}]}
    assert _skip(NSE, THU, 9, 16, special=sp) is False


def test_gate_row_without_open_time_blocks_the_day():
    now = datetime(2026, 12, 24, 9, 16, tzinfo=IST)
    from backend.api.algo import agent_fire_at as af
    with patch("backend.brokers.broker_apis.fetch_special_sessions", return_value=[]), \
         patch("backend.brokers.broker_apis.fetch_holidays", return_value=set()), \
         patch.object(af, "_gate_row_open", return_value=False):
        assert af.open_plan(NSE, now)[0] is False


def test_calendar_failure_fails_open():
    now = datetime(2026, 12, 24, 9, 16, tzinfo=IST)
    from backend.api.algo import agent_fire_at as af
    with patch("backend.brokers.broker_apis.fetch_special_sessions", side_effect=RuntimeError("x")):
        assert af.open_plan(NSE, now) == (True, "09:15")


def test_mcx_open_agent_is_seeded_with_its_own_routing_row():
    from backend.api.algo.agent_engine_specs import BUILTIN_AGENTS
    from backend.api.algo import alert_routing
    a = [x for x in BUILTIN_AGENTS if x["slug"] == "market-open-mcx"]
    assert len(a) == 1 and a[0]["fire_at_time"] == "09:00" and a[0]["tier"] == "info"
    rows = alert_routing.override_for_slug("market-open-mcx")
    assert {r["channel"] for r in rows} == {"telegram", "ntfy"}
