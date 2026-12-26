"""#113 (G3): a failed or empty instruments load must not read as all clear.

Characterisation first: `ExpiryEngine._load_instruments` returns [] when the
broker raises, and the scan then finds nothing. The guard turns "the gate
rows show an open leg expiring today, the scan found none" into one critical
action-required alert per episode.
"""
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api.algo import expiry_escalation, expiry_scan_guard
from backend.api.algo.expiry import ExpiryEngine

TODAY = date(2026, 12, 31)
NOW = datetime(2026, 12, 31, 22, 56)
SYM = "GOLD26DEC130000CE"


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol",
               side_effect=lambda s: TODAY if s.startswith("GOLD") else None):
        yield
    expiry_escalation.reset_episodes()


def _shim(rows):
    return SimpleNamespace(position_rows=rows, now=NOW, segment_flags={})


def _row(qty=1, exchange="MCX", sym=SYM):
    return {"exchange": exchange, "tradingsymbol": sym, "quantity": qty, "account": "ZG0790"}


def _engine(positions=(), cache=None):
    return SimpleNamespace(state=SimpleNamespace(positions=list(positions)),
                           _instruments_cache=cache if cache is not None else {})


@pytest.fixture
def records():
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        yield out


def test_characterise_load_instruments_swallows_a_broker_failure():
    broker = SimpleNamespace(instruments=lambda exch: (_ for _ in ()).throw(RuntimeError("down")))
    with patch("backend.brokers.registry.get_market_data_broker", return_value=broker):
        assert ExpiryEngine()._load_instruments("MCX") == []


def test_gate_leg_with_empty_instruments_sends_one_critical_alert(records):
    body = expiry_scan_guard.report_blind_scan(
        SimpleNamespace(id=7, name="mcx close"), _engine(), _shim([_row()]), {"MCX"},
        source="t")
    assert body and "instruments list failed to load or is empty" in body
    assert SYM in body and "ZG0790" not in body
    assert len(records) == 1
    x = records[0]
    assert x["action_required"] is True and x["alert_event"] == "agent_close_hold"
    assert x["agent_id"] == 7 and "alert" in x["tags"]


def test_same_episode_alerts_once_but_still_reports(records):
    for _ in range(3):
        assert expiry_scan_guard.report_blind_scan(
            None, _engine(), _shim([_row()]), {"MCX"}, source="t")
    assert len(records) == 1


def test_new_day_is_a_new_episode(records):
    expiry_escalation.send_expiry_action_alert("t", "b", episode="e", now=NOW)
    expiry_escalation.send_expiry_action_alert("t", "b", episode="e", now=NOW)
    expiry_escalation.send_expiry_action_alert(
        "t", "b", episode="e", now=datetime(2027, 1, 1, 9, 0))
    assert len(records) == 2


def test_instruments_loaded_but_scan_found_none_is_still_blind(records):
    body = expiry_scan_guard.report_blind_scan(
        None, _engine(cache={"MCX": [{"tradingsymbol": "X"}]}), _shim([_row()]), {"MCX"},
        source="t")
    assert "scan found no expiring leg" in body
    assert len(records) == 1


def test_scan_that_found_the_leg_is_not_blind(records):
    pos = SimpleNamespace(exchange="MCX", tradingsymbol=SYM, account="ZG0790")  # R9: per leg
    assert expiry_scan_guard.report_blind_scan(
        None, _engine([pos], {"MCX": [1]}), _shim([_row()]), {"MCX"}, source="t") is None
    assert records == []


@pytest.mark.parametrize("rows", [
    [],                                   # nothing held
    [_row(qty=0)],                        # flat row: nothing to close
    [_row(exchange="NFO")],               # other exchange
    [_row(sym="CRUDEOIL27JAN5000CE")],    # not expiring today
    [_row(sym="GOLDBEES")],               # not a derivative
])
def test_no_open_gate_leg_expiring_today_means_no_alert(records, rows):
    assert expiry_scan_guard.report_blind_scan(
        None, _engine(), _shim(rows), {"MCX"}, source="t") is None
    assert records == []


def test_only_the_blind_exchange_is_reported(records):
    nfo = SimpleNamespace(exchange="NFO", tradingsymbol="NIFTY26DEC25000CE", account="ZG0790")
    with patch("backend.api.algo.grammar._real_expiry_date_for_symbol", return_value=TODAY):
        f = expiry_scan_guard.blind_scan_findings(
            _engine([nfo], {"NFO": [1]}),
            _shim([_row(), _row(exchange="NFO", sym="NIFTY26DEC25000CE")]), {"MCX", "NFO"})
    assert list(f) == ["MCX"]


@pytest.mark.asyncio
async def test_preclose_alert_section_reports_blind_instead_of_none(records):
    from backend.api.algo import agent_engine_rich_alert as ra

    async def _empty(exchange):
        return None, []
    with patch.object(ra, "_v2_expiry_scan_and_render", _empty):
        text = await ra._v2_expiry_preclose_alert_section(
            {"position_rows": [_row()], "now": NOW}, "MCX")
        clean = await ra._v2_expiry_preclose_alert_section({"position_rows": [], "now": NOW}, "MCX")
    assert text and "BLIND" in text and clean is None
    assert len(records) == 1


@pytest.mark.asyncio
async def test_auto_close_action_alerts_on_blind_scan(records):
    from backend.api.algo import actions_live

    class _Eng:
        def __init__(self, **kw):
            self.state = SimpleNamespace(positions=[], closed=[], failed=[], total_slippage=0)
            self._instruments_cache = {}

        def scan_positions(self):
            return []

    async def _items():
        return []
    ctx = {"position_rows": [_row()], "now": NOW}
    with patch("backend.api.algo.expiry.ExpiryEngine", _Eng), \
         patch("backend.api.algo.grammar_tokens.metric_is_expiry_preclose_alert_window."
               "_expiry_preclose_exchanges", return_value={"MCX"}), \
         patch("backend.api.algo.derivatives._load_instruments_items", _items):
        await actions_live._action_live_expiry_auto_close(
            SimpleNamespace(id=1, slug="expiry-day-mcx-itm-auto-close", name="x"),
            ctx, {"exchange": "MCX"})
    assert len(records) == 1 and "BLIND" in records[0]["body"]
