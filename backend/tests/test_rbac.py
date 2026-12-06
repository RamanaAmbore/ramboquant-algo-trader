"""
Tests for api/rbac.py — role-based access control matrix.

SSOT: `has_cap()` is the single gate for all role-capability checks.
Correctness: admin role includes "run_simulator" and "view_hedge_proxies" caps.
No stale-code regression: admin specifically excludes trading caps like "place_order".
"""

from __future__ import annotations

from backend.api.rbac import has_cap, CAPS, normalise_role


class TestRBACAdminCapabilities:
    """Admin role must include simulator and hedge-proxy read caps (no trading)."""

    def test_admin_has_run_simulator(self):
        """Admin must be able to run the simulator (non-destructive analysis tool)."""
        assert has_cap("admin", "run_simulator") is True, (
            "Admin role must have 'run_simulator' capability"
        )

    def test_admin_has_view_hedge_proxies(self):
        """Admin must be able to view hedge proxies (read-only risk analysis)."""
        assert has_cap("admin", "view_hedge_proxies") is True, (
            "Admin role must have 'view_hedge_proxies' capability"
        )

    def test_admin_has_view_agents_catalog(self):
        """Admin must be able to view the Agents catalog (read-only) —
        fixed 2026-09-27, was an oversight excluding admin while every
        other comparable read cap (view_all_books, view_settings_readonly,
        view_audit, view_brokers) already includes it."""
        assert has_cap("admin", "view_agents_catalog") is True, (
            "Admin role must have 'view_agents_catalog' capability"
        )

    def test_admin_lacks_place_order(self):
        """Admin should not have trading rights — regression guard against
        capability matrix drift."""
        assert has_cap("admin", "place_order") is False, (
            "Admin role must NOT have 'place_order' (trading restricted to trader/designated)"
        )

    def test_admin_lacks_modify_order(self):
        """Admin should not have order modification rights."""
        assert has_cap("admin", "modify_order") is False, (
            "Admin role must NOT have 'modify_order' (trading restricted)"
        )

    def test_admin_lacks_cancel_order(self):
        """Admin should not have order cancellation rights."""
        assert has_cap("admin", "cancel_order") is False, (
            "Admin role must NOT have 'cancel_order' (trading restricted)"
        )


class TestRBACNormalisation:
    """Role strings are normalised to lowercase; unknown roles fall back to 'partner'."""

    def test_normalise_admin_lowercase(self):
        """'admin' normalises to 'admin'."""
        assert normalise_role("admin") == "admin"

    def test_normalise_admin_uppercase(self):
        """'ADMIN' normalises to 'admin'."""
        assert normalise_role("ADMIN") == "admin"

    def test_normalise_none_to_partner(self):
        """None normalises to 'partner' (safest default)."""
        assert normalise_role(None) == "partner"

    def test_normalise_empty_string_to_partner(self):
        """'' normalises to 'partner'."""
        assert normalise_role("") == "partner"

    def test_normalise_unknown_role_to_partner(self):
        """Unknown role 'superuser' normalises to 'partner'."""
        assert normalise_role("superuser") == "partner"


class TestRBACMatrixStructure:
    """CAPS dict is properly structured with all required roles."""

    def test_admin_in_simulator_cap(self):
        """'admin' must be in the 'run_simulator' frozenset."""
        assert "admin" in CAPS["run_simulator"], (
            "CAPS['run_simulator'] must include 'admin'"
        )

    def test_admin_in_hedge_proxies_cap(self):
        """'admin' must be in the 'view_hedge_proxies' frozenset."""
        assert "admin" in CAPS["view_hedge_proxies"], (
            "CAPS['view_hedge_proxies'] must include 'admin'"
        )

    def test_admin_in_agents_catalog_cap(self):
        """'admin' must be in the 'view_agents_catalog' frozenset."""
        assert "admin" in CAPS["view_agents_catalog"], (
            "CAPS['view_agents_catalog'] must include 'admin'"
        )

    def test_simulator_is_frozenset(self):
        """All caps values must be immutable frozensets."""
        assert isinstance(CAPS["run_simulator"], frozenset), (
            "CAPS['run_simulator'] must be a frozenset, not a set"
        )

    def test_hedge_proxies_is_frozenset(self):
        """All caps values must be immutable frozensets."""
        assert isinstance(CAPS["view_hedge_proxies"], frozenset), (
            "CAPS['view_hedge_proxies'] must be a frozenset, not a set"
        )


class TestRBACDesignatedAndTrader:
    """Regression: 'designated' and 'trader' roles retain their caps."""

    def test_designated_has_run_simulator(self):
        """Designated (firm owner) must have simulator access."""
        assert has_cap("designated", "run_simulator") is True

    def test_designated_has_view_hedge_proxies(self):
        """Designated must have hedge-proxy view access."""
        assert has_cap("designated", "view_hedge_proxies") is True

    def test_trader_has_run_simulator(self):
        """Trader must have simulator access."""
        assert has_cap("trader", "run_simulator") is True

    def test_trader_has_view_hedge_proxies(self):
        """Trader must have hedge-proxy view access."""
        assert has_cap("trader", "view_hedge_proxies") is True

    def test_trader_has_place_order(self):
        """Trader must have order placement (trading rights)."""
        assert has_cap("trader", "place_order") is True


class TestRBACUnknownCapability:
    """Unknown capabilities return False (fail-closed)."""

    def test_unknown_cap_returns_false(self):
        """Typo in capability name returns False, not an error."""
        assert has_cap("admin", "nonexistent_cap") is False, (
            "Unknown capability must return False (fail-closed), not raise"
        )

    def test_unknown_cap_for_any_role(self):
        """Unknown caps are false for all roles."""
        for role in ["admin", "trader", "designated", "partner", "risk"]:
            assert has_cap(role, "typo_capability") is False


class TestRBACSimulatorAndReplayDemoRemoval:
    """Sprint 3, 2026-12-05 — 'demo' removed from `run_simulator` and the
    dead `run_replay` cap, closing the gap where an anonymous visitor
    could start/stop/clear another operator's sim run and call
    `/seed-live` (a real broker call). Every other role that held
    `run_simulator` before this fix must be completely unaffected —
    each gets its own dedicated assertion below, not a loop, so a
    future narrowing regression on any ONE role fails on its own line.
    """

    # ── 'demo' is gone from both caps ─────────────────────────────────

    def test_demo_absent_from_run_simulator(self):
        assert "demo" not in CAPS["run_simulator"], (
            "'demo' must be removed from CAPS['run_simulator'] — an "
            "anonymous caller must not be able to run/stop/clear/seed "
            "the simulator"
        )

    def test_demo_absent_from_run_replay(self):
        assert "demo" not in CAPS["run_replay"], (
            "'demo' must be removed from the dead CAPS['run_replay'] "
            "entry too (cleaned up alongside run_simulator)"
        )

    def test_has_cap_demo_run_simulator_is_false(self):
        """`has_cap()` itself (not just raw frozenset membership) must
        agree — this is what the guard actually calls at request time."""
        assert has_cap("demo", "run_simulator") is False

    def test_has_cap_demo_run_replay_is_false(self):
        assert has_cap("demo", "run_replay") is False

    # ── every other role that held run_simulator keeps it, individually ──

    def test_designated_still_has_run_simulator(self):
        assert has_cap("designated", "run_simulator") is True

    def test_trader_still_has_run_simulator(self):
        assert has_cap("trader", "run_simulator") is True

    def test_risk_still_has_run_simulator(self):
        assert has_cap("risk", "run_simulator") is True

    def test_admin_still_has_run_simulator(self):
        assert has_cap("admin", "run_simulator") is True

    # ── roles that never had it stay excluded (narrowing regression guard) ──

    def test_partner_lacks_run_simulator(self):
        """Partner never had `run_simulator` — must not gain it as a
        side effect of this fix."""
        assert has_cap("partner", "run_simulator") is False

    # ── run_replay's surviving roles, individually ────────────────────

    def test_designated_still_has_run_replay(self):
        assert has_cap("designated", "run_replay") is True

    def test_trader_still_has_run_replay(self):
        assert has_cap("trader", "run_replay") is True

    def test_risk_still_has_run_replay(self):
        assert has_cap("risk", "run_replay") is True

    def test_admin_lacks_run_replay(self):
        """'admin' was never in `run_replay`'s allow-list — unaffected
        by this fix, confirming we didn't accidentally ADD a role while
        removing 'demo'."""
        assert has_cap("admin", "run_replay") is False

    def test_partner_lacks_run_replay(self):
        assert has_cap("partner", "run_replay") is False

    # ── both caps stay frozensets (immutability regression guard) ────

    def test_run_simulator_is_frozenset(self):
        assert isinstance(CAPS["run_simulator"], frozenset)

    def test_run_replay_is_frozenset(self):
        assert isinstance(CAPS["run_replay"], frozenset)
