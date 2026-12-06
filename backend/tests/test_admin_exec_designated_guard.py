"""
RBAC Wave 1 / W2 — `POST /api/admin/exec` restricted to `designated` only.

Confirmed bug: `backend/api/routes/admin.py`'s `AdminController` is guarded
at the controller level by `admin_guard`, which admits BOTH `admin` and
`designated` roles. `/exec` runs `asyncio.create_subprocess_shell(cmd, ...)`
in the repo root with no command allowlist — a caller with only the
`admin` ("operational support... No trading rights", rbac.py) role could
read `backend/config/secrets.yaml` (jwt_secret, broker credentials, DB
password) via this route and forge a `designated` JWT directly.

Fix: the `/exec` route itself now also carries `guards=[designated_guard]`
(composed on TOP of the controller's `admin_guard` — Litestar composes
guards across ownership layers, see `BaseRouteHandler.resolve_guards`;
this is the same pattern already used by this file's own `/terminate` and
`/toggle-designated` routes). Net effect: only `designated` passes both
layers; `admin` passes `admin_guard` but is rejected by `designated_guard`.

Investigation finding (see handback report): no live frontend caller of
raw `/api/admin/exec` exists today — the former Console tab's raw-shell
passthrough was retired 2026-10-17 (see `ConsoleTab.svelte` /
`consoleDispatch.js` comments) and nothing replaced it. So this is a pure
restriction with no narrower admin-tier replacement endpoint needed, and
no frontend change is required (confirmed via grep — no UI control calls
this route).

Coverage:
  - Structural: the route handler itself carries `designated_guard`,
    and the controller-level `admin_guard` is unchanged (so every OTHER
    admin.py route is unaffected by this fix).
  - Behavioral, isolated guard functions (no HTTP/DB): `designated_guard`
    accepts only `designated`; `admin_guard` is unchanged (still accepts
    `admin` and `designated`, still rejects everything else).
  - Behavioral, full HTTP stack via AsyncTestClient against the real app
    and real route (guards genuinely execute): `admin` → 403,
    `designated` → 200 (with real subprocess execution), `trader`/`risk`
    → 403, fully anonymous (no Authorization header at all, real
    `jwt_guard` — not stubbed) → 401.
"""
from __future__ import annotations

import inspect

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from litestar.connection import ASGIConnection
from litestar.exceptions import NotAuthorizedException, PermissionDeniedException
from litestar.handlers.base import BaseRouteHandler

from backend.api.auth_guard import admin_guard, designated_guard
from backend.api.routes.admin import AdminController


# ---------------------------------------------------------------------------
# Structural — the route decorator itself carries the fix
# ---------------------------------------------------------------------------

def test_exec_route_guards_include_designated_guard():
    """The `/exec` POST handler must carry `guards=[designated_guard]` at
    the route-decorator level — this IS the fix. Without it, the route
    only inherits the controller-level `admin_guard`, which admits the
    operational `admin` tier (the exploit this test guards against)."""
    guards = AdminController.exec_command.guards
    assert designated_guard in guards, (
        "POST /api/admin/exec must carry designated_guard — raw shell "
        "execution is firm-owner-only, not an 'admin' operational-support "
        "capability"
    )


def test_controller_level_admin_guard_unchanged():
    """Every OTHER route on AdminController must still run under the
    original `admin_guard` (admits admin + designated) — this fix must
    not widen or narrow access to any other admin.py route."""
    assert AdminController.guards == [admin_guard], (
        "AdminController's own controller-level guard must stay admin_guard "
        "— only /exec gets an additional, stricter route-level guard"
    )


def test_exec_route_handler_is_still_the_real_shell_exec_function():
    """Sanity: the guards list change didn't accidentally swap out the
    underlying handler function itself."""
    assert AdminController.exec_command.fn.__name__ == "exec_command"


# ---------------------------------------------------------------------------
# Behavioral — isolated guard functions, no HTTP/DB (mirrors the existing
# test_auth_guard_demo_on_dev.py mocking pattern: stub jwt_guard so no real
# DB round-trip is needed to exercise the role-check branch).
# ---------------------------------------------------------------------------

def _mock_connection() -> ASGIConnection:
    connection = MagicMock(spec=ASGIConnection)
    connection.headers = {"Authorization": "Bearer faketoken"}
    connection.state = MagicMock()
    return connection


def _mock_handler() -> BaseRouteHandler:
    return MagicMock(spec=BaseRouteHandler)


async def _stub_jwt_guard_with_role(role: str):
    async def _inner(connection, handler):  # noqa: ARG001
        connection.state.token_payload = {"sub": "testuser", "role": role}
    return _inner


@pytest.mark.asyncio
async def test_designated_guard_accepts_designated_role():
    connection = _mock_connection()
    handler = _mock_handler()
    with patch(
        "backend.api.auth_guard.jwt_guard",
        new=AsyncMock(side_effect=await _stub_jwt_guard_with_role("designated")),
    ):
        await designated_guard(connection, handler)  # must not raise
    assert connection.state.token_payload["role"] == "designated"


@pytest.mark.asyncio
async def test_designated_guard_rejects_admin_role():
    """This is the exact branch the exploit depended on: an `admin`-role
    caller must now be rejected by designated_guard."""
    connection = _mock_connection()
    handler = _mock_handler()
    with patch(
        "backend.api.auth_guard.jwt_guard",
        new=AsyncMock(side_effect=await _stub_jwt_guard_with_role("admin")),
    ):
        with pytest.raises(PermissionDeniedException):
            await designated_guard(connection, handler)


@pytest.mark.asyncio
async def test_designated_guard_rejects_trader_role():
    connection = _mock_connection()
    handler = _mock_handler()
    with patch(
        "backend.api.auth_guard.jwt_guard",
        new=AsyncMock(side_effect=await _stub_jwt_guard_with_role("trader")),
    ):
        with pytest.raises(PermissionDeniedException):
            await designated_guard(connection, handler)


@pytest.mark.asyncio
async def test_designated_guard_rejects_risk_role():
    connection = _mock_connection()
    handler = _mock_handler()
    with patch(
        "backend.api.auth_guard.jwt_guard",
        new=AsyncMock(side_effect=await _stub_jwt_guard_with_role("risk")),
    ):
        with pytest.raises(PermissionDeniedException):
            await designated_guard(connection, handler)


@pytest.mark.asyncio
async def test_admin_guard_regression_still_admits_admin_and_designated():
    """Regression: admin_guard itself (used by every OTHER admin.py route)
    must be completely unaffected by this fix."""
    for role in ("admin", "designated"):
        connection = _mock_connection()
        handler = _mock_handler()
        with patch(
            "backend.api.auth_guard.jwt_guard",
            new=AsyncMock(side_effect=await _stub_jwt_guard_with_role(role)),
        ):
            await admin_guard(connection, handler)  # must not raise


@pytest.mark.asyncio
async def test_admin_guard_regression_still_rejects_trader():
    connection = _mock_connection()
    handler = _mock_handler()
    with patch(
        "backend.api.auth_guard.jwt_guard",
        new=AsyncMock(side_effect=await _stub_jwt_guard_with_role("trader")),
    ):
        with pytest.raises(PermissionDeniedException):
            await admin_guard(connection, handler)


# ---------------------------------------------------------------------------
# Behavioral — full HTTP stack (real app, real route resolution, real
# guard composition across controller + route ownership layers).
# ---------------------------------------------------------------------------

def _patch_jwt_guard_for_role(role: str):
    """Returns a context manager that stubs auth_guard.jwt_guard to set
    the given role with no DB round-trip — used so the end-to-end HTTP
    test exercises the REAL admin_guard/designated_guard role-check
    branches (and the real route's guards= composition) without needing
    a live User row in a DB the `app` fixture never initializes."""
    async def _inner(connection, handler):  # noqa: ARG001
        connection.state.token_payload = {"sub": "testuser", "role": role}
    return patch("backend.api.auth_guard.jwt_guard", new=AsyncMock(side_effect=_inner))


@pytest.mark.asyncio
async def test_http_admin_role_gets_403_on_exec(app):
    from litestar.testing import AsyncTestClient
    with _patch_jwt_guard_for_role("admin"):
        async with AsyncTestClient(app=app) as client:
            resp = await client.post(
                "/api/admin/exec",
                json={"command": "echo should-not-run"},
                headers={"Authorization": "Bearer faketoken"},
            )
    assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
async def test_http_designated_role_succeeds_on_exec(app):
    from litestar.testing import AsyncTestClient
    with _patch_jwt_guard_for_role("designated"):
        async with AsyncTestClient(app=app) as client:
            resp = await client.post(
                "/api/admin/exec",
                json={"command": "echo rbac-w2-ok"},
                headers={"Authorization": "Bearer faketoken"},
            )
    # Litestar's default @post success status is 201 Created (no
    # status_code override on this handler) — not a 4xx/5xx, confirming
    # the designated caller genuinely passed both guard layers and the
    # command actually executed.
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert "rbac-w2-ok" in body["stdout"]
    assert body["returncode"] == 0


@pytest.mark.asyncio
async def test_http_trader_role_gets_403_on_exec(app):
    from litestar.testing import AsyncTestClient
    with _patch_jwt_guard_for_role("trader"):
        async with AsyncTestClient(app=app) as client:
            resp = await client.post(
                "/api/admin/exec",
                json={"command": "echo should-not-run"},
                headers={"Authorization": "Bearer faketoken"},
            )
    assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
async def test_http_risk_role_gets_403_on_exec(app):
    from litestar.testing import AsyncTestClient
    with _patch_jwt_guard_for_role("risk"):
        async with AsyncTestClient(app=app) as client:
            resp = await client.post(
                "/api/admin/exec",
                json={"command": "echo should-not-run"},
                headers={"Authorization": "Bearer faketoken"},
            )
    assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
async def test_http_anonymous_gets_401_on_exec(app):
    """No Authorization header at all, real (unstubbed) jwt_guard —
    confirms the pre-existing anonymous-rejection behavior is untouched
    by this fix."""
    from litestar.testing import AsyncTestClient
    async with AsyncTestClient(app=app) as client:
        resp = await client.post(
            "/api/admin/exec",
            json={"command": "echo should-not-run"},
        )
    assert resp.status_code == 401, resp.text
