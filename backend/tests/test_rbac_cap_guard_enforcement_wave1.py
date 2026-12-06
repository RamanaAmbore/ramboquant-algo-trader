"""Wave 1/W1 + W7, 2026-12-06 — end-to-end enforcement tests for
`rbac.cap_guard()` / `rbac.require_capability()` against the two caps
this wave touched: `view_brokers` (W1 — 'demo' removed entirely) and
`view_settings_readonly` (W7 — 'demo' deliberately kept; the fix masks
account-shaped VALUES at the route layer instead, see
`test_settings_route_wave1_w7.py`).

`test_rbac.py` already pins the raw `CAPS` frozenset membership. This
file proves the actual GUARD a real HTTP request goes through agrees
with that membership — i.e. that an anonymous request is genuinely
rejected before `BrokersController._to_info()` (or any other handler)
ever runs, not merely that the matrix entry looks right in isolation.

No app/DB boot is needed: `jwt_guard` only touches the DB AFTER it has
confirmed a `Bearer ` token is present, so the anonymous-rejection path
is exercised with a bare connection stand-in. The authenticated paths
mock `verify_token` (signature check) and the `User` row lookup the
same way `test_action_scope_role_user_2026_10_31.py` already mocks
`async_session()` elsewhere in this suite.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import NotAuthorizedException, PermissionDeniedException

from backend.api.rbac import CAPS, cap_guard, require_capability


# ---------------------------------------------------------------------------
# Fakes — minimal stand-ins for the handful of ASGIConnection attributes
# jwt_guard / auth_or_demo_guard actually read.
# ---------------------------------------------------------------------------

def _fake_connection(*, bearer_token: str | None = None):
    headers: dict[str, str] = {}
    if bearer_token is not None:
        headers["Authorization"] = f"Bearer {bearer_token}"
    return SimpleNamespace(headers=headers, state=SimpleNamespace(), scope={})


def _session_cm(execute_result):
    """Same shape as `test_action_scope_role_user_2026_10_31.py`'s own
    `_session_cm` helper — a fake `async_session()` context manager
    returning a canned `.execute()` result on `__aenter__`."""
    session = MagicMock()
    session.execute = AsyncMock(return_value=execute_result)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return cm


def _user_row(role: str, **overrides):
    base = dict(
        token_version=1, role=role, is_active=True,
        terminated_at=None, suspended_at=None, must_change_password=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _authenticated_patches(role: str, *, username: str = "alice", token_version: int = 1):
    """Patches `verify_token` + the DB user lookup so a 'validtoken'
    Bearer credential resolves to *role* inside `jwt_guard`."""
    exec_result = MagicMock()
    exec_result.first.return_value = _user_row(role, token_version=token_version)
    return (
        patch(
            "backend.api.routes.auth.verify_token",
            return_value={"sub": username, "tv": token_version, "role": role},
        ),
        patch(
            "backend.api.database.async_session",
            return_value=_session_cm(exec_result),
        ),
    )


# ---------------------------------------------------------------------------
# view_brokers (W1) — 'demo' removed; anonymous must be rejected outright.
# ---------------------------------------------------------------------------

class TestViewBrokersGuardRejectsAnonymous:
    """A fully anonymous request (no Authorization header at all) must
    never reach `BrokersController._to_info()` — `require_capability`
    must raise before the handler body runs."""

    async def test_anonymous_raises_not_authorized(self):
        conn = _fake_connection(bearer_token=None)
        with pytest.raises(NotAuthorizedException):
            await require_capability(conn, "view_brokers")

    async def test_anonymous_via_cap_guard_closure(self):
        """Same assertion through the actual `cap_guard()` factory a
        route's `guards=[...]` list uses — not just the imperative
        `require_capability` it delegates to."""
        guard = cap_guard("view_brokers")
        conn = _fake_connection(bearer_token=None)
        with pytest.raises(NotAuthorizedException):
            await guard(conn, None)

    async def test_anonymous_never_resolves_to_demo_role(self):
        """Before the fix, an anonymous caller resolved to role='demo'
        (which WAS in the allow-list). Confirm the guard now rejects
        before any role resolution happens for this cap — i.e. the
        rejection is a hard 401, not a soft demo-tier pass-through."""
        conn = _fake_connection(bearer_token=None)
        assert "demo" not in CAPS["view_brokers"]
        with pytest.raises(NotAuthorizedException):
            await require_capability(conn, "view_brokers")


class TestViewBrokersGuardAuthenticatedRoles:
    """Regression: every role that should keep `view_brokers` still
    passes the real guard once authenticated; a role that never had it
    (or lost it, e.g. 'demo') is rejected with 403, not 401 — the
    distinction matters because it proves the JWT itself validated
    fine and only the capability check failed."""

    @pytest.mark.parametrize("role", ["designated", "admin", "risk"])
    async def test_privileged_role_passes(self, role):
        p1, p2 = _authenticated_patches(role)
        with p1, p2:
            conn = _fake_connection(bearer_token="validtoken")
            # Must not raise.
            await require_capability(conn, "view_brokers")
        assert conn.state.token_payload["role"] == role

    @pytest.mark.parametrize("role", ["trader", "partner"])
    async def test_non_privileged_authenticated_role_gets_403(self, role):
        p1, p2 = _authenticated_patches(role)
        with p1, p2:
            conn = _fake_connection(bearer_token="validtoken")
            with pytest.raises(PermissionDeniedException):
                await require_capability(conn, "view_brokers")

    async def test_privileged_role_passes_through_cap_guard_closure(self):
        p1, p2 = _authenticated_patches("admin")
        guard = cap_guard("view_brokers")
        with p1, p2:
            conn = _fake_connection(bearer_token="validtoken")
            await guard(conn, None)  # must not raise


# ---------------------------------------------------------------------------
# view_settings_readonly (W7) — 'demo' deliberately KEPT; anonymous is
# admitted (the route itself masks account-shaped values, not the guard).
# ---------------------------------------------------------------------------

class TestViewSettingsReadonlyGuardAdmitsAnonymous:
    """W7's fix masks at the route layer, not the guard layer — the
    guard must keep admitting an anonymous caller (tagged demo) so the
    frontend's polling.* boot-time read keeps working."""

    async def test_anonymous_is_admitted_not_rejected(self):
        conn = _fake_connection(bearer_token=None)
        # Must not raise — demo is still in the allow-list.
        await require_capability(conn, "view_settings_readonly")
        assert conn.state.is_demo is True
        assert conn.state.token_payload["role"] == "demo"

    async def test_anonymous_via_cap_guard_closure(self):
        guard = cap_guard("view_settings_readonly")
        conn = _fake_connection(bearer_token=None)
        await guard(conn, None)  # must not raise
        assert conn.state.is_demo is True

    @pytest.mark.parametrize("role", ["designated", "admin", "risk"])
    async def test_privileged_role_passes(self, role):
        p1, p2 = _authenticated_patches(role)
        with p1, p2:
            conn = _fake_connection(bearer_token="validtoken")
            await require_capability(conn, "view_settings_readonly")

    @pytest.mark.parametrize("role", ["trader", "partner"])
    async def test_non_privileged_authenticated_role_still_gets_403(self, role):
        """An authenticated-but-insufficient role (trader/partner) is
        still rejected — only ANONYMOUS gets the soft demo pass."""
        p1, p2 = _authenticated_patches(role)
        with p1, p2:
            conn = _fake_connection(bearer_token="validtoken")
            with pytest.raises(PermissionDeniedException):
                await require_capability(conn, "view_settings_readonly")
