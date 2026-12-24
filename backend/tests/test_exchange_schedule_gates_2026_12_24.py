"""GAP-29 (#25): CURRENCY gate (hours from currency_hours config) and NCO inside
the MCX gate, seeded idempotently at startup; every registry exchange resolves
to a gate."""
import types
from datetime import date, datetime, time
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.helpers import exchange_clock as ec
from backend.api.helpers import exchange_clock_holidays as ech
from backend.api.helpers import exchange_schedule_gates as egg
from backend.shared import exchanges as reg

_IST = ZoneInfo("Asia/Kolkata")
CFG = {"sessions": [{"start": "09:00", "end": "17:00"}]}


def _row(gate, exchanges, open_, close):
    return types.SimpleNamespace(
        gate=gate, date=None, weekdays=[0, 1, 2, 3, 4], open_time=open_, close_time=close,
        snapshot_time=None, snapshot_reset_time=time(8, 0), exchanges=exchanges,
        is_open=True, session_name="regular", source="system")


def _seeded_cache():
    cur = egg.currency_seed_row(CFG, time(8, 0))
    cache = [_row("NON-MCX", ["NSE", "BSE", "NFO", "BFO", "CDS"], time(8, 0), time(15, 30)),
             _row("MCX", ["MCX", "NCO"], time(8, 0), time(23, 30)),
             _row(cur["gate"], cur["exchanges"], cur["open_time"], cur["close_time"])]
    return cache


@pytest.fixture
def clock():
    old = ec._CACHE, ech._HOLIDAYS
    ec._CACHE = _seeded_cache()
    ech.set_holidays({})
    yield
    ec._CACHE, ech._HOLIDAYS = old


def _at(d, h, m=0):
    return patch.object(ec, "_now_ist", lambda: datetime(d.year, d.month, d.day, h, m, tzinfo=_IST))


def test_currency_row_hours_come_from_config_not_literals():
    row = egg.currency_seed_row(CFG, time(8, 0))
    assert row["gate"] == "CURRENCY"
    assert set(row["exchanges"]) == {"CDS", "BCD"}
    assert (row["open_time"], row["close_time"]) == (time(9, 0), time(17, 0))
    other = egg.currency_seed_row({"sessions": [{"start": "09:30", "end": "16:45"}]})
    assert (other["open_time"], other["close_time"]) == (time(9, 30), time(16, 45))
    assert row["snapshot_time"] is None and row["source"] == "system"


def test_no_config_invents_nothing():
    assert egg.currency_seed_row({}) is None


def test_every_registry_fo_exchange_resolves_to_a_gate(clock):
    for code in reg.CURRENCY_HOURS_EXCHANGES + reg.COMMODITY_EXCHANGES + ("NSE", "NFO", "BFO"):
        assert ec._exchange_to_gate(code) is not None, code


def test_cds_bcd_use_currency_gate_and_close_at_17(clock):
    assert ec._exchange_to_gate("CDS") == "CURRENCY"
    assert ec._exchange_to_gate("BCD") == "CURRENCY"
    d = date(2026, 12, 23)
    with _at(d, 16, 0):
        assert ec.is_exchange_open("CDS") is True and ec.is_exchange_open("BCD") is True
        assert ec.is_exchange_open("NSE") is False
    with _at(d, 17, 30):
        assert ec.is_exchange_open("CDS") is False and ec.is_exchange_open("BCD") is False


def test_nco_follows_mcx_gate(clock):
    assert ec._exchange_to_gate("NCO") == "MCX"
    with _at(date(2026, 12, 23), 20):
        assert ec.is_exchange_open("NCO") is True


def test_currency_gate_gets_nse_holiday_overlay(clock):
    hol = date(2026, 12, 25)
    ech.set_holidays({"NSE": {hol}})
    with _at(hol, 10):
        assert ec.is_exchange_open("CDS") is False


def test_currency_snapshot_is_lifecycle_owned(clock):
    d = date(2026, 12, 23)
    with _at(d, 17, 15):
        assert [r.gate for r in ec.sessions_with_snapshot_time_now()] == []


class _Rec:
    def __init__(self):
        self.calls = []

    async def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params))


@pytest.mark.asyncio
async def test_seed_is_idempotent_sql_and_never_overwrites():
    s = _Rec()
    with patch("backend.shared.helpers.utils.config", {"currency_hours": CFG}):
        await egg.seed_missing_gates(s, time(8, 0))
    ins, upd = s.calls
    assert "ON CONFLICT ON CONSTRAINT uq_exchange_schedule_gate_date_session DO NOTHING" in ins[0]
    assert ins[1]["gate"] == "CURRENCY" and ins[1]["exchanges"] == ["CDS", "BCD"]
    assert "source = 'system'" in upd[0] and "gate = 'MCX'" in upd[0] and "date IS NULL" in upd[0]
    assert "NCO" in upd[1]["wanted"]


def test_seed_and_warm_calls_the_gate_seed():
    import inspect
    assert "_egg.seed_missing_gates" in inspect.getsource(ec.seed_and_warm)
