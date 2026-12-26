"""#110 R8: a failed or partial expiry scan is never quiet.

Characterised first: a scan exception logged one ERROR and returned (no
alert, no retry), and UNKNOWN-moneyness legs were mentioned only when no
other leg needed closing.
"""
import inspect
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import actions_live, expiry_escalation, expiry_scan_retry as sr


def _leg(sym, moneyness="ITM", exchange="MCX", acct="ZG0790", qty=2):
    return SimpleNamespace(account=acct, tradingsymbol=sym, exchange=exchange,
                           moneyness=moneyness, quantity=qty)


def _engine(results, positions=()):
    calls = []

    def scan():
        calls.append(1)
        out = results[min(len(calls), len(results)) - 1]
        if isinstance(out, Exception):
            raise out
        return out
    return SimpleNamespace(scan_positions=scan, state=SimpleNamespace(positions=list(positions))), calls


AGENT = SimpleNamespace(id=7, slug="expiry-day-mcx-itm-auto-close", name="x")
SHIM = SimpleNamespace(now=None)


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    yield
    expiry_escalation.reset_episodes()


@pytest.fixture
def records():
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        yield out


@pytest.mark.asyncio
async def test_scan_is_retried_and_a_later_success_is_quiet(records):
    legs = [_leg("GOLDM26DEC130000CE")]
    engine, calls = _engine([RuntimeError("positions timeout"), RuntimeError("again"), legs])
    assert await sr.scan_with_retry(engine, AGENT, SHIM, {"MCX"}, pause=0) == legs
    assert len(calls) == 3 and records == []


@pytest.mark.asyncio
async def test_three_failures_send_one_action_required_alert(records):
    engine, calls = _engine([RuntimeError("positions timeout")])
    assert await sr.scan_with_retry(engine, AGENT, SHIM, {"MCX"}, pause=0) is None
    assert len(calls) == sr.SCAN_ATTEMPTS == 3
    assert len(records) == 1 and records[0]["action_required"] is True
    assert "scan failed" in records[0]["title"].lower() and "MCX" in records[0]["body"]
    assert "positions timeout" in records[0]["body"]
    assert await sr.scan_with_retry(engine, AGENT, SHIM, {"MCX"}, pause=0) is None
    assert len(records) == 1  # same episode, same day: not repeated


@pytest.mark.asyncio
async def test_a_clean_first_scan_does_not_retry(records):
    engine, calls = _engine([[]])
    assert await sr.scan_with_retry(engine, AGENT, SHIM, {"MCX"}) == []
    assert len(calls) == 1 and records == []


def test_unknown_moneyness_legs_alert_even_when_other_legs_close(records):
    positions = [_leg("GOLDM26DEC130000CE"), _leg("GOLDM26DEC131000CE", "UNKNOWN"),
                 _leg("NIFTY26DEC24000CE", "UNKNOWN", exchange="NFO")]
    engine, _ = _engine([[]], positions)
    legs = sr.report_unknown_moneyness(AGENT, engine, SHIM, {"MCX"})
    assert [p.tradingsymbol for p in legs] == ["GOLDM26DEC131000CE"]
    assert len(records) == 1 and records[0]["action_required"] is True
    body = records[0]["body"]
    assert "UNKNOWN moneyness" in body and "GOLDM26DEC131000CE" in body
    assert "NIFTY" not in body and "ZG0790" not in body


def test_no_unknown_legs_is_quiet_and_a_broken_engine_never_raises(records):
    engine, _ = _engine([[]], [_leg("GOLDM26DEC130000CE")])
    assert sr.report_unknown_moneyness(AGENT, engine, SHIM, {"MCX"}) == []
    assert sr.report_unknown_moneyness(AGENT, SimpleNamespace(state=SimpleNamespace(
        positions=[object()])), SHIM, {"MCX"}) == []
    assert records == []


def test_the_close_action_uses_both_and_reports_before_the_empty_return():
    src = inspect.getsource(actions_live._action_live_expiry_auto_close)
    assert "await scan_with_retry(engine, agent, shim, exchanges_in_window)" in src
    assert "asyncio.to_thread(engine.scan_positions)" not in src
    report = src.index("report_unknown_moneyness(agent, engine, shim, exchanges_in_window, log=logger)")
    assert report < src.index("    if not to_close:")
