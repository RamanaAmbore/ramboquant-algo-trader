"""
Tests for G5 (audit iteration 2) — `SimulatorController.stop()` /
`SimulatorController.step()` / `ReplayController.stop()` ownership gate.

Confirmed bug: all three route handlers took no `Request` and threaded no
caller identity at all, so ANY caller admitted by the controller's own
guard (`run_simulator` for simulator — designated/trader/risk/admin;
`admin_guard` for replay — designated/admin) could stop or single-step
ANOTHER operator's currently-running sim/replay session.

Fix: `backend.api.routes.execution.ensure_session_actor_allowed()` — a
pure, synchronous ownership check against the SPECIFIC driver's own
`_session_value` (the exact raw JSON that driver's own acquire stored),
never a fresh read of the shared `execution.active_session` DB row (that
row can be held by an unrelated paper/shadow session while this driver
itself holds nothing — see the helper's own docstring). Allowed when the
caller IS the recorded owner, or when `role` is force-capable
(`_FORCE_ROLES` = admin/designated) — no separate `force=true` opt-in is
required for this override, unlike a NEW session's acquire.

This file does NOT touch (and does not need to re-test) `start()`'s own
identity threading, `acquire_mode_session()`/`release_mode_session()`,
or G3's `ensure_opposite_driver_stopped()` — all already covered by
`test_mode_session_ownership.py`.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes import execution as execmod
from backend.api.routes.execution import ModeSessionConflict, ensure_session_actor_allowed

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

def _session_json(mode="sim", owner="alice", role="trader",
                   started_at="2026-01-01T00:00:00+00:00") -> str:
    return json.dumps({
        "mode": mode, "owner": owner, "owner_role": role,
        "started_at": started_at, "boot_id": "boot-a",
    })


def _fake_request(sub="alice", role="trader"):
    req = MagicMock()
    req.state.token_payload = {"sub": sub, "role": role}
    return req


# ---------------------------------------------------------------------------
# Pure helper — backend.api.routes.execution.ensure_session_actor_allowed
# ---------------------------------------------------------------------------

class TestEnsureSessionActorAllowed:
    async def test_none_session_value_always_allowed_regardless_of_caller(self):
        """Nothing running (driver holds no session) is always a no-op —
        requirement #5 in the task brief: 'stop()/step() should behave
        as they do today' when nothing is active."""
        ensure_session_actor_allowed(None, "bob", "trader")  # must not raise
        ensure_session_actor_allowed(None, None, None)       # anonymous caller too

    async def test_same_owner_allowed_no_force_needed(self):
        ensure_session_actor_allowed(_session_json(owner="alice"), "alice", "trader")

    async def test_different_owner_non_force_role_raises_conflict(self):
        with pytest.raises(ModeSessionConflict) as exc_info:
            ensure_session_actor_allowed(
                _session_json(mode="sim", owner="alice", started_at="2026-01-01T00:00:00+00:00"),
                "bob", "trader",
            )
        assert exc_info.value.owner == "alice"
        assert exc_info.value.mode == "sim"

    async def test_different_owner_risk_role_also_refused(self):
        """`risk` is admitted by `run_simulator` but is NOT in
        `_FORCE_ROLES` — confirms the gate is role-specific, not merely
        "any privileged-sounding role"."""
        with pytest.raises(ModeSessionConflict):
            ensure_session_actor_allowed(_session_json(owner="alice"), "carol", "risk")

    async def test_admin_role_can_override_a_different_owner(self):
        ensure_session_actor_allowed(_session_json(owner="alice"), "bob", "admin")

    async def test_designated_role_can_override_a_different_owner(self):
        ensure_session_actor_allowed(_session_json(owner="alice"), "bob", "designated")

    async def test_malformed_session_value_treated_as_owner_none(self):
        """A corrupt/non-JSON stored value never crashes this check —
        `_parse_session_value()` already returns `None` on malformed
        input (see execution.py), so `owner` resolves to `None`, same
        as the documented start_run() residual below."""
        with pytest.raises(ModeSessionConflict):
            ensure_session_actor_allowed("not-json-at-all", "bob", "trader")
        # ...but a force-capable role still gets through.
        ensure_session_actor_allowed("not-json-at-all", "bob", "admin")


class TestEnsureSessionActorAllowedOwnerNoneResidual:
    """Dedicated coverage for the documented, deliberate `start_run()`
    tradeoff: a `SimDriver.start_run()` multi-iteration session is
    acquired anonymously (`user=None, role=None`), so its recorded
    `owner` is always `None`. This function treats `owner=None` as
    FOREIGN — matching `_ensure_opposite_driver_release_allowed()`'s own
    identical, pre-existing convention — so a non-admin/designated
    caller who started their OWN multi-iteration run cannot stop it
    through this gate. Only an admin/designated caller can."""

    async def test_owner_none_refuses_a_non_force_role_even_for_its_own_run(self):
        anon_session = _session_json(mode="sim", owner=None, role=None)
        with pytest.raises(ModeSessionConflict) as exc_info:
            ensure_session_actor_allowed(anon_session, "trader1", "trader")
        assert exc_info.value.owner is None

    async def test_owner_none_allows_a_force_capable_role(self):
        anon_session = _session_json(mode="sim", owner=None, role=None)
        ensure_session_actor_allowed(anon_session, "admin1", "admin")  # must not raise


# ---------------------------------------------------------------------------
# SimulatorController.stop()
# ---------------------------------------------------------------------------

class TestSimulatorStopOwnership:
    async def test_owner_can_stop_own_session(self):
        from backend.api.routes.simulator import SimulatorController

        controller = SimulatorController.__new__(SimulatorController)
        stop_fn = SimulatorController.stop.fn
        mock_driver = MagicMock()
        mock_driver._session_value = _session_json(owner="alice")
        mock_driver.stop = AsyncMock(return_value={"active": False})

        with patch("backend.api.routes.simulator.get_driver", return_value=mock_driver):
            result = await stop_fn(controller, _fake_request(sub="alice", role="trader"))

        mock_driver.stop.assert_awaited_once()
        assert result == {"active": False}

    async def test_non_owner_non_force_role_refused_with_409(self):
        from backend.api.routes.simulator import SimulatorController

        controller = SimulatorController.__new__(SimulatorController)
        stop_fn = SimulatorController.stop.fn
        mock_driver = MagicMock()
        mock_driver._session_value = _session_json(
            mode="sim", owner="alice", started_at="2026-01-01T00:00:00+00:00",
        )
        mock_driver.stop = AsyncMock(return_value={"active": True})

        with patch("backend.api.routes.simulator.get_driver", return_value=mock_driver):
            with pytest.raises(HTTPException) as exc_info:
                await stop_fn(controller, _fake_request(sub="bob", role="trader"))

        assert exc_info.value.status_code == 409
        assert "sim session owned by alice" in exc_info.value.detail
        # The disruptive call must never have been reached.
        mock_driver.stop.assert_not_awaited()

    async def test_force_capable_role_can_stop_someone_elses_session(self):
        from backend.api.routes.simulator import SimulatorController

        controller = SimulatorController.__new__(SimulatorController)
        stop_fn = SimulatorController.stop.fn
        mock_driver = MagicMock()
        mock_driver._session_value = _session_json(owner="alice")
        mock_driver.stop = AsyncMock(return_value={"active": False})

        with patch("backend.api.routes.simulator.get_driver", return_value=mock_driver):
            result = await stop_fn(controller, _fake_request(sub="bob", role="admin"))

        mock_driver.stop.assert_awaited_once()
        assert result == {"active": False}

    async def test_no_active_session_is_an_unchanged_passthrough(self):
        """Requirement #5 — nothing running means stop() behaves exactly
        as it did before this fix, for ANY caller including a non-owner,
        non-force-role one."""
        from backend.api.routes.simulator import SimulatorController

        controller = SimulatorController.__new__(SimulatorController)
        stop_fn = SimulatorController.stop.fn
        mock_driver = MagicMock()
        mock_driver._session_value = None
        mock_driver.stop = AsyncMock(return_value={"active": False, "run_active": False})

        with patch("backend.api.routes.simulator.get_driver", return_value=mock_driver):
            result = await stop_fn(controller, _fake_request(sub="bob", role="trader"))

        mock_driver.stop.assert_awaited_once()
        assert result == {"active": False, "run_active": False}


# ---------------------------------------------------------------------------
# SimulatorController.step()
# ---------------------------------------------------------------------------

class TestSimulatorStepOwnership:
    async def test_owner_can_step_own_session(self):
        from backend.api.routes.simulator import SimulatorController

        controller = SimulatorController.__new__(SimulatorController)
        step_fn = SimulatorController.step.fn
        mock_driver = MagicMock()
        mock_driver._session_value = _session_json(owner="alice")
        mock_driver.step = MagicMock(return_value={"tick_index": 1})

        with patch("backend.api.routes.simulator.get_driver", return_value=mock_driver):
            result = await step_fn(controller, _fake_request(sub="alice", role="trader"))

        mock_driver.step.assert_called_once()
        assert result == {"tick_index": 1}

    async def test_non_owner_non_force_role_refused_with_409(self):
        """Same ownership rule as stop() — stepping mutates shared
        driver state (prices/positions/tick_index) even while another
        operator's run is active, so it gets the identical gate."""
        from backend.api.routes.simulator import SimulatorController

        controller = SimulatorController.__new__(SimulatorController)
        step_fn = SimulatorController.step.fn
        mock_driver = MagicMock()
        mock_driver._session_value = _session_json(
            mode="sim", owner="alice", started_at="2026-01-01T00:00:00+00:00",
        )
        mock_driver.step = MagicMock(return_value={"tick_index": 1})

        with patch("backend.api.routes.simulator.get_driver", return_value=mock_driver):
            with pytest.raises(HTTPException) as exc_info:
                await step_fn(controller, _fake_request(sub="bob", role="trader"))

        assert exc_info.value.status_code == 409
        assert "sim session owned by alice" in exc_info.value.detail
        mock_driver.step.assert_not_called()

    async def test_force_capable_role_can_step_someone_elses_session(self):
        from backend.api.routes.simulator import SimulatorController

        controller = SimulatorController.__new__(SimulatorController)
        step_fn = SimulatorController.step.fn
        mock_driver = MagicMock()
        mock_driver._session_value = _session_json(owner="alice")
        mock_driver.step = MagicMock(return_value={"tick_index": 2})

        with patch("backend.api.routes.simulator.get_driver", return_value=mock_driver):
            result = await step_fn(controller, _fake_request(sub="bob", role="designated"))

        mock_driver.step.assert_called_once()
        assert result == {"tick_index": 2}

    async def test_no_active_session_preserves_sim_guard_error_mapping(self):
        """Requirement #5 for step() specifically — the pre-existing
        `SimGuardError -> HTTP 400` mapping (branch-disabled / no
        scenario loaded) must survive this fix byte-for-byte when
        nothing is running."""
        from backend.api.algo.sim.driver import SimGuardError
        from backend.api.routes.simulator import SimulatorController

        controller = SimulatorController.__new__(SimulatorController)
        step_fn = SimulatorController.step.fn
        mock_driver = MagicMock()
        mock_driver._session_value = None
        mock_driver.step = MagicMock(side_effect=SimGuardError("No scenario loaded."))

        with patch("backend.api.routes.simulator.get_driver", return_value=mock_driver):
            with pytest.raises(HTTPException) as exc_info:
                await step_fn(controller, _fake_request(sub="bob", role="trader"))

        assert exc_info.value.status_code == 400
        assert "No scenario loaded" in exc_info.value.detail


# ---------------------------------------------------------------------------
# ReplayController.stop() — mirror of the Simulator set, 3 tests.
#
# `ReplayController`'s controller-level guard is `admin_guard`, which
# admits EXACTLY `_FORCE_ROLES` ("designated", "admin") — the identical
# set `ensure_session_actor_allowed()` treats as force-capable. So over
# a real HTTP call, a non-owner/non-force-role caller can never reach
# this handler in the first place: the guard itself already refuses
# them before the route body runs. The "non-owner refused" test below
# therefore calls the route handler FUNCTION directly (bypassing the
# guard stack entirely), proving the ownership logic itself is correct
# independent of the guard — defense in depth, should `admin_guard`'s
# admitted-role set ever widen in the future — rather than a scenario
# reachable via a real HTTP request today.
# ---------------------------------------------------------------------------

class TestReplayStopOwnership:
    async def test_owner_can_stop_own_session(self):
        from backend.api.routes.replay import ReplayController

        controller = ReplayController.__new__(ReplayController)
        stop_fn = ReplayController.stop.fn
        mock_driver = MagicMock()
        mock_driver._session_value = _session_json(mode="replay", owner="alice", role="admin")
        mock_driver.stop = AsyncMock(return_value={"active": False})

        with patch("backend.api.routes.replay.get_replay_driver", return_value=mock_driver):
            result = await stop_fn(controller, _fake_request(sub="alice", role="admin"))

        mock_driver.stop.assert_awaited_once()
        assert result == {"active": False}

    async def test_non_owner_non_force_role_refused_with_409(self):
        """Not reachable over real HTTP (admin_guard already blocks a
        non-admin/designated caller) — exercises the handler function
        directly to pin the ownership logic itself. See class docstring."""
        from backend.api.routes.replay import ReplayController

        controller = ReplayController.__new__(ReplayController)
        stop_fn = ReplayController.stop.fn
        mock_driver = MagicMock()
        mock_driver._session_value = _session_json(
            mode="replay", owner="alice", started_at="2026-02-01T00:00:00+00:00",
        )
        mock_driver.stop = AsyncMock(return_value={"active": True})

        with patch("backend.api.routes.replay.get_replay_driver", return_value=mock_driver):
            with pytest.raises(HTTPException) as exc_info:
                # A hand-crafted call with a non-admin/designated role —
                # the guard would refuse this before the handler ran;
                # this proves the handler's OWN gate independently.
                await stop_fn(controller, _fake_request(sub="bob", role="trader"))

        assert exc_info.value.status_code == 409
        assert "replay session owned by alice" in exc_info.value.detail
        mock_driver.stop.assert_not_awaited()

    async def test_force_capable_role_can_stop_someone_elses_session(self):
        from backend.api.routes.replay import ReplayController

        controller = ReplayController.__new__(ReplayController)
        stop_fn = ReplayController.stop.fn
        mock_driver = MagicMock()
        mock_driver._session_value = _session_json(mode="replay", owner="alice", role="admin")
        mock_driver.stop = AsyncMock(return_value={"active": False})

        with patch("backend.api.routes.replay.get_replay_driver", return_value=mock_driver):
            result = await stop_fn(controller, _fake_request(sub="bob", role="designated"))

        mock_driver.stop.assert_awaited_once()
        assert result == {"active": False}

    async def test_no_active_session_is_an_unchanged_passthrough(self):
        from backend.api.routes.replay import ReplayController

        controller = ReplayController.__new__(ReplayController)
        stop_fn = ReplayController.stop.fn
        mock_driver = MagicMock()
        mock_driver._session_value = None
        mock_driver.stop = AsyncMock(return_value={"active": False})

        with patch("backend.api.routes.replay.get_replay_driver", return_value=mock_driver):
            result = await stop_fn(controller, _fake_request(sub="bob", role="trader"))

        mock_driver.stop.assert_awaited_once()
        assert result == {"active": False}
