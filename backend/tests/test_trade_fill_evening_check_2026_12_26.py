"""#109 item 2: same-evening read-only trade_fills vs broker trades snapshot."""
import asyncio
import json
from datetime import date

import pytest

from backend.api.algo import trade_fill_evening_check as ck


def _p(tid):
    return json.dumps({"trade_id": tid})


def test_snapshot_trade_ids_masks_and_skips_idless():
    out = ck.snapshot_trade_ids([("ZG0790", _p("1")), ("ZG0790", _p("2")),
                                 ("ZG0790", json.dumps({"x": 1})), ("ZG0790", "not json")])
    assert list(out.values()) == [{"1", "2"}]
    assert "ZG0790" not in out


def test_missing_fills_diff():
    snap = {"Z1####": {"1", "2", "3"}, "Z2####": {"9"}}
    stored = {"Z1####": {"1", "3"}, "Z2####": {"9"}, "Z3####": {"5"}}
    assert ck.missing_fills(snap, stored) == {"Z1####": 1}
    assert ck.missing_fills({}, stored) == {}


def test_alert_once_per_session_and_no_alert_when_clean(monkeypatch):
    ck._ALERTED.clear()
    sent = []
    monkeypatch.setattr("backend.shared.helpers.alert_utils.send_ntfy_alert",
                        lambda t, m, *a, **k: sent.append(m))
    state = {"snap": {"Z1####": {"1", "2"}}, "stored": {"Z1####": {"1"}}}

    async def load(_d):
        return state["snap"], state["stored"]
    monkeypatch.setattr(ck, "_load", load)
    d = date(2026, 12, 26)
    assert asyncio.run(ck.alert_fill_drift(d)) == 1
    assert asyncio.run(ck.alert_fill_drift(d)) == 1
    assert len(sent) == 1
    state["stored"] = {"Z1####": {"1", "2"}}
    assert asyncio.run(ck.alert_fill_drift(date(2026, 12, 27))) == 0
    assert len(sent) == 1


def test_load_error_is_swallowed(monkeypatch):
    async def boom(_d):
        raise RuntimeError("db")
    monkeypatch.setattr(ck, "_load", boom)
    assert asyncio.run(ck.alert_fill_drift(date(2026, 12, 26))) == 0
