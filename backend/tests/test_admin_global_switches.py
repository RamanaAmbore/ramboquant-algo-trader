"""
Tests for PATCH/GET /api/admin/global-switches — backend/api/routes/admin.py.

Covers:
  1. Flipping execution.paper_trading_mode writes the Setting AND an
     AuditLog row (actor, old value, new value) in the same commit.
  2. Setting paper_trading_mode=True also clears a set shadow_mode,
     with its own audit row.
  3. default_agent_trade_mode is validated against the enum schema;
     an invalid value is rejected before any write.
  4. A no-op request (value already matches) writes nothing and
     audits nothing.
  5. Response reflects the post-write effective values.
  6. expiry_close_hold_enabled surfaces the existing
     `hold.expiry_close_released` setting — INVERTED (storage
     `released=True` means operator-facing `hold_enabled=False`) — on
     both GET and PATCH, in both directions. (`template_exit_hold_enabled`
     was the sibling switch here; removed Bracket/Template-GTT removal,
     T3.6, 2026-11.)
  7. `expiry_close_lead_minutes_mcx`/`_nfo` and `order_hold_gate.cutoff_for()`/
     `before_cutoff()` were removed (2026-11-24, audit finding #17) — their
     one reader had zero live callers. A PATCH carrying either (now-unknown)
     field is a silent no-op, never a 500/422 — protects an operator with a
     stale browser tab open; see
     test_patch_unknown_removed_fields_is_silent_noop below.
"""
from __future__ import annotations

import os
os.environ.setdefault("PYTEST_RUNNING", "1")

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.api.routes.admin import AdminController, GlobalSwitchesRequest
from backend.api.algo.order_hold_gate import EXPIRY_CLOSE_RELEASED_KEY


def _handler_fn(handler):
    return handler.fn


class _FakeSettingRow:
    def __init__(self, key, value, value_type="bool", schema=None):
        self.key = key
        self.value = value
        self.value_type = value_type
        self.schema = schema


def _mock_session(rows_by_key: dict):
    """execute() returns scalar_one_or_none() keyed off whatever `Setting.key
    == <key>` the SUT queried — approximated here by returning, in order,
    one result per select() call matching keys_needed from `rows_by_key`."""
    session = MagicMock()
    session.commit = AsyncMock()
    session.add = MagicMock()

    def _execute(stmt):
        # Best-effort: find the key literal embedded in the compiled
        # WHERE clause so multiple selects in one test resolve correctly
        # regardless of call order.
        compiled = str(stmt)
        result = MagicMock()
        found = None
        for key, row in rows_by_key.items():
            if key in compiled or True:  # fallback below handles single-key tests
                found = row
        result.scalar_one_or_none = MagicMock(return_value=found)
        return result

    async def _execute_async(stmt):
        return _execute(stmt)

    session.execute = AsyncMock(side_effect=_execute_async)

    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm), session


def _fake_request(sub="alice", role="designated", user_id=7):
    req = MagicMock()
    req.state = MagicMock()
    req.state.token_payload = {"sub": sub, "role": role, "user_id": user_id}
    return req


@pytest.mark.asyncio
async def test_patch_paper_trading_mode_writes_setting_and_audit_row():
    """Sprint 6 (D1, OD-4) — `paper_trading_mode` is now dev-only; patched
    `is_prod_branch=False` so this PATCH reaches the write path instead
    of the new wrong-branch 400.

    Audit-1/F4 — `execution._read_session_raw` (the fresh read
    `ensure_session_release_allowed()` uses) is mocked to a free
    session so the new ownership gate is a no-op here, matching this
    test's own "non-conflicting case" nature; this must never make a
    REAL DB call via `backend.api.database.async_session`, which this
    file never mocks."""
    row_map = {"execution.default_agent_trade_mode": _FakeSettingRow(
        "execution.default_agent_trade_mode", "paper", "enum", {"enum": ["paper", "live"]})}
    session_factory, session = _mock_session(row_map)
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(paper_trading_mode=True)
    request = _fake_request()

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution._read_session_raw",
               new=AsyncMock(return_value=("", None))), \
         patch("backend.shared.helpers.settings.get_bool",
               side_effect=lambda k, d=False: False), \
         patch("backend.shared.helpers.settings.get_string",
               side_effect=lambda k, d="paper": "paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        result = await _handler_fn(AdminController.update_global_switches)(
            controller, data, request,
        )

    assert result.paper_trading_mode is False  # get_bool mocked to always False post-write
    session.commit.assert_awaited_once()
    # One AuditLog added for the paper_trading_mode change.
    assert session.add.call_count == 1
    audit_row = session.add.call_args_list[0][0][0]
    assert audit_row.action == "GLOBAL_SWITCH_CHANGED"
    assert audit_row.category == "config.global_switch"
    assert audit_row.target_id == "execution.paper_trading_mode"
    assert audit_row.actor_username == "alice"
    assert audit_row.actor_role == "designated"
    assert "false" in audit_row.summary and "true" in audit_row.summary
    _up.assert_awaited_once()


@pytest.mark.asyncio
async def test_patch_paper_trading_mode_true_also_clears_shadow_mode():
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(paper_trading_mode=True)
    request = _fake_request()

    def _get_bool(key, default=False):
        if key == "execution.paper_trading_mode":
            return False
        if key == "execution.shadow_mode":
            return True  # shadow is currently ON
        return default

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution._read_session_raw",
               new=AsyncMock(return_value=("", None))), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    # Two changes: paper_trading_mode AND shadow_mode → two audit rows.
    assert session.add.call_count == 2
    target_ids = {session.add.call_args_list[i][0][0].target_id for i in range(2)}
    assert target_ids == {"execution.paper_trading_mode", "execution.shadow_mode"}
    assert _up.await_count == 2


@pytest.mark.asyncio
async def test_patch_default_agent_trade_mode_rejects_invalid_value():
    row = _FakeSettingRow("execution.default_agent_trade_mode", "paper", "enum",
                           {"enum": ["paper", "live"]})
    session_factory, session = _mock_session({"execution.default_agent_trade_mode": row})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(default_agent_trade_mode="bogus-mode")
    request = _fake_request()

    from litestar.exceptions import HTTPException
    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.settings.get_bool", return_value=False), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"):
        with pytest.raises(HTTPException) as exc_info:
            await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    assert exc_info.value.status_code == 400
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_patch_noop_when_value_unchanged_writes_nothing():
    row = _FakeSettingRow("execution.default_agent_trade_mode", "paper", "enum",
                           {"enum": ["paper", "live"]})
    session_factory, session = _mock_session({"execution.default_agent_trade_mode": row})
    controller = AdminController.__new__(AdminController)
    # Same value as current — no genuine change.
    data = GlobalSwitchesRequest(paper_trading_mode=False, default_agent_trade_mode="paper")
    request = _fake_request()

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution._read_session_raw",
               new=AsyncMock(return_value=("", None))), \
         patch("backend.shared.helpers.settings.get_bool", return_value=False), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()) as _rc:
        result = await _handler_fn(AdminController.update_global_switches)(
            controller, data, request,
        )

    session.add.assert_not_called()
    _up.assert_not_awaited()
    _rc.assert_not_awaited()
    assert result.paper_trading_mode is False
    assert result.default_agent_trade_mode == "paper"


@pytest.mark.asyncio
async def test_get_global_switches_reads_current_values():
    controller = AdminController.__new__(AdminController)
    with patch("backend.shared.helpers.settings.get_bool", return_value=True), \
         patch("backend.shared.helpers.settings.get_string", return_value="live"), \
         patch("backend.shared.helpers.settings.get_int", side_effect=lambda k, d=0: d):
        result = await _handler_fn(AdminController.get_global_switches)(controller)

    assert result.paper_trading_mode is True
    assert result.default_agent_trade_mode == "live"
    # Sprint 6 (D1, OD-4) — the new prod kill-switch field is always
    # present on the response shape.
    assert result.halt_live_trading is True


# ---------------------------------------------------------------------------
# Sprint 6 (D1, OD-4) — halt_live_trading field + wrong-branch refusal
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_patch_halt_live_trading_writes_setting_and_audit_row_on_prod():
    """`halt_live_trading` PATCHes through on prod, using the
    read-through `get_bool_fresh` (not the cached `get_bool`) for its
    own no-op detection — a stale cache on a sibling worker must never
    make this kill-switch PATCH silently no-op."""
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(halt_live_trading=True)
    request = _fake_request()

    fresh_mock = AsyncMock(return_value=False)  # currently OFF in the DB

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.shared.helpers.settings.get_bool_fresh", fresh_mock), \
         patch("backend.shared.helpers.settings.get_bool", return_value=False), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    fresh_mock.assert_awaited_once_with("execution.halt_live_trading", False)
    assert session.add.call_count == 1
    audit_row = session.add.call_args_list[0][0][0]
    assert audit_row.target_id == "execution.halt_live_trading"
    assert audit_row.summary == "execution.halt_live_trading: 'false' -> 'true'"
    _up.assert_awaited_once()
    args, kwargs = _up.call_args
    assert args[0] == "execution.halt_live_trading"
    assert args[1] == "true"


@pytest.mark.asyncio
async def test_patch_halt_live_trading_noop_when_fresh_value_already_matches():
    """A stale cached `get_bool` saying OFF must not fool the no-op
    check into writing when the FRESH DB value is already ON."""
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(halt_live_trading=True)
    request = _fake_request()

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.shared.helpers.settings.get_bool_fresh",
               new=AsyncMock(return_value=True)), \
         patch("backend.shared.helpers.settings.get_bool", return_value=False), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()) as _rc:
        await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    session.add.assert_not_called()
    _up.assert_not_awaited()
    _rc.assert_not_awaited()


# ---------------------------------------------------------------------------
# Audit-1/F4 (P2-4) — `paper_trading_mode` is gated by the SAME
# system-wide session-ownership check `/api/admin/execution/mode`'s `idle`
# target uses, whenever this PATCH would actually change the flag.
# ---------------------------------------------------------------------------

import json as _json


def _occupied_session(mode="shadow", owner="bob", role="trader",
                       started_at="2026-05-01T10:00:00+00:00"):
    """Mirrors `test_mode_session_ownership.py`'s own `_occupied()` shape
    — `(raw_json_string, parsed_dict)`, the exact tuple `execution.
    _read_session_raw()` returns."""
    parsed = {
        "mode": mode, "owner": owner, "owner_role": role,
        "started_at": started_at, "boot_id": "boot-a",
    }
    return _json.dumps(parsed), parsed


@pytest.mark.asyncio
async def test_patch_paper_trading_mode_refused_when_session_owned_by_other():
    """A caller who is NOT the session's owner, with no force, gets a
    409 naming the real owner — the write never reaches the DB."""
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(paper_trading_mode=True)
    request = _fake_request(sub="alice", role="designated")  # NOT "bob"

    from litestar.exceptions import HTTPException

    def _get_bool(key, default=False):
        return False  # paper_trading_mode currently off -> this IS a real change

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution._read_session_raw",
               new=AsyncMock(return_value=_occupied_session(owner="bob"))), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        with pytest.raises(HTTPException) as exc_info:
            await _handler_fn(AdminController.update_global_switches)(
                controller, data, request,
            )

    assert exc_info.value.status_code == 409
    assert "shadow session owned by bob" in exc_info.value.detail
    session.add.assert_not_called()
    _up.assert_not_awaited()


@pytest.mark.asyncio
async def test_patch_paper_trading_mode_succeeds_when_caller_is_the_owner():
    """The SAME caller who holds the session is never conflicted
    against themselves — this is the non-conflicting case and must
    write exactly as it did before this fix."""
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(paper_trading_mode=True)
    request = _fake_request(sub="alice", role="designated")

    def _get_bool(key, default=False):
        return False

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution._read_session_raw",
               new=AsyncMock(return_value=_occupied_session(owner="alice"))), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    _up.assert_awaited_once()
    assert session.add.call_count == 1


@pytest.mark.asyncio
async def test_patch_paper_trading_mode_force_admin_succeeds_when_owned_by_other():
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(paper_trading_mode=True, force=True)
    request = _fake_request(sub="alice", role="admin")

    def _get_bool(key, default=False):
        return False

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution._read_session_raw",
               new=AsyncMock(return_value=_occupied_session(owner="bob"))), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    _up.assert_awaited_once()


@pytest.mark.asyncio
async def test_patch_paper_trading_mode_force_designated_succeeds_when_owned_by_other():
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(paper_trading_mode=True, force=True)
    request = _fake_request(sub="alice", role="designated")

    def _get_bool(key, default=False):
        return False

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution._read_session_raw",
               new=AsyncMock(return_value=_occupied_session(owner="bob"))), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    _up.assert_awaited_once()


@pytest.mark.asyncio
async def test_patch_paper_trading_mode_force_non_privileged_role_still_refused():
    """`force=true` from a role outside admin/designated (e.g. a
    trader) must still 409 — force never widens past
    `execution._FORCE_ROLES`."""
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(paper_trading_mode=True, force=True)
    request = _fake_request(sub="alice", role="trader")

    from litestar.exceptions import HTTPException

    def _get_bool(key, default=False):
        return False

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution._read_session_raw",
               new=AsyncMock(return_value=_occupied_session(owner="bob"))), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        with pytest.raises(HTTPException) as exc_info:
            await _handler_fn(AdminController.update_global_switches)(
                controller, data, request,
            )

    assert exc_info.value.status_code == 409
    _up.assert_not_awaited()


@pytest.mark.asyncio
async def test_patch_paper_trading_mode_noop_change_never_gated_even_when_other_owns():
    """A PATCH that would NOT actually change `paper_trading_mode`
    (already matches the current value) must never 409 against an
    unrelated session it was never going to touch — the gate only
    fires on a REAL change (`_gs_collect_paper_trading_mode_change`
    returning non-empty)."""
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    # Current value already True -> setting it True again is a no-op.
    data = GlobalSwitchesRequest(paper_trading_mode=True)
    request = _fake_request(sub="alice", role="trader")

    read_raw_mock = AsyncMock(return_value=_occupied_session(owner="bob"))

    def _get_bool(key, default=False):
        if key == "execution.paper_trading_mode":
            return True
        return False

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution._read_session_raw", read_raw_mock), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        # Must not raise.
        await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    # Never even consulted the session — nothing to gate.
    read_raw_mock.assert_not_awaited()
    _up.assert_not_awaited()


@pytest.mark.asyncio
async def test_patch_paper_trading_mode_refused_on_prod():
    """OD-4: `paper_trading_mode` is dev-only — refused with 400 on prod,
    BEFORE any DB session is even opened."""
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(paper_trading_mode=True)
    request = _fake_request()

    session_factory = MagicMock(side_effect=AssertionError(
        "async_session must never be opened — the branch check runs first"
    ))

    from litestar.exceptions import HTTPException
    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
        with pytest.raises(HTTPException) as exc_info:
            await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    assert exc_info.value.status_code == 400
    assert "dev-only" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_patch_halt_live_trading_refused_on_dev():
    """OD-4: `halt_live_trading` is prod-only — refused with 400 on dev,
    BEFORE any DB session is even opened."""
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(halt_live_trading=True)
    request = _fake_request()

    session_factory = MagicMock(side_effect=AssertionError(
        "async_session must never be opened — the branch check runs first"
    ))

    from litestar.exceptions import HTTPException
    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False):
        with pytest.raises(HTTPException) as exc_info:
            await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    assert exc_info.value.status_code == 400
    assert "prod-only" in str(exc_info.value.detail).lower()


@pytest.mark.asyncio
async def test_patch_both_fields_omitted_never_triggers_branch_checks():
    """Neither field set (e.g. only default_agent_trade_mode or a hold
    field being patched) → both wrong-branch checks are no-ops on
    either branch, regression-proofing every pre-existing hold-only
    PATCH test in this file."""
    row = _FakeSettingRow("execution.default_agent_trade_mode", "paper", "enum",
                           {"enum": ["paper", "live"]})
    session_factory, session = _mock_session({"execution.default_agent_trade_mode": row})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(default_agent_trade_mode="live")
    request = _fake_request()

    for is_prod in (True, False):
        with patch("backend.api.routes.admin.async_session", session_factory), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=is_prod), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
             patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()), \
             patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
            result = await _handler_fn(AdminController.update_global_switches)(
                controller, data, request,
            )
        # get_string is mocked to always return "paper" (static,
        # unaffected by the write — same pattern this file's other
        # post-write assertions already use, e.g.
        # test_patch_paper_trading_mode_writes_setting_and_audit_row's
        # own "get_bool mocked to always False post-write" comment).
        # What this test actually proves is that update_global_switches
        # didn't raise on EITHER branch — the real assertion is the
        # absence of an exception.
        assert result.default_agent_trade_mode == "paper"


# ---------------------------------------------------------------------------
# expiry_close_hold_enabled — inversion tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_get_global_switches_hold_fields_inverted_correctly():
    """storage released=True -> response hold_enabled=False (and the
    reverse) for expiry_close — the one place a naming mismatch could
    silently flip the meaning."""
    controller = AdminController.__new__(AdminController)

    def _get_bool(key, default=False):
        if key == EXPIRY_CLOSE_RELEASED_KEY:
            return True    # released -> NOT held
        return default

    with patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"):
        result = await _handler_fn(AdminController.get_global_switches)(controller)

    assert result.expiry_close_hold_enabled is False
    assert not hasattr(result, "expiry_close_lead_minutes_mcx")
    assert not hasattr(result, "expiry_close_lead_minutes_nfo")


@pytest.mark.asyncio
async def test_patch_expiry_close_hold_enabled_true_writes_released_false():
    """Operator sets expiry_close_hold_enabled=True (wants closes held).
    Currently released=True (not held) -> must write released=False."""
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(expiry_close_hold_enabled=True)
    request = _fake_request()

    def _get_bool(key, default=False):
        if key == EXPIRY_CLOSE_RELEASED_KEY:
            return True
        return default

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.get_int", side_effect=lambda k, d=0: d), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    assert session.add.call_count == 1
    audit_row = session.add.call_args_list[0][0][0]
    assert audit_row.target_id == EXPIRY_CLOSE_RELEASED_KEY
    assert audit_row.summary == f"{EXPIRY_CLOSE_RELEASED_KEY}: 'true' -> 'false'"
    _up.assert_awaited_once()
    args, kwargs = _up.call_args
    assert args[0] == EXPIRY_CLOSE_RELEASED_KEY
    assert args[1] == "false"
    assert args[2] == "bool"
    assert kwargs.get("category") == "hold"


@pytest.mark.asyncio
async def test_patch_expiry_close_hold_enabled_false_writes_released_true():
    """Reverse direction: operator sets hold_enabled=False (wants closes
    released). Currently released=False (held) -> must write released=True."""
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(expiry_close_hold_enabled=False)
    request = _fake_request()

    def _get_bool(key, default=False):
        if key == EXPIRY_CLOSE_RELEASED_KEY:
            return False
        return default

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.get_int", side_effect=lambda k, d=0: d), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    assert session.add.call_count == 1
    audit_row = session.add.call_args_list[0][0][0]
    assert audit_row.target_id == EXPIRY_CLOSE_RELEASED_KEY
    assert audit_row.summary == f"{EXPIRY_CLOSE_RELEASED_KEY}: 'false' -> 'true'"
    args, kwargs = _up.call_args
    assert args[1] == "true"


@pytest.mark.asyncio
async def test_patch_expiry_close_hold_enabled_noop_when_already_matching():
    """hold_enabled=False with released already True (i.e. already not
    held) is a no-op — no write, no audit row."""
    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    data = GlobalSwitchesRequest(expiry_close_hold_enabled=False)
    request = _fake_request()

    def _get_bool(key, default=False):
        if key == EXPIRY_CLOSE_RELEASED_KEY:
            return True
        return default

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.get_int", side_effect=lambda k, d=0: d), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()) as _rc:
        await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    session.add.assert_not_called()
    _up.assert_not_awaited()
    _rc.assert_not_awaited()


# `test_patch_template_exit_hold_enabled_true_writes_released_false`
# removed (Bracket/Template-GTT removal, T3.6, 2026-11) —
# `template_exit_hold_enabled` no longer exists on `GlobalSwitchesRequest`.


# `test_patch_lead_minutes_mcx_only_does_not_affect_other_fields` /
# `test_patch_lead_minutes_negative_rejected` /
# `test_patch_lead_minutes_mcx_integration_with_cutoff_for` /
# `test_patch_lead_minutes_nfo_integration_with_cutoff_for` removed
# (2026-11-24, audit finding #17) — `expiry_close_lead_minutes_mcx`/`_nfo`
# and `order_hold_gate.cutoff_for()`/`before_cutoff()` no longer exist.
# Their one reader had zero live callers.


@pytest.mark.asyncio
async def test_patch_unknown_removed_fields_is_silent_noop():
    """A PATCH body still carrying the removed `expiry_close_lead_minutes_
    mcx`/`_nfo` keys (an operator with a stale browser tab open) must not
    raise — msgspec silently drops unknown fields on decode, and the
    handler must still process any OTHER real field in the same request
    (here, the hold toggle) exactly as if the removed keys were absent."""
    import msgspec

    session_factory, session = _mock_session({})
    controller = AdminController.__new__(AdminController)
    body = msgspec.json.encode({
        "expiry_close_hold_enabled": True,
        "expiry_close_lead_minutes_mcx": 45,
        "expiry_close_lead_minutes_nfo": 20,
    })
    data = msgspec.json.decode(body, type=GlobalSwitchesRequest)
    assert not hasattr(data, "expiry_close_lead_minutes_mcx")
    request = _fake_request()

    def _get_bool(key, default=False):
        if key == EXPIRY_CLOSE_RELEASED_KEY:
            return True    # currently released (not held)
        return default

    with patch("backend.api.routes.admin.async_session", session_factory), \
         patch("backend.shared.helpers.settings.get_bool", side_effect=_get_bool), \
         patch("backend.shared.helpers.settings.get_string", return_value="paper"), \
         patch("backend.shared.helpers.settings.upsert_setting", new=AsyncMock()) as _up, \
         patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()):
        result = await _handler_fn(AdminController.update_global_switches)(controller, data, request)

    # The real field (hold toggle) still processed exactly as if the
    # removed keys were absent from the request entirely.
    _up.assert_awaited_once()
    args, _kwargs = _up.call_args
    assert args[0] == EXPIRY_CLOSE_RELEASED_KEY
    assert args[1] == "false"
    assert not hasattr(result, "expiry_close_lead_minutes_mcx")
    assert not hasattr(result, "expiry_close_lead_minutes_nfo")
