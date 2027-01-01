"""#110 item 1 (#98): the close agent's minutes-to-close window against the
close path's `resolved_close_utc`, both run for real on the same rows.

Since #98 `exchange_schedule` is the only place a session is declared, so a
regular day, a date row and a today-pin give ONE close. One residual is pinned
as current behaviour: off MCX the window reads the configured trading hours
and the close path a today-pin, so a pin holding other hours still splits them.
"""
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo.agent_engine_windows import _ae_segment_flags
from backend.api.algo.expiry_cycle_offsets import resolved_close_utc
from backend.api.helpers import exchange_clock
from backend.shared.helpers.utils import config

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 29)  # a Tuesday
CASES = {"MCX": ("commodity", "mcx", "MCX"), "NFO": ("equity", "nse", "NON-MCX")}
REGULAR = {"MCX": time(23, 55), "NFO": time(15, 30)}


def _row(gate, day, open_t, close_t, **extra):
    exchanges = ["MCX"] if gate == "MCX" else ["NSE", "BSE", "NFO", "BFO"]
    row = {"gate": gate, "exchanges": exchanges, "date": day, "is_open": True,
           "open_time": open_t, "close_time": close_t, "reason": None, "source": "operator",
           "weekdays": None, "snapshot_time": None, "snapshot_reset_time": None,
           "session_name": "t"}
    return SimpleNamespace(**{**row, **extra})


DEFAULTS = [_row("MCX", None, time(8), time(23, 30)), _row("NON-MCX", None, time(8), time(15, 30))]


def _closes(exchange, dated=(), at=time(10, 0), defaults=DEFAULTS):
    """(close the agent window counts to, close path's close), IST times."""
    segment, prefix, _gate = CASES[exchange]
    now = datetime.combine(DAY, at, tzinfo=IST)
    with patch.object(exchange_clock, "_CACHE", list(defaults) + list(dated)), \
            patch.object(exchange_clock, "_now_ist", lambda: now), \
            patch("backend.brokers.broker_apis.fetch_holidays", lambda *_: set()):
        flags = _ae_segment_flags(segment, config["market_segments"][segment], now)
        assert flags[f"{prefix}_open"], "case must be inside the session"
        window = now + timedelta(minutes=flags[f"minutes_until_{prefix}_close"])
        close = resolved_close_utc(exchange, DAY).astimezone(IST)
    return window.time(), close.time()


@pytest.mark.parametrize("exchange", ["MCX", "NFO"])
def test_a_regular_day_gives_one_close(exchange):
    assert _closes(exchange) == (REGULAR[exchange], REGULAR[exchange])


@pytest.mark.parametrize("exchange", ["MCX", "NFO"])
@pytest.mark.parametrize("open_t, close_t", [(time(9, 15), time(13, 0)), (time(9, 30), time(11, 0))],
                         ids=["early-close", "special-session"])
def test_a_schedule_date_row_gives_one_close(exchange, open_t, close_t):
    dated = [_row(CASES[exchange][2], DAY, open_t, close_t)]
    assert _closes(exchange, dated) == (close_t, close_t)


def _pin(exchange, close):
    return _row(CASES[exchange][2], DAY, time(8), close, source="system",
                reason="pinned: default shortened")


def test_the_mcx_today_pin_does_not_move_the_close():
    """The pin copies the stored default (23:30 all year); the winter close is 23:55."""
    assert _closes("MCX", [_pin("MCX", time(23, 30))]) == (REGULAR["MCX"], REGULAR["MCX"])


def test_the_equity_today_pin_keeps_the_close_after_a_default_edit():
    shortened = [DEFAULTS[0], _row("NON-MCX", None, time(8), time(15, 0))]
    got = _closes("NFO", [_pin("NFO", time(15, 30))], defaults=shortened)
    assert got == (REGULAR["NFO"], REGULAR["NFO"])


def test_an_equity_pin_with_other_hours_still_splits_them():
    """Current behaviour, not the target (see the module docstring)."""
    assert _closes("NFO", [_pin("NFO", time(15, 0))]) == (REGULAR["NFO"], time(15, 0))
