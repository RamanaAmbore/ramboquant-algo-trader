"""#109 item 5: alert once per account/day when an EOD snapshot writes zero
positions rows for an account that holds positions."""
import asyncio
from datetime import date

import pytest

from backend.api.algo import daily_snapshot_alerts as al

HELD = [{"tradingsymbol": "GOLDM26DECFUT", "exchange": "MCX", "quantity": 2}]


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    al._ALERTED.clear()
    monkeypatch.setattr("backend.api.helpers.segment_cfg.snapshot_mid_session",
                        lambda e, m: False)
    sent = []
    monkeypatch.setattr("backend.shared.helpers.alert_utils.send_ntfy_alert",
                        lambda t, m, *a, **k: sent.append((t, m)))
    return sent


def test_count_cases():
    assert al.held_positions_unwritten(HELD, [], False) == 1
    assert al.held_positions_unwritten(HELD, [{"x": 1}], False) == 0
    assert al.held_positions_unwritten([{"tradingsymbol": "A", "quantity": 0}], [], False) == 0
    assert al.held_positions_unwritten([], [], False) == 0
    assert al.held_positions_unwritten(None, [], False) == 0


def test_mid_session_rows_not_counted(monkeypatch):
    monkeypatch.setattr("backend.api.helpers.segment_cfg.snapshot_mid_session",
                        lambda e, m: True)
    assert al.held_positions_unwritten(HELD, [], True) == 0


def test_alert_once_per_account_day_masked(_reset):
    d = date(2026, 12, 26)
    raw = {"positions": HELD}
    assert asyncio.run(al.alert_zero_row_snapshot("ZG0790", d, raw, [], False)) is True
    assert asyncio.run(al.alert_zero_row_snapshot("ZG0790", d, raw, [], False)) is False
    assert asyncio.run(al.alert_zero_row_snapshot("ZG0790", date(2026, 12, 27), raw, [], False)) is True
    assert len(_reset) == 2
    assert "ZG0790" not in _reset[0][1]


def test_no_alert_when_rows_written(_reset):
    assert asyncio.run(al.alert_zero_row_snapshot("ZG0790", date(2026, 12, 26),
                                                  {"positions": HELD}, [{"r": 1}], False)) is False
    assert _reset == []
