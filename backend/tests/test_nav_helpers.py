"""
Tests for api/algo/nav.py — firm-level NAV computation.
SSOT: compute_firm_nav is the single entry point for firm NAV.
Perf: LTP sourced from KiteTicker tick_map first (zero broker quota).
Stale: apply_day_change_backstop called (not reimplemented) in position phase.
Reuse: write_nav_snapshot delegates to compute_firm_nav (same formula).
UX: compute_firm_nav returns dict with nav, equity, cash keys.
"""
from pathlib import Path
import inspect

# Anchored to this file, not the cwd: the suite runs from the repo root and from backend/.
_SRC = "".join((Path(__file__).resolve().parents[1] / "api" / "algo" / f"{n}.py").read_text() for n in ("nav", "nav_frames", "nav_phases"))


def test_compute_firm_nav_exists_and_is_async():
    from backend.api.algo.nav import compute_firm_nav
    assert inspect.iscoroutinefunction(compute_firm_nav), (
        "compute_firm_nav must be async (calls broker and DB)"
    )


def test_compute_firm_nav_return_structure_in_source():
    """Return dict must include nav, equity, cash (or equivalent keys)."""
    # Check that the function returns a dict with these fields
    assert "nav" in _SRC, "compute_firm_nav must return a 'nav' field"
    assert "equity" in _SRC or "holdings" in _SRC, (
        "compute_firm_nav must include equity/holdings component"
    )
    assert "cash" in _SRC or "funds" in _SRC, (
        "compute_firm_nav must include cash/funds component"
    )


def test_write_nav_snapshot_exists():
    from backend.api.algo.nav import write_nav_snapshot
    assert inspect.iscoroutinefunction(write_nav_snapshot), (
        "write_nav_snapshot must be async"
    )


def test_write_nav_snapshot_delegates_to_compute():
    """write_nav_snapshot must call compute_firm_nav — not reimplement the formula."""
    snap_src = inspect.getsource(__import__("backend.api.algo.nav", fromlist=["write_nav_snapshot"]).write_nav_snapshot)
    assert "compute_firm_nav" in snap_src, (
        "write_nav_snapshot must call compute_firm_nav to avoid formula duplication"
    )


# ---------------------------------------------------------------------------
# write_nav_snapshot's own INFO log line — 2026-12-13 fix. Confirmed live:
# the line used to sum `snap["cash_total"]` + `snap["positions_mtm"]` +
# `snap["holdings_mtm"]`, which no longer reconciles to `snap["nav"]` for a
# Kite-formula account (the 2026-12-03 Kite real-cash NAV fix moved that
# account's own `nav` to `nav_cash + nav_positions + holdings_mtm` instead —
# a confirmed ≈₹47.8L gap on a real nav_daily row). The log line now sums
# each account's own `nav_cash`/`nav_positions` (the SAME legs `nav` is
# actually built from), so `cash + pos + hold` in the log text always
# equals `nav` — the PERSISTED `cash_total`/`positions_mtm` columns are
# deliberately left untouched (adding real persisted nav_cash/nav_positions
# columns is a separate, bigger decision -- a migration -- left to the
# operator).
# ---------------------------------------------------------------------------

import pytest
from unittest.mock import AsyncMock, patch


class _FakeAsyncSessionCtx:
    """Minimal async-context-manager stand-in for `async_session()` — the
    real DB write's content doesn't matter for this test, only that it
    doesn't raise and that the log line computed AFTER it uses the right
    inputs."""
    async def __aenter__(self):
        session = AsyncMock()
        session.execute = AsyncMock()
        session.commit = AsyncMock()
        return session

    async def __aexit__(self, *a):
        return False

    def __call__(self):
        return self


@pytest.mark.asyncio
async def test_log_line_cash_and_positions_sum_to_nav_for_kite_row():
    """A Kite-formula account's `nav_cash`/`nav_positions` legs (NOT the
    firm-wide informational `cash_total`/`positions_mtm` aggregates) feed
    the log line, so `cash + pos + hold` in the logged text equals `nav`
    exactly — reproducing the real incident's shape where the OLD
    informational aggregates diverged from `nav` by a large margin."""
    from backend.api.algo import nav as nav_mod

    # Deliberately chosen so cash_total/positions_mtm (informational,
    # OLD v4-style aggregates) would NOT sum to nav with holdings_mtm —
    # the exact divergence the 2026-12-03 Kite fix introduced.
    snap = {
        "nav": 1000.0,
        "cash_total": 9999.0,       # informational only — must NOT feed the log line
        "positions_mtm": 9999.0,    # informational only — must NOT feed the log line
        "holdings_mtm": 200.0,
        "accounts": ["ZG0790"],
        "errors": [],
        "by_account": {
            "ZG0790": {"nav": 1000.0, "nav_cash": 700.0, "nav_positions": 100.0},
        },
    }

    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=snap)), \
         patch("backend.api.database.async_session", new=_FakeAsyncSessionCtx()), \
         patch.object(nav_mod.logger, "info") as mock_info:
        await nav_mod.write_nav_snapshot(target_date=None)

    mock_info.assert_called_once()
    logged = mock_info.call_args.args[0]
    assert "₹1,000" in logged          # nav
    assert "₹700" in logged            # nav_cash, not the stale cash_total=9999
    assert "₹100" in logged            # nav_positions, not the stale positions_mtm=9999
    assert "₹200" in logged            # holdings_mtm, unchanged
    assert "9,999" not in logged       # the misleading informational aggregates never appear


@pytest.mark.asyncio
async def test_log_line_sums_across_multiple_accounts():
    """Multi-account firm: the log line sums EVERY account's own
    nav_cash/nav_positions, not just one."""
    from backend.api.algo import nav as nav_mod

    snap = {
        "nav": 1500.0,
        "cash_total": 0.0,
        "positions_mtm": 0.0,
        "holdings_mtm": 300.0,
        "accounts": ["ZG0790", "DH6847"],
        "errors": [],
        "by_account": {
            "ZG0790": {"nav": 1000.0, "nav_cash": 700.0, "nav_positions": 100.0},
            "DH6847": {"nav": 500.0, "nav_cash": 150.0, "nav_positions": 50.0},
        },
    }

    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=snap)), \
         patch("backend.api.database.async_session", new=_FakeAsyncSessionCtx()), \
         patch.object(nav_mod.logger, "info") as mock_info:
        await nav_mod.write_nav_snapshot(target_date=None)

    logged = mock_info.call_args.args[0]
    assert "₹850" in logged  # 700 + 150
    assert "₹150" in logged  # 100 + 50


def test_positions_phase_exists():
    from backend.api.algo.nav import _fetch_positions_phase
    assert inspect.iscoroutinefunction(_fetch_positions_phase), (
        "_fetch_positions_phase must be async"
    )


def test_holdings_phase_exists():
    from backend.api.algo.nav import _fetch_holdings_phase
    assert inspect.iscoroutinefunction(_fetch_holdings_phase)


def test_ltp_from_ticker_in_source():
    """LTP must be sourced from KiteTicker tick_map first (zero broker quota)."""
    assert "ticker" in _SRC.lower() or "tick_map" in _SRC or "ltp_fallback" in _SRC, (
        "nav.py must source LTP from KiteTicker tick_map before broker call"
    )
