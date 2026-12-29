"""#110 D4: the T-10 alert and the T+5 report list every leg that is not closed.

Characterised first: only HELD / OPEN / UNFILLED / CANCEL_FAILED rows were
listed, so a leg whose newest row was REJECTED, and a leg with no row at all,
were left out of both.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import expiry_escalation, expiry_terminal_legs as tl
from backend.api.algo import expiry_terminal_check as tc
from backend.api.algo.expiry_stale_hold import SUPERSEDED_MARK
from backend.api.background_tasks import expiry_watch
from backend.tests.expiry_report_helpers import morning, patch_hold_store

IST = ZoneInfo("Asia/Kolkata")
CLOSE = datetime(2026, 12, 29, 23, 55, tzinfo=IST).astimezone(timezone.utc)
CE, PE = "GOLDM26DEC130000CE", "GOLDM26DEC129000PE"
LEGACY_OPEN = ("HELD", "OPEN", "UNFILLED", "CANCEL_FAILED")


def _row(i, status, sym=CE, side="SELL", detail="", broker="B1", acct="ZG0790"):
    return SimpleNamespace(id=i, status=status, symbol=sym, account=acct, exchange="MCX",
                           transaction_type=side, quantity=2, filled_quantity=0,
                           detail=detail, broker_order_id=broker)


def _pos(sym=CE, residual=2, acct="ZG0790"):
    return SimpleNamespace(account=acct, tradingsymbol=sym, exchange="MCX", residual_qty=residual)


@pytest.fixture(autouse=True)
def _fresh():
    expiry_escalation.reset_episodes()
    yield
    expiry_escalation.reset_episodes()


@pytest.fixture
def records(monkeypatch):
    patch_hold_store(monkeypatch)
    out = []
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as lg:
        lg.critical.side_effect = lambda msg, extra=None: out.append(extra)
        yield out


async def _run(now, rows, scan=None):
    async def _fetch(_now):
        return rows
    sent = await tc.expiry_terminal_check_once(now, fetch_rows=_fetch, scan=scan,
                                               close_resolver=lambda e, d: CLOSE)
    await morning()      # the post report is delivered next morning
    return sent


def test_characterise_the_old_status_list_left_a_rejected_leg_out():
    assert "REJECTED" not in LEGACY_OPEN and not hasattr(tc, "OPEN_STATUSES")


@pytest.mark.parametrize("status,detail,is_open", [
    ("REJECTED", "", True), ("UNFILLED", "", True), ("HELD", "", True), ("OPEN", "", True),
    ("CANCEL_FAILED", "", True), ("CANCELLED", "chase #0 · killed by operator", True),
    ("CANCELLED", f"x · {SUPERSEDED_MARK} 2 (was HELD)", True),
    ("FILLED", "", False),
    ("CANCELLED", "x · auto-resolved by auto-release at t: position already flat/settled", False),
])
def test_newest_row_counts_open_unless_filled_or_settled_flat(status, detail, is_open):
    assert [r.id for r in tc.open_legs([_row(1, status, detail=detail)], "MCX")] == \
        ([1] if is_open else [])


def test_only_the_newest_row_of_a_leg_decides():
    rows = [_row(1, "REJECTED"), _row(2, "FILLED"), _row(3, "FILLED", sym=PE), _row(4, "REJECTED", sym=PE)]
    assert [r.id for r in tc.open_legs(rows, "MCX")] == [4]


def test_scan_legs_without_an_open_row_are_listed_as_no_order():
    open_rows = [_row(1, "REJECTED")]
    extra = tl.unstaged_scan_legs([_pos(CE), _pos(PE, residual=-3), _pos("X", residual=0)], open_rows)
    assert [(r.symbol, r.transaction_type, r.quantity, r.status, r.id) for r in extra] == \
        [(PE, "BUY", 3, tl.NO_ORDER, None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("delta,phase", [(timedelta(minutes=-9), "urgent"),
                                         (timedelta(minutes=6), "post")])
async def test_both_reports_list_rejected_and_unstaged_legs(records, delta, phase):
    async def scan(exchange, day):
        return [_pos(CE), _pos(PE, residual=-3)] if exchange == "MCX" else []
    assert await _run(CLOSE + delta, [_row(1, "REJECTED")], scan) == [f"terminal:{phase}:MCX"]
    body, title = records[0]["body"], records[0]["title"]
    assert "2 close leg(s)" in title
    assert "[REJECTED] order #1" in body and f"BUY 3 of 3 {PE} [{tl.NO_ORDER}] nothing staged" in body
    assert "ZG0790" not in body


@pytest.mark.asyncio
async def test_a_filled_row_with_residual_left_in_the_scan_is_still_listed(records):
    async def scan(exchange, day):
        return [_pos(CE, residual=1)] if exchange == "MCX" else []
    assert await _run(CLOSE - timedelta(minutes=9), [_row(1, "FILLED")], scan) == ["terminal:urgent:MCX"]
    assert f"SELL 1 of 1 {CE}" in records[0]["body"]


@pytest.mark.asyncio
async def test_a_failed_scan_keeps_the_row_list_and_says_so(records):
    async def scan(exchange, day):
        raise RuntimeError("positions down")
    assert await _run(CLOSE - timedelta(minutes=9), [_row(1, "REJECTED")], scan) == ["terminal:urgent:MCX"]
    assert "[REJECTED]" in records[0]["body"] and "Position scan failed" in records[0]["body"]


@pytest.mark.asyncio
async def test_nothing_open_and_nothing_scanned_is_quiet_and_no_scan_outside_a_window(records):
    calls = []

    async def scan(exchange, day):
        calls.append(exchange)
        return []
    assert await _run(CLOSE - timedelta(minutes=9), [_row(1, "FILLED")], scan) == []
    assert calls == ["MCX", "NFO"]  # the test resolver gives both exchanges this close
    assert await _run(CLOSE - timedelta(minutes=40), [_row(1, "REJECTED")], scan) == []
    assert calls == ["MCX", "NFO"] and records == []


@pytest.mark.asyncio
async def test_the_watch_loop_passes_the_scan_and_dev_never_scans():
    seen = {}

    async def _check(**kw):
        seen.update(kw)
        return []
    with patch.object(tc, "expiry_terminal_check_once", _check), \
            patch("backend.api.algo.expiry_deadman.expiry_deadman_check_once", _check), \
            patch("backend.api.algo.expiry_readiness.expiry_readiness_check_once", _check), \
            patch("backend.api.algo.expiry_readiness.expiry_release_halted_check_once", _check):
        await expiry_watch.expiry_watch_once()
    assert seen["scan"] is tl.prod_scan
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
            patch("backend.api.algo.expiry_deadman._scan_legs", side_effect=AssertionError("scanned")):
        assert await tl.prod_scan("MCX", CLOSE.date()) == []
