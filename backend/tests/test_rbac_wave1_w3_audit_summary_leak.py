"""
RBAC wave-1/W3 — `audit_log.summary` must never carry a token/secret-
shaped response body.

Confirmed bug: `_audit_parse_summary()` falls through to storing the
first line of the raw response body (effectively the WHOLE body —
msgspec JSON responses are single-line) whenever the response has no
`detail`/`message` key. `_SUPPRESS_PREFIXES` only covered
login/logout/refresh/whoami/me, leaving six real routes whose response
body IS a secret: `/api/auth/impersonate/{user}`,
`/api/auth/stop-impersonate`, `/api/auth/change-password` (all three
return `LoginResponse{access_token, ...}` — a fresh JWT),
`POST /api/admin/users/{id}/investor-tokens` (mint — returns
`MintTokenResponse{token, portal_url, ...}` — a long-lived LP portal
token), `POST /api/mcp/confirm-token` + its `/api/lab` legacy alias
(`MintTokenResponse{token, ...}` — a 60s MCP confirm-token), and
`POST /api/admin/exec` (`ExecResponse{stdout, stderr, ...}` — raw
shell output that can itself contain `secrets.yaml`'s contents).
`GET /api/admin/audit/` (readable by `designated`/`risk`/`admin` via
`cap_guard("view_audit")`) would otherwise surface every one of these
verbatim.

Fix: a dedicated `_audit_is_summary_suppressed(method, path)` check,
consulted in `AuditMiddleware.handle()` right before
`_audit_parse_summary()` is called. Deliberately NOT implemented by
reusing `_SUPPRESS_PREFIXES` (which drops the whole `audit_log` row) —
these six routes still get a normal row (actor/path/status/category),
only the body-derived `summary` column is ever suppressed.

Six dimensions:
  SSOT    — the suppression check is the ONE gate consulted before
            `_audit_parse_summary()`; no second, independent check.
  Perf    — O(len(prefixes) + len(suffixes)) per request, same shape
            as the pre-existing `_SUPPRESS_PREFIXES` scan.
  Stale   — grep confirms every one of the six routes' prefixes/
            suffixes is present in the real source.
  Reuse   — no new DB columns, no new middleware; the row-write path
            (`_write_audit`) and its `summary[:1000]` truncation are
            untouched.
  UX      — the audit row (actor/path/status/category) is still
            written for every one of these routes, so an operator
            browsing `/admin/history` or `/admin` audit tab still sees
            WHO hit the route and WHEN — just not the secret itself.
  Error   — a route this fix does NOT cover (e.g. a normal order
            ticket) must still get its real summary — a regression
            test pins this directly, and a dedicated boundary test
            pins that "/api/admin/exec" never swallows the unrelated,
            longer "/api/admin/execution/mode" / ".../sessions" routes.
"""

import asyncio
import json

import pytest


# ─────────────────────────────────────────────────────────────────────
# Stale guard — every new route is really present in the source
# ─────────────────────────────────────────────────────────────────────

def test_stale_guard_six_routes_present_in_audit_source():
    import pathlib
    text = (pathlib.Path(__file__).parent.parent / "api" / "audit.py").read_text()
    for needle in (
        "/api/auth/impersonate",
        "/api/auth/stop-impersonate",
        "/api/auth/change-password",
        "/api/mcp/confirm-token",
        "/api/lab/confirm-token",
        "/api/admin/exec",
        "/investor-tokens",
    ):
        assert needle in text, f"audit.py: expected {needle!r} in the summary-suppression lists"


def test_stale_guard_mechanism_is_separate_from_suppress_prefixes():
    """The new routes must NOT be folded into `_SUPPRESS_PREFIXES` —
    that mechanism drops the whole audit row, which would lose the
    actor/path/status forensic value these six routes should keep."""
    import pathlib
    text = (pathlib.Path(__file__).parent.parent / "api" / "audit.py").read_text()
    assert "_SUMMARY_SUPPRESS_PREFIXES" in text
    assert "_audit_is_summary_suppressed" in text
    # None of the new routes should appear inside the _SUPPRESS_PREFIXES
    # tuple literal itself (would fully drop the row).
    suppress_prefixes_block = text.split("_SUPPRESS_PREFIXES = (")[1].split(")")[0]
    for needle in ("impersonate", "change-password", "confirm-token",
                   "/api/admin/exec", "investor-tokens"):
        assert needle not in suppress_prefixes_block, (
            f"{needle!r} must not be added to _SUPPRESS_PREFIXES (full-row drop) — "
            f"use the dedicated summary-only suppression mechanism instead"
        )


# ─────────────────────────────────────────────────────────────────────
# Unit tests — _audit_is_summary_suppressed()
# ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("method,path", [
    ("POST", "/api/auth/impersonate/alice"),
    ("POST", "/api/auth/stop-impersonate"),
    ("POST", "/api/auth/change-password"),
    ("POST", "/api/mcp/confirm-token"),
    ("POST", "/api/lab/confirm-token"),
    ("POST", "/api/admin/exec"),
    ("POST", "/api/admin/users/42/investor-tokens"),
])
def test_sensitive_routes_are_summary_suppressed(method, path):
    from backend.api.audit import _audit_is_summary_suppressed
    assert _audit_is_summary_suppressed(method, path) is True, (
        f"{method} {path} must have its response-body summary suppressed"
    )


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/orders/ticket"),
    ("PATCH", "/api/admin/brokers/ZG0790"),
    ("POST", "/api/admin/settings"),
    ("DELETE", "/api/admin/users/42/investor-tokens/7"),   # revoke — 204, no body
    ("GET", "/api/admin/users/42/investor-tokens"),        # list preview (method-gated anyway)
])
def test_unrelated_routes_are_not_summary_suppressed(method, path):
    from backend.api.audit import _audit_is_summary_suppressed
    assert _audit_is_summary_suppressed(method, path) is False, (
        f"{method} {path} must NOT be summary-suppressed — this would be an "
        f"over-broad regression hiding real audit detail"
    )


def test_exec_prefix_never_swallows_execution_routes():
    """The exact collision this fix had to avoid: a bare
    `str.startswith("/api/admin/exec")` would match
    "/api/admin/execution/mode" and "/api/admin/execution/sessions"
    too (same leading characters), silently suppressing audit detail
    for the unrelated, real `/api/admin/execution/*` routes."""
    from backend.api.audit import _audit_is_summary_suppressed
    assert _audit_is_summary_suppressed("POST", "/api/admin/execution/mode") is False
    assert _audit_is_summary_suppressed("GET", "/api/admin/execution/sessions") is False
    assert _audit_is_summary_suppressed(
        "POST", "/api/admin/execution/sessions/5/replay"
    ) is False
    # The real exec route itself, and a (hypothetical) sub-path of it,
    # must still be caught.
    assert _audit_is_summary_suppressed("POST", "/api/admin/exec") is True
    assert _audit_is_summary_suppressed("POST", "/api/admin/exec/anything") is True


def test_impersonate_prefix_is_method_agnostic_for_subpaths():
    from backend.api.audit import _audit_is_summary_suppressed
    assert _audit_is_summary_suppressed("POST", "/api/auth/impersonate/bob") is True
    assert _audit_is_summary_suppressed("POST", "/api/auth/impersonate") is True


def test_investor_tokens_suppression_is_post_only():
    """The suffix-based investor-tokens check is deliberately
    method-scoped to POST (mint); it must never accidentally also
    suppress a non-POST verb on some other unrelated path merely
    because that path happens to end in the same suffix."""
    from backend.api.audit import _audit_is_summary_suppressed
    assert _audit_is_summary_suppressed("PATCH", "/api/admin/users/42/investor-tokens") is False
    assert _audit_is_summary_suppressed("PUT", "/api/admin/users/42/investor-tokens") is False


# ─────────────────────────────────────────────────────────────────────
# End-to-end — AuditMiddleware.handle() never stores the secret body,
# but still writes a real row
# ─────────────────────────────────────────────────────────────────────

async def _run_middleware_and_capture_write(monkeypatch, scope, next_app):
    """Run `AuditMiddleware.handle()` against `next_app`, capture the
    kwargs that would have been passed to `_write_audit` (the real DB
    insert), without touching a real database. Mirrors the harness in
    test_audit_gzip_encoding_fix.py."""
    from backend.api import audit as audit_mod

    written: dict = {}

    async def fake_write_audit(**kwargs):
        written.update(kwargs)

    monkeypatch.setattr(audit_mod, "_write_audit", fake_write_audit)

    sent: list = []

    async def mock_send(message):
        sent.append(message)

    async def mock_receive():
        return {"type": "http.request", "body": b""}

    middleware = audit_mod.AuditMiddleware()
    before_tasks = asyncio.all_tasks()
    await middleware.handle(scope, mock_receive, mock_send, next_app)
    new_tasks = asyncio.all_tasks() - before_tasks
    for t in new_tasks:
        await t
    return written, sent


def _json_body_app(payload: dict):
    body = json.dumps(payload).encode("utf-8")

    async def next_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})

    return next_app


def _scope(method: str, path: str) -> dict:
    return {
        "type": "http",
        "method": method,
        "path": path,
        "headers": [],
        "state": {"token_payload": {"sub": "designated_user", "role": "designated", "user_id": 1}},
    }


@pytest.mark.asyncio
async def test_impersonate_response_token_never_reaches_summary(monkeypatch):
    fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhbGljZSJ9.fake-signature-token"
    payload = {
        "access_token": fake_jwt, "username": "alice", "role": "trader",
        "display_name": "Alice", "must_change_password": False,
        "token_type": "bearer", "expires_in": 1800,
    }
    scope = _scope("POST", "/api/auth/impersonate/alice")
    written, _sent = await _run_middleware_and_capture_write(
        monkeypatch, scope, _json_body_app(payload)
    )
    assert written.get("summary") is None, (
        f"impersonate response leaked into summary: {written.get('summary')!r}"
    )
    # The row itself must still be written with real forensic detail.
    assert written.get("method") == "POST"
    assert written.get("path") == "/api/auth/impersonate/alice"
    assert written.get("status_code") == 200


@pytest.mark.asyncio
async def test_stop_impersonate_response_token_never_reaches_summary(monkeypatch):
    fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJib2IifQ.another-fake-signature"
    payload = {
        "access_token": fake_jwt, "username": "designated_user", "role": "designated",
        "display_name": "Owner", "must_change_password": False,
    }
    scope = _scope("POST", "/api/auth/stop-impersonate")
    written, _sent = await _run_middleware_and_capture_write(
        monkeypatch, scope, _json_body_app(payload)
    )
    assert written.get("summary") is None
    assert fake_jwt not in (written.get("summary") or "")
    assert written.get("path") == "/api/auth/stop-impersonate"


@pytest.mark.asyncio
async def test_change_password_response_token_never_reaches_summary(monkeypatch):
    fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJjaGFybGllIn0.yet-another-fake"
    payload = {
        "access_token": fake_jwt, "username": "charlie", "role": "trader",
        "display_name": "Charlie", "must_change_password": False,
    }
    scope = _scope("POST", "/api/auth/change-password")
    written, _sent = await _run_middleware_and_capture_write(
        monkeypatch, scope, _json_body_app(payload)
    )
    assert written.get("summary") is None
    assert fake_jwt not in (written.get("summary") or "")


@pytest.mark.asyncio
async def test_investor_token_mint_response_token_never_reaches_summary(monkeypatch):
    long_lp_token = "a" * 64  # 32-byte hex, matches secrets.token_hex(32) shape
    payload = {
        "id": 7, "token": long_lp_token,
        "portal_url": f"https://ramboq.com/investor/{long_lp_token}",
        "expires_at": "2027-01-01T00:00:00Z",
    }
    scope = _scope("POST", "/api/admin/users/42/investor-tokens")
    written, _sent = await _run_middleware_and_capture_write(
        monkeypatch, scope, _json_body_app(payload)
    )
    assert written.get("summary") is None
    assert long_lp_token not in (written.get("summary") or "")
    # Target extraction (done inside `_write_audit` itself, which this
    # harness mocks out to avoid a real DB) is a SEPARATE, untouched
    # code path — confirm directly that it still resolves WHICH user
    # the token was minted for, independent of summary suppression.
    from backend.api.audit import _resolve_target_from_path
    target_type, target_id = _resolve_target_from_path(scope["path"])
    assert target_type == "users"
    assert target_id == "42"


@pytest.mark.asyncio
async def test_investor_token_revoke_delete_is_unaffected(monkeypatch):
    """DELETE revoke returns 204 with no body — unaffected either way,
    but pins that the suffix-based suppression check never misfires on
    the sibling DELETE route for the same resource family."""
    async def next_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    scope = _scope("DELETE", "/api/admin/users/42/investor-tokens/7")
    written, _sent = await _run_middleware_and_capture_write(monkeypatch, scope, next_app)
    assert written.get("summary") is None  # empty body anyway
    assert written.get("status_code") == 204


@pytest.mark.asyncio
async def test_mcp_confirm_token_response_never_reaches_summary(monkeypatch):
    mcp_token = "b" * 48
    payload = {"token": mcp_token, "expires_at": 1999999999, "expires_in": 60,
               "purpose": "place order XYZ"}
    scope = _scope("POST", "/api/mcp/confirm-token")
    written, _sent = await _run_middleware_and_capture_write(
        monkeypatch, scope, _json_body_app(payload)
    )
    assert written.get("summary") is None
    assert mcp_token not in (written.get("summary") or "")


@pytest.mark.asyncio
async def test_legacy_lab_confirm_token_alias_also_suppressed(monkeypatch):
    """`LegacyLabMcpController` mounts the identical handler under
    `/api/lab` — the legacy alias must get the same protection."""
    mcp_token = "c" * 48
    payload = {"token": mcp_token, "expires_at": 1999999999, "expires_in": 60,
               "purpose": "place order XYZ"}
    scope = _scope("POST", "/api/lab/confirm-token")
    written, _sent = await _run_middleware_and_capture_write(
        monkeypatch, scope, _json_body_app(payload)
    )
    assert written.get("summary") is None
    assert mcp_token not in (written.get("summary") or "")


@pytest.mark.asyncio
async def test_admin_exec_stdout_never_reaches_summary(monkeypatch):
    """The scenario named explicitly in the finding: `cat secrets.yaml`
    run through /api/admin/exec must never land its stdout in the
    audit summary."""
    fake_secrets_yaml = "jwt_secret: super-secret-value\ndb_password: also-secret\n"
    payload = {"stdout": fake_secrets_yaml, "stderr": "", "returncode": 0}
    scope = _scope("POST", "/api/admin/exec")
    written, _sent = await _run_middleware_and_capture_write(
        monkeypatch, scope, _json_body_app(payload)
    )
    assert written.get("summary") is None
    assert "super-secret-value" not in (written.get("summary") or "")
    assert "also-secret" not in (written.get("summary") or "")
    # Still a real row for the forensic trail (who ran a shell command, when).
    assert written.get("method") == "POST"
    assert written.get("path") == "/api/admin/exec"


# ─────────────────────────────────────────────────────────────────────
# Regression — unrelated routes keep their real summary
# ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_unrelated_route_summary_unaffected_by_fix(monkeypatch):
    """A normal order-ticket response with no `detail`/`message` key
    must still fall back to the raw-body summary exactly as before —
    proves the fix is scoped to the six sensitive routes, not a
    blanket suppression."""
    payload = {"order_id": "ABC123", "status": "COMPLETE"}
    scope = _scope("POST", "/api/orders/ticket")
    written, _sent = await _run_middleware_and_capture_write(
        monkeypatch, scope, _json_body_app(payload)
    )
    assert written.get("summary") is not None
    assert "ABC123" in written.get("summary")


@pytest.mark.asyncio
async def test_execution_mode_route_summary_unaffected_by_exec_suppression(monkeypatch):
    """Direct end-to-end proof of the collision-avoidance boundary:
    a real POST to /api/admin/execution/mode must NOT be swept up by
    the /api/admin/exec suppression prefix."""
    payload = {"mode": "paper", "allowed_modes": ["paper", "live"]}
    scope = _scope("POST", "/api/admin/execution/mode")
    written, _sent = await _run_middleware_and_capture_write(
        monkeypatch, scope, _json_body_app(payload)
    )
    assert written.get("summary") is not None
    assert "paper" in written.get("summary")


@pytest.mark.asyncio
async def test_detail_shaped_response_on_a_suppressed_route_is_still_suppressed(monkeypatch):
    """Even if a suppressed route happened to return a `detail` key
    (e.g. a validation error before the real token is minted), the
    summary is still fully suppressed — the suppression check runs
    BEFORE `_audit_parse_summary()` is ever consulted, so it can never
    be bypassed by a particular response shape."""
    payload = {"detail": "some validation message", "token": "should-never-appear-either"}
    scope = _scope("POST", "/api/mcp/confirm-token")
    written, _sent = await _run_middleware_and_capture_write(
        monkeypatch, scope, _json_body_app(payload)
    )
    assert written.get("summary") is None
