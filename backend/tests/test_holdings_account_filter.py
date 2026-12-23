"""Tests for the ?account= filter on GET /api/holdings
(`holdings._filter_holdings_by_account`), run offline on real response structs.

The same four behaviours used to be checked against the live dev server; that
version is backend/tests/live/live_holdings_account_filter.py (not collected
by the default run). Here the pure function is driven with built-in data, so
the test is deterministic and needs no network.
"""
from __future__ import annotations

import msgspec
import pytest

from backend.api.routes.holdings import _build_holdings_summary, _filter_holdings_by_account
from backend.api.schemas import HoldingRow, HoldingsResponse

_RAW = [
    # (account, symbol, inv, cur, pnl, day_change_val)
    ("AC0001", "INFY", 15000.0, 15600.0, 600.0, 100.0),
    ("AC0001", "TCS", 17000.0, 17250.0, 250.0, 50.0),
    ("AC0002", "ITC", 40000.0, 41000.0, 1000.0, -200.0),
    ("AC0003", "SBIN", 8000.0, 8100.0, 100.0, 30.0),
]


def _response() -> HoldingsResponse:
    rows = [
        HoldingRow(account=a, tradingsymbol=s, exchange="NSE", quantity=10,
                   average_price=inv / 10, inv_val=inv, cur_val=cur, pnl=pnl,
                   pnl_percentage=pnl / inv * 100.0, day_change_val=dcv)
        for a, s, inv, cur, pnl, dcv in _RAW
    ]
    by = lambda i: {a: sum(r[i] for r in _RAW if r[0] == a) for a in {r[0] for r in _RAW}}  # noqa: E731
    summary = _build_holdings_summary(by(2), by(3), by(4), by(5))
    return HoldingsResponse(rows=rows, summary=summary, refreshed_at="2026-12-23T10:00:00Z")


ACCOUNTS = sorted({r[0] for r in _RAW})


@pytest.mark.parametrize("acct", ACCOUNTS)
def test_account_filter_isolates_rows(acct):
    """Each per-account filtered response contains only that account's rows."""
    out = _filter_holdings_by_account(_response(), acct, msgspec)
    assert out.rows, f"{acct}: expected rows"
    other = [r.account for r in out.rows if r.account != acct]
    assert other == [], f"?account={acct}: rows from other accounts: {other}"
    expected = [r for r in _RAW if r[0] == acct]
    assert len(out.rows) == len(expected)


def test_account_filter_is_case_insensitive_and_trims():
    out = _filter_holdings_by_account(_response(), "  ac0002 ", msgspec)
    assert [r.tradingsymbol for r in out.rows] == ["ITC"]


def test_no_filter_returns_all_accounts():
    """Without ?account= every account's rows are present (None and empty string)."""
    full = _response()
    for param in (None, ""):
        out = _filter_holdings_by_account(full, param, msgspec)
        assert len(out.rows) == len(full.rows) == len(_RAW), (param, len(out.rows))
        assert {r.account for r in out.rows} == set(ACCOUNTS)


@pytest.mark.parametrize("acct", ACCOUNTS)
def test_summary_total_rebuilt_for_single_account(acct):
    """Filtering to one account yields its summary row plus a TOTAL equal to it."""
    out = _filter_holdings_by_account(_response(), acct, msgspec)
    acct_rows = [s for s in out.summary if s.account == acct]
    total_rows = [s for s in out.summary if s.account == "TOTAL"]
    assert len(acct_rows) == 1, f"No summary row for {acct}"
    assert len(total_rows) == 1, f"No TOTAL summary row when filtering by {acct}"
    src, tot = acct_rows[0], total_rows[0]
    assert abs(src.inv_val - tot.inv_val) < 0.01, (tot.inv_val, src.inv_val)
    assert abs(src.cur_val - tot.cur_val) < 0.01, (tot.cur_val, src.cur_val)
    assert abs(src.day_change_val - tot.day_change_val) < 0.01


def test_unknown_account_yields_empty_rows_and_summary():
    out = _filter_holdings_by_account(_response(), "NOPE", msgspec)
    assert out.rows == [] and out.summary == []
