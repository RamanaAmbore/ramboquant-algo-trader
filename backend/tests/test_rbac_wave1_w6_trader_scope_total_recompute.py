"""
RBAC Wave 1 / W6 re-verification — once the missing guards (see
`test_rbac_wave1_w6_positions_holdings_funds_nav_guards.py`) let
`token_payload`/role get populated for real, the pre-existing `trader`
horizontal-scoping branches in positions/holdings/funds ran for the
first real time. Per the plan's own flagged risk ("a latent bug in
logic that's never run before is a real risk once it starts running for
the first time under this fix"), this surfaced a SECOND, independent
bug in all three: the per-account summary/TOTAL figure was FILTERED
from the pre-existing (firm-wide) summary/rows list — which already
carried a TOTAL row/entry summed over EVERY account — rather than
REBUILT from only the trader's own scoped rows. A trader scoped to one
account out of two would therefore see their own correctly-scoped
per-account row, but a TOTAL figure that silently included the OTHER,
out-of-scope account's P&L/cash/margin too.

Each class below uses a concrete 2-account fixture (one assigned to the
test trader, one not) and asserts BOTH halves of the fix:
  1. the out-of-scope account's row is EXCLUDED entirely (not merely
     masked) from `rows`/`rows`-equivalent — the pre-existing, already-
     correct half of the behaviour;
  2. the TOTAL/summary figure for the SCOPED response equals the sum of
     ONLY the in-scope account(s) — the newly-fixed half.

`nav.py:_nav_scoped_accounts` is the one surface among these four that
did NOT have this bug (its TOTAL is built fresh, after scoping, from
the already-filtered `by_acct` dict) — included here only as a
regression/contrast check, not a fix-verification.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from backend.api.schemas import (
    PositionRow, PositionsResponse, PositionsSummaryRow,
    HoldingRow, HoldingsResponse, HoldingsSummaryRow,
)


# ---------------------------------------------------------------------------
# Positions — positions_helpers._apply_trader_scope
# ---------------------------------------------------------------------------

class TestPositionsTraderScopeTotalRecompute:
    @pytest.mark.asyncio
    async def test_other_account_row_excluded_and_total_recomputed(self):
        from backend.api.routes.positions_helpers import (
            _apply_trader_scope, build_summary_from_rows, build_symbol_summary_from_rows,
        )

        own_row = PositionRow(
            account="ZG0790", tradingsymbol="RELIANCE", exchange="NSE",
            product="MIS", quantity=10, average_price=2500.0, pnl=500.0,
            day_change_val=200.0,
        )
        other_row = PositionRow(
            account="DH6847", tradingsymbol="TCS", exchange="NSE",
            product="MIS", quantity=5, average_price=3500.0, pnl=9000.0,
            day_change_val=4000.0,
        )
        full_rows = [own_row, other_row]
        resp = PositionsResponse(
            rows=full_rows,
            summary=build_summary_from_rows(full_rows),
            symbol_summary=build_symbol_summary_from_rows(full_rows),
            refreshed_at="now",
            theoretical_daily_loss=12345.0,
        )
        # Sanity: the pre-scope TOTAL really does include both accounts.
        pre_total = next(s for s in resp.summary if s.account == "TOTAL")
        assert pre_total.pnl == pytest.approx(9500.0)

        with patch(
            "backend.api.routes.positions_helpers.user_scope_for_connection",
            new=AsyncMock(return_value=(["ZG0790"], [])),
        ):
            scoped = await _apply_trader_scope(resp, request=object())

        # (1) other account's row entirely excluded, not just masked.
        assert [r.account for r in scoped.rows] == ["ZG0790"]

        # (2) TOTAL recomputed from ONLY the scoped row — not the
        # firm-wide 9500.0 the pre-existing filter-based bug would have
        # kept. Compare against `build_summary_from_rows([own_row])`'s
        # own TOTAL rather than hand-computing `day_change_val` (which
        # goes through the baseline-diff SSOT, not the row's raw
        # `day_change_val` field) — this directly captures "recomputed
        # from only the scoped rows" without duplicating that formula.
        expected_total = next(
            s for s in build_summary_from_rows([own_row]) if s.account == "TOTAL"
        )
        scoped_total = next(s for s in scoped.summary if s.account == "TOTAL")
        assert scoped_total.pnl == pytest.approx(500.0)
        assert scoped_total.pnl == pytest.approx(expected_total.pnl)
        assert scoped_total.day_change_val == pytest.approx(expected_total.day_change_val)
        assert scoped_total.pnl != pytest.approx(pre_total.pnl), (
            "scoped TOTAL must differ from the pre-scope (firm-wide) "
            "TOTAL — otherwise the leak is still present"
        )

        # Per-account summary row is also scoped (not just TOTAL).
        acct_rows = [s for s in scoped.summary if s.account != "TOTAL"]
        assert [s.account for s in acct_rows] == ["ZG0790"]

        # symbol_summary stays correctly rebuilt (this half was already
        # correct before this fix — regression only).
        assert {s.tradingsymbol for s in scoped.symbol_summary} == {"RELIANCE", "TOTAL"}

        # theoretical_daily_loss is a firm-wide aggregate with no
        # per-account breakdown — must stay None for a trader (no
        # correct way to narrow it), never the unscoped firm-wide value.
        assert scoped.theoretical_daily_loss is None

    @pytest.mark.asyncio
    async def test_empty_assigned_accounts_sees_nothing(self):
        """Fail-safe: an empty assigned_accounts list means zero
        visibility, not the firm-wide fallback."""
        from backend.api.routes.positions_helpers import (
            _apply_trader_scope, build_summary_from_rows,
        )
        rows = [PositionRow(
            account="ZG0790", tradingsymbol="RELIANCE", exchange="NSE",
            product="MIS", quantity=10, average_price=2500.0, pnl=500.0,
        )]
        resp = PositionsResponse(rows=rows, summary=build_summary_from_rows(rows), refreshed_at="now")
        with patch(
            "backend.api.routes.positions_helpers.user_scope_for_connection",
            new=AsyncMock(return_value=([], [])),
        ):
            scoped = await _apply_trader_scope(resp, request=object())
        assert scoped.rows == []


# ---------------------------------------------------------------------------
# Holdings — holdings._scope_and_mask_holdings / _rebuild_holdings_summary_from_rows
# ---------------------------------------------------------------------------

class TestHoldingsTraderScopeTotalRecompute:
    @pytest.mark.asyncio
    async def test_other_account_row_excluded_and_total_recomputed(self):
        from backend.api.routes.holdings import (
            _scope_and_mask_holdings, _build_holdings_summary,
        )

        own_row = HoldingRow(
            account="ZG0790", tradingsymbol="INFY", exchange="NSE",
            quantity=10, average_price=1000.0, inv_val=10000.0, cur_val=11000.0,
            pnl=1000.0, pnl_percentage=10.0, day_change_val=300.0,
        )
        other_row = HoldingRow(
            account="DH6847", tradingsymbol="HDFC", exchange="NSE",
            quantity=5, average_price=2000.0, inv_val=10000.0, cur_val=19000.0,
            pnl=9000.0, pnl_percentage=90.0, day_change_val=4000.0,
        )
        full_rows = [own_row, other_row]
        summary = _build_holdings_summary(
            inv_by_account={"ZG0790": 10000.0, "DH6847": 10000.0},
            cur_by_account={"ZG0790": 11000.0, "DH6847": 19000.0},
            pnl_by_account={"ZG0790": 1000.0, "DH6847": 9000.0},
            dcv_by_account={"ZG0790": 300.0, "DH6847": 4000.0},
        )
        resp = HoldingsResponse(rows=full_rows, summary=summary, refreshed_at="now")
        pre_total = next(s for s in resp.summary if s.account == "TOTAL")
        assert pre_total.pnl == pytest.approx(10000.0)

        req = object()
        with patch(
            "backend.api.routes.holdings.resolve_role_from_connection", return_value="trader",
        ), patch(
            "backend.api.routes.holdings.normalise_role", return_value="trader",
        ), patch(
            "backend.api.routes.holdings.user_scope_for_connection",
            new=AsyncMock(return_value=(["ZG0790"], [])),
        ), patch(
            "backend.api.routes.holdings.should_mask_accounts", return_value=False,
        ):
            scoped = await _scope_and_mask_holdings(resp, req)

        assert [r.account for r in scoped.rows] == ["ZG0790"]
        scoped_total = next(s for s in scoped.summary if s.account == "TOTAL")
        assert scoped_total.pnl == pytest.approx(1000.0)
        assert scoped_total.cur_val == pytest.approx(11000.0)
        acct_rows = [s for s in scoped.summary if s.account != "TOTAL"]
        assert [s.account for s in acct_rows] == ["ZG0790"]


# ---------------------------------------------------------------------------
# Funds — funds._funds_scope_trader / _funds_rebuild_total_row
# ---------------------------------------------------------------------------

class TestFundsTraderScopeTotalRecompute:
    def test_other_account_row_excluded_and_total_recomputed(self):
        from backend.api.schemas import FundsResponse, FundsRow
        from backend.api.routes.funds import _funds_scope_trader

        own_row = FundsRow(
            account="ZG0790", cash=10000.0, avail_margin=8000.0,
            used_margin=2000.0, collateral=0.0, live_cash=10000.0,
            option_premium=500.0, available_funds=8000.0, available_cash=9500.0,
        )
        other_row = FundsRow(
            account="DH6847", cash=90000.0, avail_margin=72000.0,
            used_margin=18000.0, collateral=0.0, live_cash=90000.0,
            option_premium=4500.0, available_funds=72000.0, available_cash=85500.0,
        )
        pre_total = FundsRow(
            account="TOTAL", cash=100000.0, avail_margin=80000.0,
            used_margin=20000.0, collateral=0.0, live_cash=100000.0,
            option_premium=5000.0, available_funds=80000.0, available_cash=95000.0,
        )
        resp = FundsResponse(rows=[own_row, other_row, pre_total], refreshed_at="now")

        scoped = _funds_scope_trader(resp, allowed_set={"ZG0790"})

        accounts = [r.account for r in scoped.rows]
        assert accounts == ["ZG0790", "TOTAL"], (
            "exactly the scoped account plus a recomputed TOTAL — no "
            "out-of-scope row, and no leftover pre-existing firm-wide "
            "TOTAL"
        )
        total = next(r for r in scoped.rows if r.account == "TOTAL")
        # Recomputed from ONLY the scoped (own) row — not the firm-wide
        # 100000.0 the pre-existing filter-based bug would have kept.
        assert total.cash == pytest.approx(10000.0)
        assert total.avail_margin == pytest.approx(8000.0)
        assert total.available_funds == pytest.approx(8000.0)
        assert total.available_cash == pytest.approx(9500.0)

    def test_missing_vs_zero_preserved_when_every_scoped_row_is_none(self):
        """A field stays None (never a fabricated 0) when every scoped
        account's own value for it is genuinely missing — matches
        `_append_total_row`'s pre-existing null-unless-any-real rule."""
        from backend.api.schemas import FundsResponse, FundsRow
        from backend.api.routes.funds import _funds_scope_trader

        own_row = FundsRow(
            account="ZG0790", cash=10000.0, avail_margin=None,
            used_margin=None, collateral=None, live_cash=10000.0,
            option_premium=None,
        )
        resp = FundsResponse(rows=[own_row], refreshed_at="now")
        scoped = _funds_scope_trader(resp, allowed_set={"ZG0790"})
        total = next(r for r in scoped.rows if r.account == "TOTAL")
        assert total.avail_margin is None
        assert total.used_margin is None
        assert total.collateral is None
        assert total.cash == pytest.approx(10000.0)


# ---------------------------------------------------------------------------
# NAV by-account — contrast/regression only (this surface's TOTAL was
# already correctly rebuilt AFTER scoping; it did not have this bug).
# ---------------------------------------------------------------------------

class TestNavByAccountTraderScopeRegression:
    @pytest.mark.asyncio
    async def test_total_already_correctly_recomputed_from_scoped_accounts(self):
        from backend.api.routes.nav import NavController

        req = __import__("unittest.mock", fromlist=["MagicMock"]).MagicMock()
        req.state = __import__("unittest.mock", fromlist=["MagicMock"]).MagicMock()
        req.state.token_payload = {"role": "trader"}
        req.headers = {}

        snap = {
            "nav": 26750.0,
            "errors": [],
            "by_account": {
                "ZG0790": {"cash": 10500.0, "pos_m2m": 750.0, "holdings_mtm": 15000.0, "nav": 26250.0},
                "DH6847": {"cash": 500.0, "pos_m2m": 0.0, "holdings_mtm": 0.0, "nav": 500.0},
            },
        }
        with patch(
            "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=snap),
        ), patch(
            "backend.api.rbac.user_scope_for_connection",
            new=AsyncMock(return_value=(["ZG0790"], [])),
        ):
            resp = await NavController.nav_by_account.fn(self=None, request=req)

        assert len(resp.rows) == 1
        assert resp.total.nav == pytest.approx(26250.0, abs=0.01)
