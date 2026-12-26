"""#110 R13: a lone expiring future is not a blind scan.

The blind-scan guard compares the gate's legs expiring today with the scan's
result. The scan lists expiring options only, so an account holding just an
expiring future always "missed" it and sent a false "scan blind" alert.
"""
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import expiry_escalation
from backend.api.algo import expiry_scan_guard as sg

TODAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 22, 50, tzinfo=ZoneInfo("Asia/Kolkata"))
FUT, CE = "GOLDM26DECFUT", "GOLDM26DEC130000CE"


def _row(sym, qty=1, exchange="MCX"):
    return {"exchange": exchange, "tradingsymbol": sym, "quantity": qty, "account": "ZG0790"}


def _shim(rows):
    return SimpleNamespace(position_rows=rows, now=NOW, segment_flags={})


def _engine(positions=()):
    return SimpleNamespace(state=SimpleNamespace(positions=list(positions)),
                           _instruments_cache={"MCX": [{"x": 1}], "NFO": [{"x": 1}]})


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol", return_value=TODAY):
        yield
    expiry_escalation.reset_episodes()


@pytest.fixture
def records():
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        yield out


def test_gate_legs_are_options_only():
    legs = sg.gate_open_legs_expiring_today(_shim([_row(FUT), _row(CE, qty=-2)]), "MCX")
    assert legs == [{"account": "ZG0790", "symbol": CE, "qty": -2}]


def test_lone_expiring_future_sends_no_blind_alert(records):
    assert sg.report_blind_scan(None, _engine(), _shim([_row(FUT)]), {"MCX"}, source="t") is None
    assert records == []


def test_an_option_the_scan_missed_is_still_blind_and_the_future_is_not_listed(records):
    body = sg.report_blind_scan(None, _engine(), _shim([_row(FUT), _row(CE)]), {"MCX"}, source="t")
    assert body and CE in body and FUT not in body
    assert len(records) == 1 and records[0]["action_required"] is True
