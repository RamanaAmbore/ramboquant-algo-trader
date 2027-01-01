"""#110 item 1 (#98): the close agent's minutes-to-close window against the
close path's `resolved_close_utc`, both run for real on the same rows.

An `exchange_schedule` date row (since #142 the window applies it first) and a
regular day give the SAME close. Two cases still differ and are pinned here as
current behaviour, pending a decision: a day declared only in
`market_special_sessions` moves the window but not the close path, and a
system today-pin row moves the close path but not the window.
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


def _closes(exchange, dated=(), specials=(), at=time(10, 0)):
    """(close the agent window counts to, close path's close), IST times."""
    segment, prefix, _gate = CASES[exchange]
    now = datetime.combine(DAY, at, tzinfo=IST)
    rows = [{"date": DAY, "start": s, "end": e, "reason": "x"} for s, e in specials]
    with patch.object(exchange_clock, "_CACHE", DEFAULTS + list(dated)), \
            patch.object(exchange_clock, "_now_ist", lambda: now), \
            patch("backend.brokers.broker_apis.fetch_holidays", lambda *_: set()), \
            patch("backend.brokers.broker_apis.fetch_special_sessions", lambda *_: rows):
        flags = _ae_segment_flags(segment, config["market_segments"][segment], now)
        assert flags[f"{prefix}_open"], "case must be inside the session"
        window = now + timedelta(minutes=flags[f"minutes_until_{prefix}_close"])
        close = resolved_close_utc(exchange, DAY).astimezone(IST)
    return window.time(), close.time()


@pytest.mark.parametrize("exchange", ["MCX", "NFO"])
def test_a_regular_day_gives_one_close(exchange):
    assert _closes(exchange) == (REGULAR[exchange], REGULAR[exchange])


@pytest.mark.parametrize("exchange", ["MCX", "NFO"])
@pytest.mark.parametrize("special", [(), ((time(9, 30), time(11, 0)),)],
                         ids=["row-only", "row-beats-special"])
def test_a_schedule_date_row_gives_one_close(exchange, special):
    dated = [_row(CASES[exchange][2], DAY, time(9, 15), time(13, 0))]
    assert _closes(exchange, dated, special) == (time(13, 0), time(13, 0))


@pytest.mark.parametrize("exchange, pinned", [("MCX", time(23, 30)), ("NFO", time(15, 0))])
def test_a_system_today_pin_with_another_close_splits_them(exchange, pinned):
    """Current behaviour, not the target: a pin (copy of the stored default
    row) is ignored by the window and honoured by the close path. The stored
    MCX default is 23:30 all year, the winter close 23:55."""
    pin = _row(CASES[exchange][2], DAY, time(8), pinned, source="system",
               reason="pinned: default shortened")
    assert _closes(exchange, [pin]) == (REGULAR[exchange], pinned)


@pytest.mark.parametrize("exchange", ["MCX", "NFO"])
def test_a_special_session_table_row_alone_still_splits_them(exchange):
    """Current behaviour, not the target: the window counts to 11:00, the
    close path (hold deadline, trigger, dead-man) to the regular close."""
    special = ((time(9, 30), time(11, 0)),)
    assert _closes(exchange, specials=special) == (time(11, 0), REGULAR[exchange])
