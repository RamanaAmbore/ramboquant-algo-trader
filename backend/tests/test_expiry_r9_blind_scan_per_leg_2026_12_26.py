"""#110 R9: the blind-scan guard works per leg and honours frame flags.

Characterised first: one scanned leg on an exchange cleared every other gate
leg on it, so a second account whose frame was empty went unreported; and a
scan built on a stale / failed / circuit-open position frame looked fresh.
"""
import inspect
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import actions_live, expiry_escalation, expiry_frame_flags as ff
from backend.api.algo import expiry_scan_guard as sg

TODAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 22, 50, tzinfo=ZoneInfo("Asia/Kolkata"))
CE, PE = "GOLDM26DEC130000CE", "GOLDM26DEC129000PE"


def _row(sym, acct="ZG0790", qty=1):
    return {"exchange": "MCX", "tradingsymbol": sym, "quantity": qty, "account": acct}


def _scanned(sym, acct="ZG0790"):
    return SimpleNamespace(account=acct, tradingsymbol=sym, exchange="MCX")


def _shim(rows):
    return SimpleNamespace(position_rows=rows, now=NOW, segment_flags={})


def _engine(positions):
    return SimpleNamespace(state=SimpleNamespace(positions=list(positions)),
                           _instruments_cache={"MCX": [{"x": 1}]})


def _frame(account, **flags):
    return SimpleNamespace(attrs={"account": account, **flags})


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


def test_a_leg_of_another_account_missed_by_the_scan_is_reported(records):
    shim = _shim([_row(CE), _row(CE, acct="ZJ6294"), _row(PE)])
    findings = sg.blind_scan_findings(_engine([_scanned(CE), _scanned(PE)]), shim, {"MCX"})
    assert findings["MCX"]["legs"] == [{"account": "ZJ6294", "symbol": CE, "qty": 1}]
    assert findings["MCX"]["reason"] == "scan missed 1 of 3 expiring leg(s)"
    body = sg.report_blind_scan(None, _engine([_scanned(CE), _scanned(PE)]), shim, {"MCX"},
                                source="t")
    assert body and "ZJ6294" not in body and len(records) == 1


def test_a_missing_symbol_on_the_same_account_is_reported():
    findings = sg.blind_scan_findings(_engine([_scanned(CE)]), _shim([_row(CE), _row(PE)]), {"MCX"})
    assert [g["symbol"] for g in findings["MCX"]["legs"]] == [PE]


def test_every_gate_leg_scanned_is_consistent_and_none_scanned_keeps_its_reason():
    shim = _shim([_row(CE), _row(PE)])
    assert sg.blind_scan_findings(_engine([_scanned(CE), _scanned(PE)]), shim, {"MCX"}) == {}
    assert sg.blind_scan_findings(_engine([]), shim, {"MCX"})["MCX"]["reason"] == \
        "scan found no expiring leg"


def test_degraded_frames_lists_each_flagged_account():
    dfs = [_frame("ZG0790"), _frame("ZJ6294", stale=True, circuit_open=True),
           _frame("DH1234", fetch_failed=True), _frame("GR9", interval_skipped=True), None]
    assert ff.degraded_frames(dfs) == [("DH1234", ["fetch_failed"]), ("GR9", ["interval_skipped"]),
                                       ("ZJ6294", ["stale", "circuit_open"])]
    assert ff.degraded_frames([_frame("ZG0790")]) == [] and ff.degraded_frames(None) == []


def _eng(frames):
    return SimpleNamespace(_position_frames=frames)


def test_flagged_frames_send_one_action_required_alert(records):
    eng = _eng([_frame("ZG0790"), _frame("ZJ6294", stale=True)])
    assert ff.report_degraded_position_frames(None, eng, _shim([]), {"MCX"}) == [("ZJ6294", ["stale"])]
    assert len(records) == 1 and records[0]["action_required"] is True
    assert "stale" in records[0]["body"] and "ZJ6294" not in records[0]["body"]
    ff.report_degraded_position_frames(None, eng, _shim([]), {"MCX"})
    assert len(records) == 1


def test_fresh_frames_or_an_engine_without_frames_are_quiet(records):
    assert ff.report_degraded_position_frames(None, _eng([_frame("ZG0790")]), _shim([]), {"MCX"}) == []
    assert ff.report_degraded_position_frames(None, SimpleNamespace(), _shim([]), {"MCX"}) == []
    assert ff.report_degraded_position_frames(None, _eng(object()), _shim([]), {"MCX"}) == []
    assert records == []


def test_the_engine_keeps_the_frames_its_scan_read():
    from backend.api.algo.expiry import ExpiryEngine
    src = inspect.getsource(ExpiryEngine._fetch_option_positions)
    assert "raw_dfs = self._position_frames = broker_apis.fetch_positions()" in src


def test_the_close_action_checks_the_frames_after_the_blind_scan_guard():
    src = inspect.getsource(actions_live._action_live_expiry_auto_close)
    assert src.index("report_blind_scan(agent, engine, shim") < \
        src.index("report_degraded_position_frames(agent, engine, shim, exchanges_in_window)")
