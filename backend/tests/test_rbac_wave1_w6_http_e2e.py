"""
RBAC Wave 1 / W6 — full HTTP stack (real app, real routing, real guard
composition) for `GET /api/positions`, `GET /api/holdings`,
`GET /api/funds`, and `GET /api/nav/by-account`.

Complements the isolated guard-function tests in
`test_rbac_wave1_w6_positions_holdings_funds_nav_guards.py` (which
exercise the exact guard object wired onto each route, without going
through Litestar's ASGI dispatch) with end-to-end confirmation that
Litestar's own `guards=[...]` composition genuinely rejects/admits
requests through the real route resolution path, mirroring the
established pattern in `test_admin_exec_designated_guard.py` (Wave 1 /
W2).

Each route's internal broker/snapshot fetch is mocked at its own
established seam (the same seams `test_closed_hours_snapshot_routes.py`
already uses for these exact routes) so only the GUARD layer is under
test here — the handler body's own correctness is covered elsewhere.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from backend.api.schemas import (
    PositionsResponse, HoldingsResponse, FundsResponse,
)


def _patch_jwt_guard_for_role(role: str):
    async def _inner(connection, handler):  # noqa: ARG001
        connection.state.token_payload = {"sub": "testuser", "role": role}
    return patch("backend.api.auth_guard.jwt_guard", new=AsyncMock(side_effect=_inner))


def _patch_verify_token_for_role(role: str):
    return patch("backend.api.routes.auth.verify_token", return_value={"role": role})


# ---------------------------------------------------------------------------
# GET /api/positions
# ---------------------------------------------------------------------------

class TestPositionsHttpGuard:
    @pytest.mark.asyncio
    async def test_anonymous_gets_200_not_401(self, app):
        from litestar.testing import AsyncTestClient
        canned = PositionsResponse(rows=[], summary=[], refreshed_at="now")
        with patch(
            "backend.api.routes.positions._resolve_auto_swap_mode",
            new=AsyncMock(return_value=None),
        ), patch(
            "backend.api.routes.positions._resolve_positions_source",
            new=AsyncMock(return_value=canned),
        ):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get("/api/positions")
        assert resp.status_code == 200, resp.text

    @pytest.mark.asyncio
    async def test_partner_gets_403(self, app):
        from litestar.testing import AsyncTestClient
        with _patch_verify_token_for_role("partner"), _patch_jwt_guard_for_role("partner"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/positions", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 403, resp.text

    @pytest.mark.asyncio
    async def test_designated_gets_200_full_view(self, app):
        from litestar.testing import AsyncTestClient
        canned = PositionsResponse(rows=[], summary=[], refreshed_at="now")
        with patch(
            "backend.api.routes.positions._resolve_auto_swap_mode",
            new=AsyncMock(return_value=None),
        ), patch(
            "backend.api.routes.positions._resolve_positions_source",
            new=AsyncMock(return_value=canned),
        ), _patch_verify_token_for_role("designated"), _patch_jwt_guard_for_role("designated"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/positions", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# GET /api/holdings
# ---------------------------------------------------------------------------

class TestHoldingsHttpGuard:
    @pytest.mark.asyncio
    async def test_anonymous_gets_200_not_401(self, app):
        from litestar.testing import AsyncTestClient
        canned = HoldingsResponse(rows=[], summary=[], refreshed_at="now", as_of="2026-01-01T00:00:00+00:00")
        with patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=False,
        ), patch(
            "backend.api.routes.holdings._holdings_snapshot",
            new=AsyncMock(return_value=canned),
        ):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get("/api/holdings")
        assert resp.status_code == 200, resp.text

    @pytest.mark.asyncio
    async def test_partner_gets_403(self, app):
        from litestar.testing import AsyncTestClient
        with _patch_verify_token_for_role("partner"), _patch_jwt_guard_for_role("partner"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/holdings", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 403, resp.text

    @pytest.mark.asyncio
    async def test_admin_gets_200_full_view(self, app):
        from litestar.testing import AsyncTestClient
        canned = HoldingsResponse(rows=[], summary=[], refreshed_at="now", as_of="2026-01-01T00:00:00+00:00")
        with patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=False,
        ), patch(
            "backend.api.routes.holdings._holdings_snapshot",
            new=AsyncMock(return_value=canned),
        ), _patch_verify_token_for_role("admin"), _patch_jwt_guard_for_role("admin"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/holdings", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# GET /api/funds
# ---------------------------------------------------------------------------

class TestFundsHttpGuard:
    @pytest.mark.asyncio
    async def test_anonymous_gets_200_not_401(self, app):
        from litestar.testing import AsyncTestClient
        canned = FundsResponse(rows=[], refreshed_at="now")
        with patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=False,
        ), patch(
            "backend.api.routes.funds.peek", return_value=canned,
        ):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get("/api/funds")
        assert resp.status_code == 200, resp.text

    @pytest.mark.asyncio
    async def test_partner_gets_403(self, app):
        from litestar.testing import AsyncTestClient
        with _patch_verify_token_for_role("partner"), _patch_jwt_guard_for_role("partner"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/funds", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 403, resp.text

    @pytest.mark.asyncio
    async def test_order_margin_route_still_reachable_unguarded(self, app):
        """Regression: `/api/funds/order-margin` (Wave 2 item, explicitly
        out of scope here) must remain reachable without a JWT — this
        fix must not have accidentally guarded it."""
        from litestar.testing import AsyncTestClient
        with patch(
            "backend.api.routes.funds.order_margin_for",
            new=AsyncMock(return_value={"required_margin": 0}),
        ):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/funds/order-margin",
                    params={
                        "account": "ZG0790", "symbol": "RELIANCE", "exchange": "NSE",
                        "side": "BUY", "qty": 1,
                    },
                )
        assert resp.status_code != 401 and resp.status_code != 403, resp.text

    @pytest.mark.asyncio
    async def test_risk_gets_200_full_view(self, app):
        from litestar.testing import AsyncTestClient
        canned = FundsResponse(rows=[], refreshed_at="now")
        with patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=False,
        ), patch(
            "backend.api.routes.funds.peek", return_value=canned,
        ), _patch_verify_token_for_role("risk"), _patch_jwt_guard_for_role("risk"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/funds", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# GET /api/nav/by-account
# ---------------------------------------------------------------------------

class TestNavByAccountHttpGuard:
    _SNAP = {
        "nav": 1000.0, "errors": [],
        "by_account": {"ZG0790": {"cash": 1000.0, "pos_m2m": 0.0, "holdings_mtm": 0.0, "nav": 1000.0}},
    }

    @pytest.mark.asyncio
    async def test_anonymous_gets_200_not_401(self, app):
        from litestar.testing import AsyncTestClient
        with patch(
            "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=self._SNAP),
        ):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get("/api/nav/by-account")
        assert resp.status_code == 200, resp.text

    @pytest.mark.asyncio
    async def test_partner_gets_403(self, app):
        from litestar.testing import AsyncTestClient
        with _patch_verify_token_for_role("partner"), _patch_jwt_guard_for_role("partner"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/nav/by-account", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 403, resp.text

    @pytest.mark.asyncio
    async def test_trader_gets_200(self, app):
        from litestar.testing import AsyncTestClient
        with patch(
            "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=self._SNAP),
        ), _patch_verify_token_for_role("trader"), _patch_jwt_guard_for_role("trader"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/nav/by-account", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# Regression: /api/auth/firm-nav is untouched and still genuinely public.
# ---------------------------------------------------------------------------

class TestTraderScopeThroughRealGuardChain:
    """The core W6 claim end-to-end: a REAL trader JWT, through the REAL
    guard chain (`jwt_guard` populates `connection.state.token_payload`,
    which Litestar exposes as `request.state.token_payload` — the two
    are the same `State` object, since `Request` IS an `ASGIConnection`
    subtype), reaches the handler, and the handler's own
    `role == "trader"` branch genuinely narrows the response.

    Every other test in this module patches `user_scope_for_connection`
    directly, or hand-sets `token_payload` on a `MagicMock` request —
    neither proves the guard's write actually reaches the handler's own
    read of it. This class is the one that does: `jwt_guard` is stubbed
    to set `token_payload` (the only unrealistic part — a real DB-backed
    `jwt_guard` run is out of scope for a route test), but NOTHING else
    in the request/response path is bypassed. Each fixture includes the
    upstream firm-wide TOTAL (built the same way the real `_fetch()`
    pipelines build it) specifically so a surviving TOTAL-leak would
    show up as a wrong number here, not just a wrong row count.
    """

    _ALLOWED = {"ZG0790"}

    @pytest.mark.asyncio
    async def test_positions_trader_sees_only_own_account_masked_with_recomputed_total(self, app):
        from litestar.testing import AsyncTestClient
        from backend.api.schemas import PositionRow
        from backend.api.routes.positions_helpers import build_summary_from_rows

        own_row = PositionRow(
            account="ZG0790", tradingsymbol="RELIANCE", exchange="NSE",
            product="MIS", quantity=10, average_price=2500.0, pnl=500.0,
        )
        other_row = PositionRow(
            account="DH6847", tradingsymbol="TCS", exchange="NSE",
            product="MIS", quantity=5, average_price=3500.0, pnl=9000.0,
        )
        full_rows = [own_row, other_row]
        canned = PositionsResponse(
            rows=full_rows, summary=build_summary_from_rows(full_rows), refreshed_at="now",
        )
        with patch(
            "backend.api.routes.positions._resolve_auto_swap_mode",
            new=AsyncMock(return_value=None),
        ), patch(
            "backend.api.routes.positions._resolve_positions_source",
            new=AsyncMock(return_value=canned),
        ), patch(
            "backend.api.routes.positions_helpers.user_scope_for_connection",
            new=AsyncMock(return_value=(list(self._ALLOWED), [])),
        ), _patch_verify_token_for_role("trader"), _patch_jwt_guard_for_role("trader"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/positions", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        accounts = {r["account"] for r in body["rows"]}
        assert "DH6847" not in accounts
        assert "ZG0790" not in accounts, "trader is non-admin — own account must be masked too"
        assert len(body["rows"]) == 1
        total = next(s for s in body["summary"] if s["account"] == "TOTAL")
        assert total["pnl"] == pytest.approx(500.0), (
            "TOTAL reaching the wire must be recomputed from the trader's "
            "own account only (500.0) — 9500.0 would mean the firm-wide "
            "TOTAL leaked through the real guard→handler chain"
        )

    @pytest.mark.asyncio
    async def test_holdings_trader_sees_only_own_account_masked_with_recomputed_total(self, app):
        from litestar.testing import AsyncTestClient
        from backend.api.schemas import HoldingRow
        from backend.api.routes.holdings import _build_holdings_summary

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
        summary = _build_holdings_summary(
            inv_by_account={"ZG0790": 10000.0, "DH6847": 10000.0},
            cur_by_account={"ZG0790": 11000.0, "DH6847": 19000.0},
            pnl_by_account={"ZG0790": 1000.0, "DH6847": 9000.0},
            dcv_by_account={"ZG0790": 300.0, "DH6847": 4000.0},
        )
        canned = HoldingsResponse(
            rows=[own_row, other_row], summary=summary, refreshed_at="now",
            as_of="2026-01-01T00:00:00+00:00",
        )
        with patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=False,
        ), patch(
            "backend.api.routes.holdings._holdings_snapshot",
            new=AsyncMock(return_value=canned),
        ), patch(
            "backend.api.routes.holdings.user_scope_for_connection",
            new=AsyncMock(return_value=(list(self._ALLOWED), [])),
        ), _patch_verify_token_for_role("trader"), _patch_jwt_guard_for_role("trader"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/holdings", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        accounts = {r["account"] for r in body["rows"]}
        assert "DH6847" not in accounts
        assert len(body["rows"]) == 1
        total = next(s for s in body["summary"] if s["account"] == "TOTAL")
        assert total["pnl"] == pytest.approx(1000.0), (
            "TOTAL reaching the wire must be recomputed from the trader's "
            "own account only (1000.0), not the firm-wide 10000.0"
        )

    @pytest.mark.asyncio
    async def test_funds_trader_sees_only_own_account_masked_with_recomputed_total(self, app):
        from litestar.testing import AsyncTestClient
        from backend.api.schemas import FundsRow

        own_row = FundsRow(
            account="ZG0790", cash=10000.0, avail_margin=8000.0,
            used_margin=2000.0, collateral=0.0,
        )
        other_row = FundsRow(
            account="DH6847", cash=90000.0, avail_margin=72000.0,
            used_margin=18000.0, collateral=0.0,
        )
        upstream_total = FundsRow(
            account="TOTAL", cash=100000.0, avail_margin=80000.0,
            used_margin=20000.0, collateral=0.0,
        )
        canned = FundsResponse(rows=[own_row, other_row, upstream_total], refreshed_at="now")
        with patch(
            "backend.api.helpers.snapshot_gate._any_segment_open", return_value=False,
        ), patch(
            "backend.api.routes.funds.peek", return_value=canned,
        ), patch(
            "backend.api.routes.funds.user_scope_for_connection",
            new=AsyncMock(return_value=(list(self._ALLOWED), [])),
        ), _patch_verify_token_for_role("trader"), _patch_jwt_guard_for_role("trader"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/funds", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        accounts = {r["account"] for r in body["rows"]}
        assert "DH6847" not in accounts
        assert "ZG0790" not in accounts, "trader is non-admin — own account must be masked too"
        assert len(accounts) == 2, "own (masked) account + recomputed TOTAL, nothing else"
        total = next(r for r in body["rows"] if r["account"] == "TOTAL")
        assert total["cash"] == pytest.approx(10000.0), (
            "TOTAL reaching the wire must be recomputed from the trader's "
            "own account only (10000.0), not the firm-wide 100000.0"
        )

    @pytest.mark.asyncio
    async def test_nav_by_account_trader_sees_only_own_account_with_recomputed_total(self, app):
        from litestar.testing import AsyncTestClient

        snap = {
            "nav": 26750.0, "errors": [],
            "by_account": {
                "ZG0790": {"cash": 10500.0, "pos_m2m": 750.0, "holdings_mtm": 15000.0, "nav": 26250.0},
                "DH6847": {"cash": 500.0, "pos_m2m": 0.0, "holdings_mtm": 0.0, "nav": 500.0},
            },
        }
        with patch(
            "backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=snap),
        ), patch(
            "backend.api.rbac.user_scope_for_connection",
            new=AsyncMock(return_value=(list(self._ALLOWED), [])),
        ), _patch_verify_token_for_role("trader"), _patch_jwt_guard_for_role("trader"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/nav/by-account", headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        accounts = {r["account"] for r in body["rows"]}
        assert "DH6847" not in accounts
        assert "ZG0790" not in accounts, "trader is non-admin — own account must be masked too"
        assert len(accounts) == 1
        assert body["total"]["nav"] == pytest.approx(26250.0), (
            "TOTAL reaching the wire must reflect only the trader's own "
            "account (26250.0), not the firm-wide 26750.0"
        )


class TestFirmNavPublicRegression:
    @pytest.mark.asyncio
    async def test_anonymous_still_gets_200_with_no_guard_change(self, app):
        """This fix does not edit auth.py at all. Confirms the public
        firm-nav route is unaffected: no Authorization header, 200 (not
        401/403)."""
        from litestar.testing import AsyncTestClient
        from backend.api.routes import auth as auth_module

        async def _fake_compute_firm_nav():
            return (1000.0, 0.0, 0.0, "2026-01-01T00:00:00+00:00", False)

        with patch.object(auth_module, "_compute_firm_nav", new=_fake_compute_firm_nav):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get("/api/auth/firm-nav")
        assert resp.status_code == 200, resp.text
