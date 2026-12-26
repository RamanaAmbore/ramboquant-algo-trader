"""#123 (G13): a derivative leg whose symbol is missing from the loaded
instrument list must not vanish from the expiry scan without a trace.

Characterised first: `ExpiryEngine._fetch_option_positions` did
`if not inst: continue` with no log. A Dhan or Groww leg whose symbol does not
match the Kite-shaped list was dropped exactly like a cash-equity row, so the
scan read as clean. It now logs CRITICAL (like an unsupported exchange), once
per account and symbol per day, and keeps the leg on the engine for callers.
"""
from datetime import date
from unittest.mock import MagicMock

import pandas as pd
import pytest

from backend.api.algo import expiry_dropped_legs as dl
from backend.api.algo.expiry import ExpiryEngine

LISTED = "GOLDM26DEC130000CE"
UNLISTED = "GOLDM-29DEC2026-130000-CE"      # a symbol the Kite-shaped list does not hold
MCX_LIST = [{"tradingsymbol": LISTED, "instrument_type": "CE", "name": "GOLDM",
             "strike": 130000, "expiry": date(2026, 12, 29)}]


def _frame(rows):
    return pd.DataFrame(rows, columns=["account", "exchange", "tradingsymbol", "quantity", "product"])


def _engine(frames, mcx=None, nfo=None):
    eng = ExpiryEngine()
    eng._instruments_cache = {"MCX": MCX_LIST if mcx is None else mcx,
                              "NFO": [{"tradingsymbol": "X"}] if nfo is None else nfo}
    return eng, frames


@pytest.fixture(autouse=True)
def crit(monkeypatch):
    """CRITICAL lines the report wrote (the project logger does not propagate)."""
    dl.reset()
    log = MagicMock()
    monkeypatch.setattr(dl, "logger", log)
    yield lambda: [c.args[0] for c in log.critical.call_args_list]
    dl.reset()


def _scan(monkeypatch, eng, frames):
    monkeypatch.setattr("backend.api.algo.expiry.broker_apis.fetch_positions", lambda: frames)
    return eng._fetch_option_positions()


def test_unlisted_derivative_leg_is_logged_critical_and_kept(monkeypatch, crit):
    eng, frames = _engine([_frame([["DH1234", "MCX", UNLISTED, -10, "NRML"],
                                   ["ZG0790", "MCX", LISTED, -10, "NRML"]])])
    found = _scan(monkeypatch, eng, frames)
    assert [p.tradingsymbol for p in found] == [LISTED]
    lines = crit()
    assert len(lines) == 1 and UNLISTED in lines[0] and "MANUAL" in lines[0]
    assert "DH1234" not in lines[0]                     # account is masked
    assert eng._dropped_legs == [{"account": "DH1234", "symbol": UNLISTED,
                                  "exchange": "MCX", "qty": -10}]


def test_the_same_leg_is_critical_once_a_day_but_listed_on_every_scan(monkeypatch, crit):
    frames = [_frame([["DH1234", "NFO", "NIFTY-UNLISTED-CE", 50, "NRML"]])]
    for _ in range(3):
        eng, _f = _engine(frames)
        _scan(monkeypatch, eng, frames)
        assert len(eng._dropped_legs) == 1
    assert len(crit()) == 1


def test_cash_equity_rows_and_flat_rows_are_not_reported(monkeypatch, crit):
    eng, frames = _engine([_frame([["ZG0790", "NSE", "RELIANCE", 5, "CNC"],
                                   ["ZG0790", "BSE", "TCS", 5, "CNC"],
                                   ["DH1234", "MCX", UNLISTED, 0, "NRML"]])])
    assert _scan(monkeypatch, eng, frames) == []
    assert crit() == []
    assert eng._dropped_legs == []


def test_an_empty_instrument_list_is_left_to_the_blind_scan_checks(monkeypatch, crit):
    eng, frames = _engine([_frame([["DH1234", "MCX", UNLISTED, -10, "NRML"]])], mcx=[])
    monkeypatch.setattr(eng, "_load_instruments", lambda exchange: [])
    assert _scan(monkeypatch, eng, frames) == []
    assert crit() == []


def test_the_report_never_raises():
    dl.note_dropped_leg(object(), None, "MCX")           # no engine state, no row: swallowed
