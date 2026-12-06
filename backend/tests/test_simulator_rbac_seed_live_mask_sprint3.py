"""
Sprint 3 (2026-12-05) — execution-mode architecture rework, PLAN.md.

Two fixes, confirmed by an earlier audit, not guessed:

1. `backend/api/rbac.py`'s `run_simulator` capability included 'demo' in
   its allowed-role set. `SimulatorController` (routes/simulator.py)
   guards EVERY route — including every mutating one — with just
   `cap_guard("run_simulator")`. Since `auth_guard.py` resolves an
   anonymous/no-login request to role 'demo', this let an anonymous
   visitor start a sim on prod, stop/clear someone else's run, and call
   `/seed-live`, which makes a REAL broker call and (pre-fix) echoed
   back raw, unmasked account codes. Fixed: 'demo' removed from
   `run_simulator`'s CAPS entry. The dead, parallel `run_replay` cap
   (no live `cap_guard("run_replay")` caller anywhere — confirmed via
   repo-wide grep) had the identical 'demo' entry and is cleaned up in
   the same pass.

2. `SimDriver._sd_build_live_manifest()` (algo/sim/driver.py) built the
   `/seed-live` response's `"accounts"` list from RAW broker account
   codes. Fixed: every code in that list is now masked via the
   standard `mask_account()` helper before the manifest leaves the
   function.

This file covers the HTTP-guard-level consequence of fix 1 (every
mutating route in `SimulatorController` rejects both a truly anonymous
caller and an explicit `role: demo` JWT) and the payload-level
consequence of fix 2 (the `/seed-live` manifest never carries a raw
account code, anywhere in its structure).

Capability-matrix-level coverage (the `CAPS` dict itself, `has_cap()`,
and each surviving role individually) lives in `test_rbac.py`'s
`TestRBACSimulatorAndReplayDemoRemoval`.

Adjacent risks checked (by direct code reading, not asserted here) as
part of this sprint's review, with no code change needed:

  - `request.state.is_demo` is no longer set for a simulator request
    (it was set by `auth_or_demo_guard`, which `require_capability`
    no longer calls for this cap — now always `jwt_guard`). Every real
    reader of `request.state.is_demo` in the codebase already reads it
    via `getattr(request.state, "is_demo", False)` (grep confirms
    this; see e.g. `routes/orders.py`, `routes/orders_basket.py`,
    `routes/watchlist.py`, `routes/options.py`). There is zero `is_demo`
    reference anywhere in `backend/brokers/` or `backend/api/algo/`, so
    nothing on the `/seed-live` → `_sd_fetch_live_frames()` →
    `broker_apis.fetch_*` call chain can raise on a missing attribute.
  - Every mutating route (and every GET route under this controller,
    e.g. `/status`, `/scenarios`, `/defaults`) now 401s for a genuinely
    anonymous caller, where it previously allowed demo through.
    `frontend/src/lib/api.js`'s own `_handle401()` and `pollSim()` (in
    `+layout.svelte`) were ALREADY written to tolerate exactly this —
    `_handle401()` only redirects to `/signin` "when a token actually
    existed" (its own comment: "An anonymous demo session can hit
    endpoints that 401 for unauthenticated requests; those shouldn't
    bounce the visitor to /signin"), and `pollSim()` swallows any
    error as "cap flag off or auth gone — treat as idle". No infinite
    loop or forced redirect for an anonymous visitor.
  - `SimulatorPanel.svelte`'s `liveSnap.accounts` /
    `snap.accounts` reads are display-only (joined into an info
    string); nothing filters, compares, or picks on raw account
    codes, so masking them is cosmetic-safe.
  - `frontend/src/lib/rbac.js:86-87` still mirrors 'demo' for both
    `run_simulator` and `run_replay` (and separately, pre-existing,
    omits 'admin' from `run_simulator`) — frontend is out of this
    agent's domain; flagged for a frontend-side follow-up, not fixed
    here.
  - `/api/simulator/defaults` (GET, same controller-level
    `run_simulator` guard, not a route this sprint's brief named)
    returns `available_accounts` — RAW broker account codes read from
    `Connections().conn.keys()` / `list_remote_accounts()`, never
    masked. Before this fix, an anonymous/demo caller could read this
    list directly (no broker round trip even needed — it's already
    cached). This sprint's rbac fix closes the ANONYMOUS exposure (any
    caller must now be designated/trader/risk/admin), but the field
    itself is still unmasked for those authenticated non-admin roles
    (trader/risk) — out of this sprint's explicit scope (only
    `/seed-live` was named), flagged as a candidate follow-up, not
    fixed here.
  - `SimDriver.snapshot()`'s `"accounts": list(self.accounts)` field
    (returned by `/status`, `/start`, `/stop`, `/step`, `/run-cycle`,
    etc.) only ever contains account codes the SAME authenticated
    caller supplied themselves via `/start-run`'s `accounts` field (no
    HTTP path exposes a way to populate it with a DIFFERENT caller's
    account codes) — not a new exposure, left as-is.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo.sim.driver import SimDriver


def _stamping_jwt_guard(role: str):
    """Mirrors the precedent in
    test_order_placement_and_nav_rbac_2026_10_31.py::_stamping_jwt_guard
    — stands in for a real, validly-signed JWT carrying `role`, so the
    HTTP round trip exercises Litestar's own guard resolution/layering
    rather than a hand-rolled re-implementation of it."""
    async def _guard(connection, handler=None):
        connection.state.token_payload = {"role": role, "sub": f"{role}-user", "tv": 1}
    return _guard


# Every mutating (state-changing: POST/DELETE) route on
# `SimulatorController`, enumerated directly from the `@post`/`@delete`
# decorators in backend/api/routes/simulator.py so this list tracks the
# real route table rather than drifting from it. Path params filled
# with harmless placeholder values — the guard must reject BEFORE any
# of them are ever resolved against real data.
_MUTATING_ROUTES: list[tuple[str, str]] = [
    ("POST",   "/api/simulator/start-for-agent/1"),
    ("POST",   "/api/simulator/start"),
    ("POST",   "/api/simulator/stop"),
    ("POST",   "/api/simulator/step"),
    ("POST",   "/api/simulator/seed-live"),
    ("POST",   "/api/simulator/run-cycle"),
    ("DELETE", "/api/simulator/recordings/1"),
    ("POST",   "/api/simulator/replay/start"),
    ("POST",   "/api/simulator/replay/stop"),
    ("POST",   "/api/simulator/replay/pause"),
    ("POST",   "/api/simulator/replay/resume"),
    ("POST",   "/api/simulator/replay/step"),
    ("POST",   "/api/simulator/clear"),
    ("POST",   "/api/simulator/start-run"),
    ("POST",   "/api/simulator/iterations/some-slug/replay"),
]
_ROUTE_IDS = [f"{m}:{p}" for m, p in _MUTATING_ROUTES]


# ─────────────────────────────────────────────────────────────────────
# A — every mutating route rejects a truly anonymous caller.
#
# `run_simulator` no longer carries 'demo', so `require_capability`
# routes through the STRICT `jwt_guard` (never `auth_or_demo_guard`)
# for every caller now — a request with no Authorization header at all
# is rejected by `jwt_guard` itself ("Missing or invalid Authorization
# header", NotAuthorizedException → 401) before the role check ever
# runs. Confirmed empirically against the real app (not merely
# asserted) before writing this assertion.
# ─────────────────────────────────────────────────────────────────────

class TestSimulatorMutatingRoutesRejectAnonymousCaller:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("method,path", _MUTATING_ROUTES, ids=_ROUTE_IDS)
    async def test_anonymous_caller_never_reaches_the_handler(self, async_client, method, path):
        resp = await async_client.request(method, path, json={})
        assert resp.status_code == 401, (
            f"{method} {path}: a truly anonymous caller (no Authorization "
            f"header) must be rejected by the strict `jwt_guard` path "
            f"with 401 ('Missing or invalid Authorization header') — "
            f"got {resp.status_code}. It must never reach the handler "
            f"(200/201) or fail on body validation (400/422) first."
        )


# ─────────────────────────────────────────────────────────────────────
# B — every mutating route rejects an explicit `role: demo` JWT with a
# real 403 (Capability 'run_simulator' required) — the literal
# PLAN.md-described scenario: "A demo-role JWT ... gets 403".
#
# Note: a real, DB-backed JWT can never actually carry `role: demo` in
# production — `jwt_guard` always refreshes the role from `User.role`
# in the DB (see auth_guard.py), and 'demo' is never a stored user
# role (it's the synthetic value `auth_or_demo_guard` assigns to a
# genuinely anonymous connection). This test exercises the capability
# check in isolation, the same way
# test_order_placement_and_nav_rbac_2026_10_31.py's `_stamping_jwt_guard`
# precedent does for `place_order` — it proves `require_capability`'s
# own role-membership check rejects 'demo' correctly, independent of
# how a 'demo' role could ever reach that check in practice (which, in
# production, it now can't — see test A above).
# ─────────────────────────────────────────────────────────────────────

class TestSimulatorMutatingRoutesRejectDemoRoleWith403:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("method,path", _MUTATING_ROUTES, ids=_ROUTE_IDS)
    async def test_demo_role_rejected_with_403(self, async_client, method, path):
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("demo"),
        ):
            resp = await async_client.request(method, path, json={})
        assert resp.status_code == 403, (
            f"{method} {path}: an explicit role='demo' JWT must get "
            f"403 (got {resp.status_code})"
        )
        assert "run_simulator" in resp.json().get("detail", "")


# ─────────────────────────────────────────────────────────────────────
# C — the controller-level `/status` route uses the SAME
# `run_simulator` cap (confirmed by reading routes/simulator.py — its
# explicit per-route guard is `cap_guard("run_simulator")`, identical
# to the controller-level default, not a separate, more permissive
# cap). The PLAN explicitly forbids inventing a new read-only
# exception for demo — this test confirms none exists: `/status` is
# blocked for demo exactly like every mutating route.
# ─────────────────────────────────────────────────────────────────────

class TestSimulatorStatusRouteHasNoDemoReadOnlyException:
    @pytest.mark.asyncio
    async def test_status_route_also_rejects_demo_role(self, async_client):
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("demo"),
        ):
            resp = await async_client.get("/api/simulator/status")
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_status_route_also_rejects_anonymous_caller(self, async_client):
        resp = await async_client.get("/api/simulator/status")
        assert resp.status_code == 401


# ─────────────────────────────────────────────────────────────────────
# D — every surviving role individually passes the guard on a
# representative mutating route (`/seed-live`) and a representative
# read route (`/status`) — proves the fix did not accidentally narrow
# the allow-list past what the plan intended. Each role gets its own
# dedicated test (not a loop) per the operator's branch-coverage
# standing instruction.
# ─────────────────────────────────────────────────────────────────────

def _passthrough_driver():
    """A `get_driver()` stand-in whose `seed_live_async` resolves
    cleanly, so a request that gets PAST the guard doesn't then fail
    on unrelated broker/driver plumbing and produce a false negative
    for these guard-only assertions."""
    drv = MagicMock()
    drv.seed_live_async = AsyncMock(return_value={
        "snapshot_at": "2026-12-05T00:00:00",
        "positions_count": 0,
        "margins_count": 0,
        "watchlist_count": 0,
        "accounts": [],
        "symbols": [],
    })
    return drv


def _no_such_user_session_factory():
    """Stand-in for `async_session()` that resolves the `sub` → User.id
    lookup `seed_live()`'s handler performs to "no such user" (None) —
    isolates these guard-only assertions from needing a real,
    populated test database. Mirrors the
    `_mock_nav_list_session`/`_mock_user_lookup_session` pattern in
    test_order_placement_and_nav_rbac_2026_10_31.py."""
    session = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none = MagicMock(return_value=None)
    session.execute = AsyncMock(return_value=result)

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm)


class TestSimulatorAllowedRolesIndividuallyPassTheGuard:
    @pytest.mark.asyncio
    async def test_designated_passes_seed_live_guard(self, async_client):
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("designated"),
        ), patch(
            "backend.api.routes.simulator.get_driver", return_value=_passthrough_driver(),
        ), patch(
            "backend.api.database.async_session", _no_such_user_session_factory(),
        ):
            resp = await async_client.post("/api/simulator/seed-live", json={})
        assert resp.status_code == 201

    @pytest.mark.asyncio
    async def test_trader_passes_seed_live_guard(self, async_client):
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("trader"),
        ), patch(
            "backend.api.routes.simulator.get_driver", return_value=_passthrough_driver(),
        ), patch(
            "backend.api.database.async_session", _no_such_user_session_factory(),
        ):
            resp = await async_client.post("/api/simulator/seed-live", json={})
        assert resp.status_code == 201

    @pytest.mark.asyncio
    async def test_risk_passes_seed_live_guard(self, async_client):
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("risk"),
        ), patch(
            "backend.api.routes.simulator.get_driver", return_value=_passthrough_driver(),
        ), patch(
            "backend.api.database.async_session", _no_such_user_session_factory(),
        ):
            resp = await async_client.post("/api/simulator/seed-live", json={})
        assert resp.status_code == 201

    @pytest.mark.asyncio
    async def test_admin_passes_seed_live_guard(self, async_client):
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("admin"),
        ), patch(
            "backend.api.routes.simulator.get_driver", return_value=_passthrough_driver(),
        ), patch(
            "backend.api.database.async_session", _no_such_user_session_factory(),
        ):
            resp = await async_client.post("/api/simulator/seed-live", json={})
        assert resp.status_code == 201

    @pytest.mark.asyncio
    async def test_partner_is_rejected_from_seed_live_guard(self, async_client):
        """Regression guard: `partner` never held `run_simulator` —
        must stay rejected, proving this fix didn't widen anything by
        accident while narrowing 'demo' away."""
        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("partner"),
        ):
            resp = await async_client.post("/api/simulator/seed-live", json={})
        assert resp.status_code == 403


# ─────────────────────────────────────────────────────────────────────
# E — `/seed-live`'s response payload never carries a raw account code,
# anywhere in its structure (not just the top-level `accounts` list).
# ─────────────────────────────────────────────────────────────────────

_RAW_ACCOUNTS = ["ZG0790", "ZJ6294", "DH3747"]


def _fake_positions_and_margins_rows():
    """Synthetic broker-shaped rows carrying the raw account codes in
    both `positions` and `margins` — mirrors what
    `_sd_fetch_live_frames()` would hand to `_sd_build_live_manifest()`
    after a real `broker_apis.fetch_positions()`/`fetch_margins()`
    round trip."""
    positions = [
        {"account": "ZG0790", "tradingsymbol": "NIFTY24500CE", "quantity": 1},
        {"account": "ZJ6294", "tradingsymbol": "RELIANCE", "quantity": 1},
    ]
    margins = [
        {"account": "ZG0790", "available": 100000.0},
        {"account": "DH3747", "available": 50000.0},
    ]
    return positions, margins


class TestSeedLiveManifestNeverCarriesRawAccountCodes:
    """Unit-level coverage of the actual masking fix, isolated from the
    broker fetch / HTTP layers entirely — exercises the real,
    unmodified `_sd_build_live_manifest()` static method directly."""

    def test_accounts_list_contains_no_raw_codes(self):
        positions, margins = _fake_positions_and_margins_rows()
        manifest = SimDriver._sd_build_live_manifest(
            "2026-12-05T00:00:00", positions, margins,
        )
        for raw in _RAW_ACCOUNTS:
            assert raw not in manifest["accounts"], (
                f"raw account code {raw!r} leaked into seed-live "
                f"manifest's 'accounts' list: {manifest['accounts']!r}"
            )

    def test_accounts_list_contains_masked_codes_instead(self):
        """Not just "the raw code is absent" — the masked code (which
        `mask_account()` actually produces for an unregistered test
        account) must be PRESENT, proving real masking happened rather
        than the list silently going empty."""
        from backend.shared.helpers.utils import mask_account
        positions, margins = _fake_positions_and_margins_rows()
        manifest = SimDriver._sd_build_live_manifest(
            "2026-12-05T00:00:00", positions, margins,
        )
        expected_masked = sorted({mask_account(a) for a in _RAW_ACCOUNTS})
        assert manifest["accounts"] == expected_masked

    def test_no_raw_account_substring_survives_in_the_whole_manifest_dict(self):
        """Dedicated structural check (per the task's own instruction:
        "needs its own dedicated assertion, not just it returns 200")
        — serialises the ENTIRE manifest dict (every key, not only
        'accounts') and confirms no raw account substring is anywhere
        inside it."""
        import json
        positions, margins = _fake_positions_and_margins_rows()
        manifest = SimDriver._sd_build_live_manifest(
            "2026-12-05T00:00:00", positions, margins,
        )
        serialised = json.dumps(manifest)
        for raw in _RAW_ACCOUNTS:
            assert raw not in serialised, (
                f"raw account code {raw!r} found somewhere in the "
                f"serialised seed-live manifest: {serialised!r}"
            )

    def test_symbols_list_is_unaffected_by_masking(self):
        """Regression guard: the fix must mask accounts only — the
        `symbols` list (tradingsymbols, never account data) must stay
        exactly as before."""
        positions, margins = _fake_positions_and_margins_rows()
        manifest = SimDriver._sd_build_live_manifest(
            "2026-12-05T00:00:00", positions, margins,
        )
        assert manifest["symbols"] == ["NIFTY24500CE", "RELIANCE"]

    def test_counts_are_unaffected_by_masking(self):
        positions, margins = _fake_positions_and_margins_rows()
        manifest = SimDriver._sd_build_live_manifest(
            "2026-12-05T00:00:00", positions, margins,
        )
        assert manifest["positions_count"] == 2
        assert manifest["margins_count"] == 2

    def test_empty_rows_produce_empty_accounts_list_not_an_error(self):
        """Edge case: no positions/margins at all — masking must not
        choke on an empty input."""
        manifest = SimDriver._sd_build_live_manifest(
            "2026-12-05T00:00:00", [], [],
        )
        assert manifest["accounts"] == []

    def test_rows_with_no_account_key_are_skipped_not_masked_as_empty_string(self):
        """A row missing `account` entirely (falsy `.get("account")`)
        must not contribute a masked-empty-string entry to the list —
        matches the pre-fix `if r.get("account")` filter, unchanged by
        the masking addition."""
        positions = [{"tradingsymbol": "X", "quantity": 1}]  # no account key
        manifest = SimDriver._sd_build_live_manifest(
            "2026-12-05T00:00:00", positions, [],
        )
        assert manifest["accounts"] == []


class TestSeedLiveEndToEndHttpResponseNeverCarriesRawAccountCodes:
    """Full HTTP round trip (not just the static helper) — an
    authorized caller's real `/seed-live` response body, inspected as
    raw JSON text, never contains a raw account code. Exercises
    `seed_live()` → `seed_live_async()` → the route handler → the HTTP
    JSON encoder, with only the broker fetch itself mocked (the
    narrowest possible seam — everything downstream of the fetch is
    the real production code path)."""

    @pytest.mark.asyncio
    async def test_seed_live_http_response_body_has_zero_raw_account_codes(
        self, async_client, reset_singletons,
    ):
        positions, margins = _fake_positions_and_margins_rows()
        holdings: list[dict] = []

        with patch.multiple(
            "backend.api.auth_guard",
            is_authenticated_request=lambda _conn: True,
            jwt_guard=_stamping_jwt_guard("designated"),
        ), patch(
            "backend.api.algo.sim.driver.SimDriver._sd_fetch_live_frames",
            return_value=(holdings, positions, margins),
        ), patch(
            "backend.api.database.async_session", _no_such_user_session_factory(),
        ), patch(
            # Sprint 7 (D6): this test exercises the REAL SimDriver
            # singleton end-to-end (unlike the sibling guard-only tests
            # above, which stub out get_driver() entirely), so it now
            # also hits assert_enabled()'s new is_prod_branch() gate — and
            # is_prod_branch() alone isn't enough to pass it: is_enabled()
            # reads the literal `config.get('deploy_branch')` YAML scalar
            # (committed as "main" on every branch, unaffected by mocking
            # is_prod_branch), so it resolves cap_in_prod.simulator, which
            # Sprint 7 (D6) also set to False by default. Mock both — this
            # test's own concern is account masking, not capability/branch
            # gating — same pattern as test_prod_live_only.py.
            "backend.shared.helpers.utils.is_prod_branch", return_value=False,
        ), patch(
            "backend.shared.helpers.utils.is_enabled", return_value=True,
        ):
            resp = await async_client.post("/api/simulator/seed-live", json={})

        assert resp.status_code == 201
        body_text = resp.text
        for raw in _RAW_ACCOUNTS:
            assert raw not in body_text, (
                f"raw account code {raw!r} leaked into the real "
                f"/seed-live HTTP response body: {body_text!r}"
            )
        # Positive confirmation the masking fix actually ran (not a
        # vacuous pass from an unrelated early-exit/error response).
        payload = resp.json()
        assert payload["accounts"], "accounts list must be non-empty"
        assert payload["positions_count"] == 2
        assert payload["margins_count"] == 2
