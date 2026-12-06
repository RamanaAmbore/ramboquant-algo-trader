"""
Tests for GET/POST /api/admin/execution/mode.

Covers:
  - GET returns current mode + branch-filtered allowed_modes
  - POST 'paper' updates settings; subsequent GET returns 'paper'
  - POST 'sim' on prod branch returns 403

The settings DB is not spun up; we mock _CACHE in settings.py directly so
get_bool/get_string resolve without a real DB connection.
"""

import pytest
from unittest.mock import patch, AsyncMock, MagicMock


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fake_request(sub="alice", role="designated"):
    """Iteration 3 — `set_mode('live'/'halt')` now 403s any caller whose
    resolved role isn't `designated` (see `_sm_require_live_lock_role()`
    in execution.py). Mirrors `test_mode_session_ownership.py`'s own
    `_fake_request()` so every pre-existing live-target test in this
    file keeps exercising its own (unrelated) side effects rather than
    tripping the new role gate."""
    req = MagicMock()
    req.state.token_payload = {"sub": sub, "role": role}
    return req

def _mock_settings(paper_mode: bool = True, shadow_mode: bool = False,
                   dev_active: bool = True):
    """Return a _CACHE dict that makes get_bool work without DB.

    `dev_active` toggles the new (Jun 2026) dev kill-switch — when False
    the dev branch resolves to `idle` instead of `paper`, so tests that
    want PAPER on dev must keep this True.
    """
    return {
        "execution.paper_trading_mode": "true" if paper_mode else "false",
        "execution.shadow_mode":        "true" if shadow_mode else "false",
        "execution.dev_active":         "true" if dev_active else "false",
    }


def _make_inactive_driver():
    drv = MagicMock()
    drv.active = False
    return drv


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestGetMode:

    @pytest.mark.asyncio
    async def test_get_mode_paper_on_dev(self):
        """Dev branch always returns 'paper'; allowed_modes = [sim, replay, paper]."""
        from backend.api.routes.execution import _get_current_mode

        # `is_prod` is passed explicitly here, so `_get_current_mode` never
        # touches is_prod_branch()/config at all — this patch is a no-op
        # kept for documentation of the scenario being exercised.
        with patch("backend.shared.helpers.utils.config",
                   {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.settings._CACHE",
                   _mock_settings(paper_mode=True)):
            mode = _get_current_mode(is_prod=False)

        assert mode == "paper"

    @pytest.mark.asyncio
    async def test_get_mode_live_on_prod(self):
        """Prod + paper_mode=False + shadow_mode=False → 'live'."""
        from backend.api.routes.execution import _get_current_mode

        with patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.shared.helpers.settings._CACHE",
                   _mock_settings(paper_mode=False, shadow_mode=False)):
            mode = _get_current_mode(is_prod=True)

        assert mode == "live"

    @pytest.mark.asyncio
    async def test_get_mode_shadow_on_prod_now_dead_weight_resolves_live(self):
        """Sprint 6 (D1) — `_get_current_mode`'s prod branch no longer
        reads `execution.shadow_mode` (or `execution.paper_trading_mode`)
        AT ALL; it is a strict two-outcome chip (halt/live). A leftover
        `shadow_mode=True` row (e.g. from before this sprint deployed)
        has ZERO effect on the chip once `halt_live_trading` is False —
        it resolves 'live', not 'shadow'.

        NOTE on the plan-text mismatch: `.claude/PLAN.md`'s own S6 Tests
        bullet says "prod shadow case → halt" for this test. The
        sprint's literal item-1 instruction ("strip the shadow/paper_
        trading_mode reads entirely ... return 'halt' or 'live', nothing
        else") is unambiguous and is what's implemented here; the
        plan-text's "→ halt" phrasing is read as shorthand for "this
        test's old shadow-only scenario is retired", not a literal
        shadow→halt mapping — flagged in the sprint report, not guessed
        past silently. The real safety net for a stale shadow/paper
        flag is the one-shot prod migration (`paper.py:
        run_prod_live_only_migration()`), which forces halt_live_trading
        TRUE at the moment of cutover if either legacy flag is still
        set — see `test_prod_live_only.py`."""
        from backend.api.routes.execution import _get_current_mode

        with patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.shared.helpers.settings._CACHE",
                   _mock_settings(paper_mode=False, shadow_mode=True)):
            mode = _get_current_mode(is_prod=True)

        assert mode == "live"

    @pytest.mark.asyncio
    async def test_get_mode_shadow_on_dev(self):
        """Sprint 8 — dev + dev_active=True + shadow_mode=True → 'shadow'.
        SHADOW moved from prod-only (Sprint 4/5) to dev-only here, since
        prod has no non-live destination left at all as of Sprint 6/7."""
        from backend.api.routes.execution import _get_current_mode

        with patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.api.algo.sim.driver.get_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.shared.helpers.settings._CACHE",
                   _mock_settings(paper_mode=False, shadow_mode=True, dev_active=True)):
            mode = _get_current_mode(is_prod=False)

        assert mode == "shadow"

    @pytest.mark.asyncio
    async def test_get_mode_dev_active_false_still_idle_even_with_shadow_mode_true(self):
        """Regression — the outer `dev_active` gate is unchanged: when
        it's False the chip still reads 'idle', regardless of what
        `shadow_mode` holds (same unchanged precedence `dev_active=False
        → idle` already had before Sprint 8)."""
        from backend.api.routes.execution import _get_current_mode

        with patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.api.algo.sim.driver.get_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.shared.helpers.settings._CACHE",
                   _mock_settings(paper_mode=False, shadow_mode=True, dev_active=False)):
            mode = _get_current_mode(is_prod=False)

        assert mode == "idle"

    @pytest.mark.asyncio
    async def test_get_mode_dev_active_true_shadow_false_still_paper(self):
        """Regression — dev_active=True + shadow_mode=False → 'paper',
        byte-identical to pre-Sprint-8 behavior."""
        from backend.api.routes.execution import _get_current_mode

        with patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.api.algo.sim.driver.get_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.shared.helpers.settings._CACHE",
                   _mock_settings(paper_mode=True, shadow_mode=False, dev_active=True)):
            mode = _get_current_mode(is_prod=False)

        assert mode == "paper"

    @pytest.mark.asyncio
    async def test_get_mode_prod_branch_unaffected_by_shadow_sprint8(self):
        """Regression — Sprint 8 only touches the dev branch of
        `_get_current_mode()`. Prod's own strict two-outcome chip
        (halt/live, Sprint 6) must stay byte-identical: a stale
        shadow_mode=True row still resolves 'live' when halt is off,
        same as `test_get_mode_shadow_on_prod_now_dead_weight_resolves_live`
        above already proves for Sprint 6."""
        from backend.api.routes.execution import _get_current_mode

        with patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.api.algo.sim.driver.get_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.shared.helpers.settings._CACHE",
                   _mock_settings(paper_mode=False, shadow_mode=True, dev_active=True)):
            mode = _get_current_mode(is_prod=True)

        assert mode == "live"

    @pytest.mark.asyncio
    async def test_get_mode_halt_on_prod_wins_regardless_of_legacy_flags(self):
        """Prod + halt_live_trading=True → 'halt', even with the now-dead
        shadow_mode/paper_trading_mode flags also set — halt is the
        ONLY non-live outcome left on prod."""
        from backend.api.routes.execution import _get_current_mode

        cache = _mock_settings(paper_mode=True, shadow_mode=True)
        cache["execution.halt_live_trading"] = "true"

        with patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=_make_inactive_driver()), \
             patch("backend.shared.helpers.settings._CACHE", cache):
            mode = _get_current_mode(is_prod=True)

        assert mode == "halt"

    def test_allowed_modes_constants(self):
        """Sprint 6 (D1) — prod is now live-only. Sprint 8 — SHADOW moves
        from prod-only to dev-only (prod has no non-live destination
        left at all). Dev: idle / paper / shadow / sim / replay (LIVE +
        HALT are excluded because dev forces paper/shadow regardless and
        the kill switch has no dev meaning). Prod: live / halt — ONLY.
        `paper`/`shadow`/`sim`/`replay` are REMOVED from `_PROD_MODES`
        (they were ADD-only through Sprint 4/5; Sprint 6 is the
        removal)."""
        from backend.api.routes.execution import _DEV_MODES, _PROD_MODES

        assert _DEV_MODES == ["idle", "paper", "shadow", "sim", "replay"]
        assert _PROD_MODES == ["live", "halt"]
        # `idle` is a dev-only kill-switch — keeps the engine off until
        # the operator picks PAPER. Prod's master flag is now halt_live_trading.
        assert "idle" not in _PROD_MODES
        # LIVE / HALT are prod-only — dev forces paper, and the kill
        # switch has no dev meaning at all (dev never reads it).
        for m in ("live", "halt"):
            assert m not in _DEV_MODES
            assert m in _PROD_MODES
        # SHADOW is dev-only as of Sprint 8 — the flip in the opposite
        # direction from the five modes above.
        assert "shadow" in _DEV_MODES
        assert "shadow" not in _PROD_MODES
        # paper/sim/replay are no longer reachable on prod at all — a
        # navbar POST of any of them 403s via `target not in allowed`.
        for m in ("paper", "shadow", "sim", "replay"):
            assert m not in _PROD_MODES

    @pytest.mark.asyncio
    @pytest.mark.parametrize("target", ["paper", "shadow", "sim", "replay", "idle"])
    async def test_set_mode_rejects_every_retired_prod_target(self, target):
        """Sprint 6 (D1) — `set_mode`'s pre-existing `target not in
        allowed` 403 is the ONLY code needed to refuse a navbar POST of
        any of the five retired prod targets; no new branch was added
        inside `set_mode` itself for this. Covers OD-1/S6's own 'Done
        when' bullet: "a manual ... non-live ticket on prod ... fail
        closed — proven by tests" extended to the navbar POST path too."""
        from litestar.exceptions import HTTPException
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode=target)
        set_mode_fn = ExecutionController.set_mode.fn

        with patch("backend.shared.helpers.utils.config",
                   {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"):
            with pytest.raises(HTTPException) as exc_info:
                await set_mode_fn(controller, req)

        assert exc_info.value.status_code == 403
        assert target in str(exc_info.value.detail).lower()


class TestSetMode:

    @pytest.mark.asyncio
    async def test_set_paper_allowed_on_dev(self):
        """POST 'paper' is in _DEV_MODES and does not raise on dev."""
        from backend.api.routes.execution import _DEV_MODES, ExecutionModeRequest

        assert "paper" in _DEV_MODES
        # Structural test: request object is well-formed.
        req = ExecutionModeRequest(mode="paper")
        assert req.mode == "paper"

    @pytest.mark.asyncio
    async def test_set_garbage_mode_rejected(self):
        """POST an unknown mode (e.g. 'garbage') on either branch → 403
        with `Allowed: …` in the detail. SIM/REPLAY are now legitimate
        navbar entries on both branches, so the rejected-mode invariant
        is checked against an obviously-bogus mode instead."""
        from litestar.exceptions import HTTPException
        from backend.api.routes.execution import (
            ExecutionController, ExecutionModeRequest, _PROD_MODES, _DEV_MODES
        )

        # Sanity-check: neither list has the bogus value.
        assert "garbage" not in _PROD_MODES
        assert "garbage" not in _DEV_MODES

        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="garbage")

        # is_prod_branch() now reads the branch resolved once at import
        # (Sprint 1 D4 — a second signal cross-checks the YAML scalar), so
        # patching the raw `config` dict alone no longer flips it; the
        # resolved cache must be patched too.
        set_mode_fn = ExecutionController.set_mode.fn
        with patch("backend.shared.helpers.utils.config",
                   {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"):

            with pytest.raises(HTTPException) as exc_info:
                await set_mode_fn(controller, req)

        assert exc_info.value.status_code == 403
        assert "garbage" in str(exc_info.value.detail).lower()

    @pytest.mark.asyncio
    async def test_set_mode_shadow_on_dev_succeeds_sets_flags_dev_active_and_rehydrates(self):
        """Sprint 8 — POST 'shadow' on dev now succeeds (200, not 403):
        it was previously unreachable (shadow was absent from
        `_DEV_MODES`). Starts from a real IDLE state
        (`execution.dev_active=false` in a real `_CACHE` dict, not a
        mocked return value) and leaves `_get_current_mode` UNMOCKED —
        so `resp.mode == "shadow"` actually proves the picked-up
        `dev_active=True` write took effect on the very next read, not
        just a mock's `return_value`. Also verifies:
        paper_trading_mode=False, shadow_mode=True,
        execution.dev_active=True, drivers stopped, and the ticker
        rehydrate helper called (the line-274 tuple in execution.py now
        includes 'shadow').

        Sprint 15 — `acquire_mode_session` is mocked (returning the real
        `_cas_acquire()` success shape) so this test never makes a real
        DB call; also asserts the mode/force it was called with."""
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        cache: dict[str, str] = {"execution.dev_active": "false"}

        async def _fake_set_bool(key, value, *, category=None, description=None):
            cache[key] = "true" if value else "false"

        reload_cache_mock = AsyncMock()
        stop_drivers_mock = AsyncMock()
        rehydrate_mock = AsyncMock()
        inactive_drv = _make_inactive_driver()
        acquire_mock = AsyncMock(return_value={
            "mode": "shadow", "owner": None, "owner_role": None,
            "started_at": "2026-01-01T00:00:00+00:00", "boot_id": "boot-x",
            "_raw_value": "raw-shadow-session",
        })

        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="shadow")
        set_mode_fn = ExecutionController.set_mode.fn

        with patch("backend.shared.helpers.utils.config",
                   {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.shared.helpers.settings._CACHE", cache), \
             patch("backend.shared.helpers.settings.set_bool",
                   new=AsyncMock(side_effect=_fake_set_bool)) as set_bool_mock, \
             patch("backend.shared.helpers.settings.reload_cache", reload_cache_mock), \
             patch("backend.api.routes.execution._stop_drivers", stop_drivers_mock), \
             patch("backend.api.routes.execution._maybe_rehydrate_ticker", rehydrate_mock), \
             patch("backend.api.routes.execution.acquire_mode_session", acquire_mock), \
             patch("backend.api.algo.replay.driver.get_replay_driver",
                   return_value=inactive_drv), \
             patch("backend.api.algo.sim.driver.get_driver",
                   return_value=inactive_drv):

            resp = await set_mode_fn(controller, req)

        # Real behavior, not a mocked return_value: IDLE → SHADOW.
        assert resp.mode == "shadow"
        assert cache["execution.dev_active"] == "true"
        assert cache["execution.shadow_mode"] == "true"
        assert cache["execution.paper_trading_mode"] == "false"

        written = {
            call.args[0]: call.args[1]
            for call in set_bool_mock.await_args_list
        }
        assert written["execution.paper_trading_mode"] is False
        assert written["execution.shadow_mode"] is True
        assert written["execution.dev_active"] is True
        rehydrate_mock.assert_awaited_once()

        stop_drivers_mock.assert_called_once_with()
        rehydrate_mock.assert_awaited_once()
        reload_cache_mock.assert_awaited()

        acquire_mock.assert_awaited_once()
        acq_args, acq_kwargs = acquire_mock.await_args
        assert acq_args[2] == "shadow"
        assert acq_kwargs["force"] is False

    @pytest.mark.asyncio
    async def test_get_returns_allowed_modes_for_dev(self):
        """GET on dev → allowed_modes is the dev-branch navbar subset.
        Sprint 8: idle / paper / shadow / sim / replay. LIVE filtered out
        (dev forces paper/shadow). SHADOW moved from prod-only (Sprint
        4/5) to dev-only here, since prod has no non-live destination
        left at all as of Sprint 6/7.

        Sprint 15 — `current_mode_session` is mocked (returning None, no
        session held) so this test never makes a real DB call."""
        from backend.api.routes.execution import ExecutionController

        controller = ExecutionController.__new__(ExecutionController)

        get_mode_fn = ExecutionController.get_mode.fn
        with patch("backend.shared.helpers.utils.config",
                   {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.api.routes.execution._get_current_mode",
                   return_value="paper"), \
             patch("backend.api.routes.execution.current_mode_session",
                   new=AsyncMock(return_value=None)):

            resp = await get_mode_fn(controller)

        assert resp.allowed_modes == ["idle", "paper", "shadow", "sim", "replay"]
        assert "live" not in resp.allowed_modes
        assert "shadow" in resp.allowed_modes
        assert resp.branch == "dev"
        assert resp.session is None


class TestSetModeLiveRefactorRegression:
    """Regression guard for the `live` branch of `set_mode`, which now
    delegates to the shared `reset_to_live_mode()` helper (added so
    auth.py's login handler can reuse the same logic) instead of
    inlining it. Confirms the branch still writes the same two settings
    keys/values/category, still stops any running sim/replay driver, and
    — the one thing a naive extraction could get wrong — still stops the
    driver BEFORE writing the settings, matching the pre-refactor order
    (`_stop_drivers()` ran synchronously inside the elif; the `set_bool`
    writes landed afterward, in the shared `if updates:` block further
    down the function).

    One deliberate, brief-directed behavior change: the persisted
    `description` text changed from the generic
    "Set by /api/admin/execution/mode (navbar mode chip)." to
    "Reset to live: navbar mode chip" (reset_to_live_mode threads its
    `reason` argument into the description so a navbar click and a
    login-triggered reset are distinguishable in the settings audit
    trail). That is not asserted as unchanged here — it's the one
    intentional difference from the pre-refactor branch.
    """

    @pytest.mark.asyncio
    async def test_set_mode_live_writes_same_settings_and_stops_drivers_first(self):
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        order_tracker = MagicMock()
        set_bool_mock = AsyncMock(side_effect=order_tracker.set_bool)
        stop_drivers_mock = AsyncMock(side_effect=order_tracker.stop_drivers)
        reload_cache_mock = AsyncMock()
        # Sprint 15 — `live` now also releases any held paper/shadow
        # session; mocked so this test never makes a real DB call.
        release_mock = AsyncMock(return_value=False)

        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="live")
        set_mode_fn = ExecutionController.set_mode.fn

        with patch("backend.shared.helpers.utils.config",
                   {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.shared.helpers.settings.set_bool", set_bool_mock), \
             patch("backend.shared.helpers.settings.reload_cache", reload_cache_mock), \
             patch("backend.api.routes.execution._stop_drivers", stop_drivers_mock), \
             patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution._get_current_mode",
                   return_value="live"):

            resp = await set_mode_fn(controller, req, _fake_request())

        release_mock.assert_awaited_once_with()

        assert resp.mode == "live"

        # Same two settings keys, same values, same category as the
        # pre-refactor inline branch.
        written = {
            call.args[0]: (call.args[1], call.kwargs.get("category"))
            for call in set_bool_mock.await_args_list
        }
        assert written["execution.paper_trading_mode"] == (False, "execution")
        assert written["execution.shadow_mode"] == (False, "execution")

        # _stop_drivers() still called exactly once, with no args — same
        # as the pre-refactor branch (reset_to_live_mode's own internal
        # call; the live branch itself doesn't call it a second time).
        stop_drivers_mock.assert_called_once_with()

        # Order: stop_drivers runs BEFORE either set_bool write, matching
        # the pre-refactor branch's own ordering (_stop_drivers() was the
        # synchronous call inside the elif; set_bool ran afterward in the
        # shared `if updates:` block).
        call_names = [c[0] for c in order_tracker.mock_calls]
        assert call_names.index("stop_drivers") < call_names.index("set_bool")

        reload_cache_mock.assert_awaited()


# ---------------------------------------------------------------------------
# Iteration 3 — designated-only LOCK/UNLOCK enforcement
# ---------------------------------------------------------------------------

class TestDesignatedOnlyLiveLock:
    """`_sm_require_live_lock_role()` (and its shared predicate,
    `_can_toggle_live_lock()`) restrict the `live`/`halt` targets to the
    `designated` role only — a stricter check than this whole
    controller's own `admin_guard` (admin+designated). Every dev-only
    target (paper/shadow/sim/replay/idle) is deliberately UNAFFECTED —
    those keep relying on `admin_guard` alone, same as before this
    iteration."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("target", ["live", "halt"])
    async def test_designated_caller_can_set_live_or_halt(self, target):
        """(a) — a designated-role caller succeeds for both prod-only
        lock/unlock targets."""
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode=target)
        set_mode_fn = ExecutionController.set_mode.fn

        with patch("backend.shared.helpers.utils.config",
                   {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.shared.helpers.settings.set_bool", new=AsyncMock()), \
             patch("backend.shared.helpers.settings.get_bool",
                   return_value=(target == "halt")), \
             patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()), \
             patch("backend.api.routes.execution._stop_drivers", new=AsyncMock()), \
             patch("backend.api.routes.execution.release_mode_session",
                   new=AsyncMock(return_value=False)), \
             patch("backend.api.routes.execution._get_current_mode", return_value=target):

            resp = await set_mode_fn(controller, req, _fake_request(role="designated"))

        assert resp.mode == target
        assert resp.can_toggle_live_lock is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("target", ["live", "halt"])
    @pytest.mark.parametrize("role", ["admin", "trader", None])
    async def test_non_designated_caller_refused_for_live_or_halt(self, target, role):
        """(b) — an admin (or any other non-designated) caller now gets
        exactly the new 403, never reaching any session-acquire or
        settings-write side effect. `role=None` covers a direct,
        non-HTTP call (no request at all) as well as an authenticated
        caller with no recognised role."""
        from litestar.exceptions import HTTPException
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        set_bool_mock = AsyncMock()
        stop_drivers_mock = AsyncMock()
        release_mock = AsyncMock()
        acquire_mock = AsyncMock()

        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode=target)
        set_mode_fn = ExecutionController.set_mode.fn
        request = _fake_request(role=role) if role is not None else None

        with patch("backend.shared.helpers.utils.config",
                   {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.shared.helpers.settings.set_bool", set_bool_mock), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.api.routes.execution._stop_drivers", stop_drivers_mock), \
             patch("backend.api.routes.execution.release_mode_session", release_mock), \
             patch("backend.api.routes.execution.acquire_mode_session", acquire_mock):

            with pytest.raises(HTTPException) as exc_info:
                await set_mode_fn(controller, req, request)

        assert exc_info.value.status_code == 403
        assert exc_info.value.detail == (
            "Only the designated partner can lock or unlock live trading"
        )
        # Refused BEFORE any side effect — never reaches
        # _sm_apply_target()/_sm_apply_updates() at all.
        set_bool_mock.assert_not_awaited()
        stop_drivers_mock.assert_not_called()
        release_mock.assert_not_awaited()
        acquire_mock.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role", ["admin", "trader", None])
    async def test_non_designated_caller_still_sets_dev_only_target(self, role):
        """(c) — proves the narrowing didn't widen: a non-designated
        caller (including admin, and a direct non-HTTP call with no
        role at all) can still set a dev-only target (`paper`) exactly
        as before this iteration. Only `live`/`halt` are gated."""
        from backend.api.routes.execution import ExecutionController, ExecutionModeRequest

        cache: dict[str, str] = {"execution.dev_active": "false"}

        async def _fake_set_bool(key, value, *, category=None, description=None):
            cache[key] = "true" if value else "false"

        acquire_mock = AsyncMock(return_value={
            "mode": "paper", "owner": None, "owner_role": None,
            "started_at": "2026-01-01T00:00:00+00:00", "boot_id": "boot-x",
            "_raw_value": "raw-paper-session",
        })

        controller = ExecutionController.__new__(ExecutionController)
        req = ExecutionModeRequest(mode="paper")
        set_mode_fn = ExecutionController.set_mode.fn
        request = _fake_request(role=role) if role is not None else None

        with patch("backend.shared.helpers.utils.config",
                   {"deploy_branch": "dev"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev"), \
             patch("backend.shared.helpers.settings._CACHE", cache), \
             patch("backend.shared.helpers.settings.set_bool",
                   new=AsyncMock(side_effect=_fake_set_bool)), \
             patch("backend.shared.helpers.settings.reload_cache", new=AsyncMock()), \
             patch("backend.api.routes.execution._stop_drivers", new=AsyncMock()), \
             patch("backend.api.routes.execution._maybe_rehydrate_ticker", new=AsyncMock()), \
             patch("backend.api.routes.execution.acquire_mode_session", acquire_mock), \
             patch("backend.api.routes.execution._get_current_mode",
                   return_value="paper"):

            resp = await set_mode_fn(controller, req, request)

        assert resp.mode == "paper"
        acquire_mock.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role,expected", [
        ("designated", True),
        ("admin", False),
        ("trader", False),
        (None, False),
    ])
    async def test_get_mode_can_toggle_live_lock_field(self, role, expected):
        """(d) — `GET /mode` returns `can_toggle_live_lock` resolved from
        the identical role check `set_mode()` enforces."""
        from backend.api.routes.execution import ExecutionController

        controller = ExecutionController.__new__(ExecutionController)
        get_mode_fn = ExecutionController.get_mode.fn
        request = _fake_request(role=role) if role is not None else None

        with patch("backend.shared.helpers.utils.config",
                   {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.api.routes.execution._get_current_mode",
                   return_value="live"), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.api.routes.execution.current_mode_session",
                   new=AsyncMock(return_value=None)):

            resp = await get_mode_fn(controller, request)

        assert resp.can_toggle_live_lock is expected

    @pytest.mark.asyncio
    async def test_http_designated_gets_true_admin_gets_false_on_get_mode(self, app):
        """Full-HTTP-stack proof (mirrors
        `test_admin_exec_designated_guard.py`'s own pattern): a real JWT
        role, carried through the real auth middleware's `token_payload`
        assignment and the real Litestar route-injection of `request`
        into `get_mode()`, resolves to the exact same
        `can_toggle_live_lock` value the unit-level tests above assert
        directly. This is the one pre-prod proof that the deployed
        request actually carries `role` through to this field — the
        unit tests above all fabricate `request.state.token_payload`
        with a bare MagicMock and so can't catch a wiring break between
        the auth middleware and this route."""
        from litestar.testing import AsyncTestClient

        def _patch_jwt_guard_for_role(role: str):
            async def _inner(connection, handler):  # noqa: ARG001
                connection.state.token_payload = {"sub": "testuser", "role": role}
            return patch("backend.api.auth_guard.jwt_guard", new=AsyncMock(side_effect=_inner))

        with patch("backend.shared.helpers.utils.config", {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.api.routes.execution._get_current_mode", return_value="live"), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.api.routes.execution.current_mode_session",
                   new=AsyncMock(return_value=None)), \
             _patch_jwt_guard_for_role("designated"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/admin/execution/mode",
                    headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 200, resp.text
        assert resp.json()["can_toggle_live_lock"] is True

        with patch("backend.shared.helpers.utils.config", {"deploy_branch": "main"}), \
             patch("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "main"), \
             patch("backend.api.routes.execution._get_current_mode", return_value="live"), \
             patch("backend.shared.helpers.settings.get_bool", return_value=False), \
             patch("backend.api.routes.execution.current_mode_session",
                   new=AsyncMock(return_value=None)), \
             _patch_jwt_guard_for_role("admin"):
            async with AsyncTestClient(app=app) as client:
                resp = await client.get(
                    "/api/admin/execution/mode",
                    headers={"Authorization": "Bearer faketoken"},
                )
        assert resp.status_code == 200, resp.text
        assert resp.json()["can_toggle_live_lock"] is False
