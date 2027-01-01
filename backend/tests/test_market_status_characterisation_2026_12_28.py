"""#142 S2a: current open/closed answers with NO override, pinned before the switch.

Drives the three real choke points (order gate flags, display helper, lifecycle)
with explicit segment configs; only calendar I/O and the broker probe are mocked.
"""
from __future__ import annotations

import time as time_mod
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from backend.tests.session_rows import as_dicts, migrated

IST = ZoneInfo("Asia/Kolkata")

EQ = {"holiday_exchange": "NSE", "sessions": [{"start": "09:15", "end": "15:30"}],
      "hours_start": "09:15", "hours_end": "15:30"}
MCX = {"holiday_exchange": "MCX", "sessions": [{"start": "09:00", "end": "23:30"}],
       "hours_start": "09:00", "hours_end": "23:30", "evening_open_on_holidays": True}
CDS = {"holiday_exchange": "NSE", "sessions": [{"start": "09:00", "end": "17:00"}],
       "hours_start": "09:00", "hours_end": "17:00"}

WD = date(2026, 12, 28)       # Monday, US winter: MCX closes 23:55
SAT = date(2027, 1, 2)
HOL = date(2026, 12, 29)      # listed holiday (Tuesday)
DST = date(2026, 7, 6)        # Monday, US daylight saving: MCX closes 23:30
SPECIAL = date(2027, 1, 3)    # Sunday with a 18:15-19:15 session

SPEC_ROWS = [{"date": SPECIAL, "start": time(18, 15), "end": time(19, 15), "reason": "muhurat"}]

# (segment key, day, hh:mm, open?)
MATRIX = [
    ("eq", WD, "09:14", False), ("eq", WD, "09:15", True), ("eq", WD, "15:30", True),
    ("eq", WD, "15:31", False), ("eq", WD, "08:00", False),
    ("eq", SAT, "11:00", False), ("eq", HOL, "11:00", False),
    ("eq", SPECIAL, "18:14", False), ("eq", SPECIAL, "18:15", True),
    ("eq", SPECIAL, "19:14", True), ("eq", SPECIAL, "19:15", False),
    ("mcx", WD, "08:59", False), ("mcx", WD, "09:00", True), ("mcx", WD, "23:55", True),
    ("mcx", WD, "23:56", False), ("mcx", DST, "23:30", True), ("mcx", DST, "23:31", False),
    ("mcx", SAT, "11:00", False),
    ("mcx", HOL, "11:00", False), ("mcx", HOL, "16:59", False), ("mcx", HOL, "17:00", True),
    ("cds", WD, "08:59", False), ("cds", WD, "09:00", True), ("cds", WD, "17:00", True),
    ("cds", WD, "17:01", False), ("cds", HOL, "11:00", False), ("cds", SAT, "11:00", False),
]
CFG = {"eq": EQ, "mcx": MCX, "cds": CDS}


def _at(d, hhmm):
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)


@pytest.fixture(autouse=True)
def _calendar(monkeypatch):
    from backend.api.helpers import exchange_clock as ec
    from backend.brokers import broker_apis as ba
    from backend.shared.helpers import market_probe
    monkeypatch.setattr(ba, "fetch_holidays", lambda exch="NSE": {HOL})
    monkeypatch.setattr(ec, "_CACHE", migrated({"NSE": SPEC_ROWS}))
    monkeypatch.setattr(ec, "_cache_loaded_at", time_mod.monotonic())
    monkeypatch.setattr(market_probe, "probe_market_active", lambda exch: False)


@pytest.mark.parametrize("seg,d,hhmm,want", MATRIX)
def test_order_gate_flags(seg, d, hhmm, want):
    from backend.api.algo.agent_engine_windows import _ae_segment_flags
    flags = _ae_segment_flags("x", CFG[seg], _at(d, hhmm), prefix="p")
    assert flags["p_open"] is want


@pytest.mark.parametrize("seg,d,hhmm,want", MATRIX)
def test_display_helper(seg, d, hhmm, want):
    from backend.shared.helpers.date_time_utils import _segment_is_open
    assert _segment_is_open(CFG[seg], _at(d, hhmm)) is want


@pytest.mark.parametrize("seg,d,hhmm,want", [r for r in MATRIX if r[0] != "cds"])
def test_lifecycle(seg, d, hhmm, want):
    from backend.api.algo.market_lifecycle import _enumerate_exchanges, _exchange_is_open
    entry = _enumerate_exchanges(today=d)["nse" if seg == "eq" else "mcx"]
    assert _exchange_is_open(entry, _at(d, hhmm)) is want
