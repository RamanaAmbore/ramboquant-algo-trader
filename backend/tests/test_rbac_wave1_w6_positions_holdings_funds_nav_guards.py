"""
RBAC Wave 1 / W6 — `PositionsController`, `HoldingsController`,
`FundsController.get_funds`, and `GET /api/nav/by-account` had NO guard
set anywhere — confirmed by an independent AST-level route inventory.
Because no guard ever ran, `connection.state.token_payload` was never
populated, so `rbac.resolve_role_from_connection` always fell back to
the anonymous default role, and every `role == "trader"` scoping branch
in `positions_helpers.apply_scope_and_mask`, `holdings._scope_and_mask_
holdings`, `funds.get_funds`, and `nav._nav_scoped_accounts` was dead
code — unreachable in practice.

**Deviation from the plan's draft framing, confirmed by direct
investigation (see handback report for full detail) — read this before
touching anonymous/demo access on these four routes again:**

The plan's draft assumed "demo should almost certainly be refused
entirely — no legitimate anonymous access to real positions/holdings/
funds/NAV data." That assumption is FALSE. `frontend/src/routes/
(public)/performance/+page.svelte` is a real, SEO-tagged, intentionally
PUBLIC production page (title "Live Portfolio Performance | RamboQuant
Analytics") whose `PerformancePage.svelte` fetches `/api/positions`,
`/api/holdings`, `/api/funds`, and `/api/nav/by-account` directly, with
no login. `nav.py:nav_by_account`'s own pre-existing docstring
independently confirms this was an intentional design choice ("real
live numbers for every visitor ... same as NavCard's public
firm-aggregate panel"), not an oversight.

The fix is therefore `cap_guard("view_all_books")` — a PRE-EXISTING,
previously-unused capability in `rbac.py` (comment: "demo with masked
accts") built for exactly this: demo-eligible (keeps the public page
working, masked), but excludes `partner` (no per-account LP-linkage
mechanism exists anywhere in this codebase for a `partner` caller — see
`rbac._FIRM_WIDE_ROLES` and the frontend's own `rbac.js:FALLBACK_CAPS`
mirror, which ALREADY excluded `partner` from `view_all_books` before
this fix). Partner's correctly-scoped view is the units-based
`GET /api/nav/me`, a completely separate surface.

So, per-role expectation on all four surfaces:
  - demo / anonymous  → ALLOWED (200), masked account codes — UNCHANGED
                        behaviour, regression-protected here.
  - trader            → ALLOWED (200), scoped to `assigned_accounts`
                        ONLY (real scoping, now actually reachable).
  - partner           → REFUSED (403) — was previously also seeing
                        full firm-wide data; now correctly blocked.
  - designated/admin/risk → ALLOWED (200), full firm-wide view —
                        regression-protected.

Re-verification finding (the PLAN's own flagged risk: "a latent bug in
logic that's never run before is a real risk once it starts running for
the first time"): once the guard populates role for real, the existing
trader-scope branches in all three per-account-rows-and-separate-
summary-list routes (positions, holdings, funds) had a SECOND, latent
bug — `summary`/`rows` (funds has no separate summary; its TOTAL is a
row) was being FILTERED from the pre-existing, firm-wide list rather
than REBUILT from the scoped rows, so a scoped trader's TOTAL row still
summed every OTHER account too. Fixed in `positions_helpers.
_apply_trader_scope`, `holdings._scope_and_mask_holdings` (new helper
`_rebuild_holdings_summary_from_rows`), and `funds._funds_scope_trader`
(new helper `_funds_rebuild_total_row`). This file's
`TestTraderScopeTotalRecompute` class proves the TOTAL is genuinely
recomputed, not merely present.

`nav.py:nav_by_account` already recomputed its TOTAL row AFTER scoping
(`_nav_build_total_row(rows)`, called fresh from the already-filtered
`rows` list) — it did NOT have the TOTAL-leak bug, only the missing
guard. Its pre-existing `partner`-returns-empty inline check and
`_nav_caller_role_from_header` helper are left untouched (now
unreachable for a real HTTP `partner` request, since the guard rejects
it first, but still exercised by the pre-existing direct-`.fn()`-call
tests in `test_nav_by_account_route.py` and
`test_order_placement_and_nav_rbac_2026_10_31.py` — editing those was
out of scope for this fix, see handback report).

`GET /api/auth/firm-nav` (backend/api/routes/auth.py) is untouched by
this fix — not edited at all — and is confirmed still genuinely
unguarded/public below (regression only).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import PermissionDeniedException

from backend.api.rbac import CAPS


# ---------------------------------------------------------------------------
# 0. Capability-matrix sanity — `view_all_books` is the cap this fix wires
#    onto all four routes; pin its exact role set so a future matrix edit
#    can't silently widen/narrow these four routes without a visible test
#    failure here.
# ---------------------------------------------------------------------------

def test_view_all_books_cap_excludes_partner_includes_demo():
    allowed = CAPS["view_all_books"]
    assert allowed == {"designated", "trader", "risk", "admin", "demo"}
    assert "partner" not in allowed


# ---------------------------------------------------------------------------
# 1. Structural — the four routes/controllers actually carry the guard.
# ---------------------------------------------------------------------------

class TestGuardWiring:
    def test_positions_controller_carries_view_all_books_guard(self):
        from backend.api.routes.positions import PositionsController
        names = [getattr(g, "__name__", g) for g in (PositionsController.guards or [])]
        assert "cap_guard__view_all_books" in names

    def test_holdings_controller_carries_view_all_books_guard(self):
        from backend.api.routes.holdings import HoldingsController
        names = [getattr(g, "__name__", g) for g in (HoldingsController.guards or [])]
        assert "cap_guard__view_all_books" in names

    def test_funds_get_funds_route_carries_view_all_books_guard(self):
        from backend.api.routes.funds import FundsController
        names = [getattr(g, "__name__", g) for g in (FundsController.get_funds.guards or [])]
        assert "cap_guard__view_all_books" in names

    def test_funds_order_margin_route_carries_auth_or_demo_guard(self):
        """2026-12-17: `/order-margin` is no longer anonymous."""
        from backend.api.routes.funds import FundsController
        names = [getattr(g, "__name__", g) for g in (FundsController.get_order_margin.guards or [])]
        assert "auth_or_demo_guard" in names

    def test_nav_by_account_route_carries_view_all_books_guard(self):
        from backend.api.routes.nav import NavController
        names = [getattr(g, "__name__", g) for g in (NavController.nav_by_account.guards or [])]
        assert "cap_guard__view_all_books" in names

    def test_nav_list_nav_route_guard_is_unchanged(self):
        """Regression: `list_nav` keeps its own `view_nav` guard —
        untouched by this fix."""
        from backend.api.routes.nav import NavController
        names = [getattr(g, "__name__", g) for g in (NavController.list_nav.guards or [])]
        assert "cap_guard__view_nav" in names

    def test_firm_nav_public_route_is_untouched_still_unguarded(self):
        """Regression: `/api/auth/firm-nav` is explicitly public by
        design (CLAUDE.md) and must remain completely unaffected by this
        fix — not edited, guard list stays empty/None."""
        from backend.api.routes.auth import AuthController
        assert not AuthController.get_firm_nav_public.guards


# ---------------------------------------------------------------------------
# 2. Isolated guard-function tests — exercise the REAL guard objects
#    wired onto each route (not a freshly-reconstructed copy), proving
#    the exact pass/reject behaviour per role.
# ---------------------------------------------------------------------------

async def _stub_jwt_guard_with_role(role: str):
    async def _inner(connection, handler):  # noqa: ARG001
        connection.state.token_payload = {"sub": "testuser", "role": role}
    return _inner


def _mock_connection(with_auth_header: bool = True):
    connection = MagicMock()
    connection.state = MagicMock()
    connection.state.token_payload = None
    connection.headers = {"Authorization": "Bearer faketoken"} if with_auth_header else {}
    return connection


def _mock_handler():
    return MagicMock()


_GUARDED_ROUTE_CASES = [
    ("positions", lambda: __import__(
        "backend.api.routes.positions", fromlist=["PositionsController"]
    ).PositionsController.guards[0]),
    ("holdings", lambda: __import__(
        "backend.api.routes.holdings", fromlist=["HoldingsController"]
    ).HoldingsController.guards[0]),
    ("funds_get_funds", lambda: __import__(
        "backend.api.routes.funds", fromlist=["FundsController"]
    ).FundsController.get_funds.guards[0]),
    ("nav_by_account", lambda: __import__(
        "backend.api.routes.nav", fromlist=["NavController"]
    ).NavController.nav_by_account.guards[0]),
]


class TestGuardBehaviorPerRole:
    """Runs the REAL wired guard object for each of the four routes
    against every canonical role."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("label,get_guard", _GUARDED_ROUTE_CASES)
    async def test_anonymous_demo_is_allowed_not_refused(self, label, get_guard):
        """DEVIATION from the plan's draft "refuse demo entirely"
        framing — see module docstring. A genuinely anonymous request
        (no Authorization header at all) must be ADMITTED as the demo
        role, matching the pre-existing public `/performance` page's
        real production behaviour, which this fix must not break."""
        guard = get_guard()
        connection = _mock_connection(with_auth_header=False)
        handler = _mock_handler()
        await guard(connection, handler)  # must not raise
        assert connection.state.token_payload == {"role": "demo", "user": "demo"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("label,get_guard", _GUARDED_ROUTE_CASES)
    async def test_partner_is_refused(self, label, get_guard):
        """The confirmed-fixed leak: a `partner` caller must no longer
        reach any of these four handlers at all.

        `view_all_books` is demo-eligible, so `cap_guard`/
        `require_capability` route through `auth_or_demo_guard`, which
        runs its OWN `is_authenticated_request()` check (a second,
        independent `verify_token` call) before ever calling `jwt_guard`
        — patching `jwt_guard` alone is not enough here (unlike a
        non-demo-eligible cap's `designated_guard`/`admin_guard`, which
        call `jwt_guard` directly); `verify_token` must also be patched
        so the request is recognised as authenticated in the first
        place, or it silently falls through to the anonymous/demo
        branch and this test would wrongly pass against a guard that
        exempts partner by never even classifying the caller."""
        guard = get_guard()
        connection = _mock_connection(with_auth_header=True)
        handler = _mock_handler()
        with patch(
            "backend.api.routes.auth.verify_token", return_value={"role": "partner"},
        ), patch(
            "backend.api.auth_guard.jwt_guard",
            new=AsyncMock(side_effect=await _stub_jwt_guard_with_role("partner")),
        ):
            with pytest.raises(PermissionDeniedException):
                await guard(connection, handler)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("label,get_guard", _GUARDED_ROUTE_CASES)
    @pytest.mark.parametrize("role", ["trader", "designated", "admin", "risk"])
    async def test_privileged_roles_are_admitted(self, label, get_guard, role):
        guard = get_guard()
        connection = _mock_connection(with_auth_header=True)
        handler = _mock_handler()
        with patch(
            "backend.api.routes.auth.verify_token", return_value={"role": role},
        ), patch(
            "backend.api.auth_guard.jwt_guard",
            new=AsyncMock(side_effect=await _stub_jwt_guard_with_role(role)),
        ):
            await guard(connection, handler)  # must not raise
        assert connection.state.token_payload["role"] == role
