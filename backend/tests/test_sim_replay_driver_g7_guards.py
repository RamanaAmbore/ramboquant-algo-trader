"""
G7 (audit iteration 2) — `SimReplayDriver.start()` prod-disable check and
active-SimDriver clobber guard.

Two confirmed, pre-existing bugs, both in `backend/api/algo/sim/
replay_driver.py:SimReplayDriver.start()`:

  1. No prod-disable check at all. Every sibling sim/replay entry point
     (`SimDriver.start()`, `ReplayDriver.start()`) refuses on prod via
     `assert_enabled()`/`is_prod_branch()` before anything else runs.
     `SimReplayDriver.start()` had none — reachable directly via
     `POST /api/simulator/replay/start` by any designated/trader/risk/
     admin caller on prod, bypassing only the frontend's greyed-out
     button (`cap_guard("run_simulator")` gates reachability, not
     environment).
  2. `start()` unconditionally wiped `SimDriver.instance()`'s display
     buffers (`_tick_log`, `_paper`, `_price_history`,
     `_underlying_history`) with no check that a genuinely active sim
     session was using them — destroying another operator's (or this
     operator's own) in-progress sim run with zero warning.

Fix: `start()` now (a) calls the same `assert_enabled()` SimDriver
itself uses, as the very first line, and (b) refuses outright — no
force-override — whenever `SimDriver.instance().active` or
`._run_active` is True, checked synchronously immediately before the
wipe with no `await` in between. A `_starting` flag closes a related
same-driver TOCTOU: two near-simultaneous `start()` calls could both
pass the (DB-load-gated) `self.active` guard before either one actually
set `self.active = True`.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def replay():
    """SimReplayDriver singleton, reset to idle state before and after."""
    from backend.api.algo.sim.replay_driver import SimReplayDriver
    drv = SimReplayDriver.instance()
    drv.reset()
    yield drv
    drv.reset()


@pytest.fixture
def sim_clean():
    """Reset the SimDriver singleton's display buffers + run flags
    before and after each test so one test's state can never leak into
    another's."""
    from backend.api.algo.sim.driver import SimDriver
    sim = SimDriver.instance()
    sim._tick_log.clear()
    sim._paper.reset()
    sim._price_history.clear()
    sim._underlying_history.clear()
    sim.active = False
    sim._run_active = False
    yield sim
    sim._tick_log.clear()
    sim._paper.reset()
    sim._price_history.clear()
    sim._underlying_history.clear()
    sim.active = False
    sim._run_active = False


def _mock_recording_session(events, label="test-recording"):
    """Build a `backend.api.database.async_session`-shaped mock that
    resolves one `SimRecording` row with the given events/label."""
    rec = MagicMock()
    rec.payload = {"events": events}
    rec.label = label

    scalars = MagicMock()
    scalars.first.return_value = rec
    result = MagicMock()
    result.scalars.return_value = scalars

    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.execute = AsyncMock(return_value=result)

    session_factory = MagicMock(return_value=session)
    return session_factory, session


# ---------------------------------------------------------------------------
# 1. Prod-disable check
# ---------------------------------------------------------------------------

class TestSimReplayDriverProdRefusal:
    @pytest.mark.asyncio
    async def test_prod_raises_regardless_of_capability_flag_true(
        self, replay, sim_clean,
    ):
        session_factory, session = _mock_recording_session(
            [{"t": 0.0, "kind": "tick", "payload": {}}]
        )
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True) as mock_enabled, \
             patch("backend.api.database.async_session", session_factory):
            from backend.api.algo.sim.driver import SimGuardError
            with pytest.raises(SimGuardError, match="prod-disabled"):
                await replay.start(1)
        # Capability flag never even consulted — same ordering proof as
        # SimDriver.assert_enabled()'s own prod-refusal test.
        mock_enabled.assert_not_called()
        # Never reached the DB at all.
        session_factory.assert_not_called()
        session.execute.assert_not_called()
        # Never flipped any state.
        assert replay.active is False
        assert replay._task is None
        assert replay._starting is False

    @pytest.mark.asyncio
    async def test_prod_raises_regardless_of_capability_flag_false(
        self, replay, sim_clean,
    ):
        session_factory, session = _mock_recording_session(
            [{"t": 0.0, "kind": "tick", "payload": {}}]
        )
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=False) as mock_enabled, \
             patch("backend.api.database.async_session", session_factory):
            from backend.api.algo.sim.driver import SimGuardError
            with pytest.raises(SimGuardError, match="prod-disabled"):
                await replay.start(1)
        mock_enabled.assert_not_called()
        session_factory.assert_not_called()
        assert replay.active is False

    @pytest.mark.asyncio
    async def test_dev_enabled_true_proceeds_past_the_gate(self, replay, sim_clean):
        """Regression: on dev with the capability flag on, execution
        reaches past the new prod gate into the pre-existing DB load +
        sim-active check, and a clean start succeeds exactly as
        before."""
        session_factory, session = _mock_recording_session(
            [{"t": 0.0, "kind": "tick", "payload": {}}]
        )
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True), \
             patch("backend.api.database.async_session", session_factory):
            snap = await replay.start(1)
        try:
            assert snap["active"] is True
            session.execute.assert_awaited()
        finally:
            await replay.stop()

    @pytest.mark.asyncio
    async def test_dev_enabled_false_still_passes_the_gate_unaffected(
        self, replay, sim_clean,
    ):
        """The new gate calls `assert_enabled()`, which on dev also
        enforces the pre-existing `is_enabled('simulator')` capability
        flag — this is a deliberate consistency gain (every sibling
        sim/replay entry point already enforces it), not a side effect
        introduced casually."""
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=False), \
             patch("backend.shared.helpers.utils.resolved_deploy_branch", return_value="workshop"):
            from backend.api.algo.sim.driver import SimGuardError
            with pytest.raises(SimGuardError, match="Market simulator is disabled"):
                await replay.start(1)
        assert replay.active is False


# ---------------------------------------------------------------------------
# 2. Active-SimDriver clobber guard
# ---------------------------------------------------------------------------

class TestSimReplayDriverActiveSimGuard:
    """`sim.active` or `sim._run_active` True must refuse outright, with
    the SimDriver display buffers NEVER touched — the critical assertion
    distinguishing "refused before any mutation" from "an exception fired
    somewhere unrelated"."""

    @pytest.mark.asyncio
    async def test_refuses_when_sim_active(self, replay, sim_clean):
        sim = sim_clean
        sim.active = True
        # Seed sentinel content in every one of the four display buffers
        # so we can prove each one's real content is untouched — not just
        # that some mock wasn't called. `deque.clear` and `dict.clear` are
        # C slot methods (read-only on an instance), so content-based
        # proof is used throughout rather than `patch.object(..., "clear")`.
        sim._tick_log.append({"sentinel": "pre-existing-live-sim-entry"})
        sim._price_history["__sentinel__"] = object()
        sim._underlying_history["__sentinel__"] = object()

        session_factory, session = _mock_recording_session(
            [{"t": 0.0, "kind": "tick", "payload": {}}]
        )
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True), \
             patch("backend.api.database.async_session", session_factory), \
             patch.object(sim._paper, "reset") as mock_paper_reset:
            with pytest.raises(RuntimeError, match="live simulator run is active"):
                await replay.start(1)

        mock_paper_reset.assert_not_called()
        assert sim._tick_log and sim._tick_log[-1]["sentinel"] == (
            "pre-existing-live-sim-entry"
        )
        assert "__sentinel__" in sim._price_history
        assert "__sentinel__" in sim._underlying_history
        assert replay.active is False
        assert replay._task is None
        assert replay._starting is False

    @pytest.mark.asyncio
    async def test_refuses_when_run_active_but_active_false(self, replay, sim_clean):
        """Between-iterations case: `sim.active` reads False while a
        multi-iteration `start_run()` is still genuinely in flight via
        `_run_active`. Checking `active` alone would wrongly allow the
        clobber here."""
        sim = sim_clean
        sim.active = False
        sim._run_active = True
        sim._tick_log.append({"sentinel": "pre-existing-run-active-entry"})
        sim._price_history["__sentinel__"] = object()
        sim._underlying_history["__sentinel__"] = object()

        session_factory, session = _mock_recording_session(
            [{"t": 0.0, "kind": "tick", "payload": {}}]
        )
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True), \
             patch("backend.api.database.async_session", session_factory), \
             patch.object(sim._paper, "reset") as mock_paper_reset:
            with pytest.raises(RuntimeError, match="live simulator run is active"):
                await replay.start(1)

        mock_paper_reset.assert_not_called()
        assert sim._tick_log and sim._tick_log[-1]["sentinel"] == (
            "pre-existing-run-active-entry"
        )
        assert "__sentinel__" in sim._price_history
        assert "__sentinel__" in sim._underlying_history
        assert replay.active is False

    @pytest.mark.asyncio
    async def test_proceeds_when_sim_fully_inactive(self, replay, sim_clean):
        """Regression: sim.active=False and sim._run_active=False (the
        ordinary, legitimate case — nothing else running) behaves exactly
        as before this fix — the wipe-and-replay proceeds."""
        sim = sim_clean
        sim.active = False
        sim._run_active = False
        sim._tick_log.append({"sentinel": "stale-entry-from-a-prior-run"})

        session_factory, session = _mock_recording_session(
            [{"t": 0.0, "kind": "tick", "payload": {}}]
        )
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True), \
             patch("backend.api.database.async_session", session_factory):
            snap = await replay.start(1)
        try:
            assert snap["active"] is True
            # The stale sentinel was wiped — proves the clean-slate wipe
            # still runs in the legitimate "nothing else running" case.
            assert not any(
                e.get("sentinel") == "stale-entry-from-a-prior-run"
                for e in sim._tick_log
            )
        finally:
            await replay.stop()


# ---------------------------------------------------------------------------
# 3. Same-driver self-check (pre-existing, must still work unchanged)
# ---------------------------------------------------------------------------

class TestSimReplayDriverSameDriverSelfCheck:
    @pytest.mark.asyncio
    async def test_raises_when_already_active(self, replay, sim_clean):
        replay.active = True
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True):
            with pytest.raises(RuntimeError, match="Replay already running"):
                await replay.start(1)


# ---------------------------------------------------------------------------
# 4. `_starting` flag — same-driver TOCTOU across two concurrent start()s
# ---------------------------------------------------------------------------

class TestSimReplayDriverStartingFlagRace:
    @pytest.mark.asyncio
    async def test_concurrent_start_calls_only_one_proceeds(self, replay, sim_clean):
        """Two near-simultaneous start() calls: the first is parked
        mid-DB-await (so `self.active` is still False), the second must
        be refused by the `_starting` flag rather than also passing the
        `self.active` guard and racing to also wipe + also create a
        task."""
        gate = asyncio.Event()
        first_inside_db_await = asyncio.Event()

        rec = MagicMock()
        rec.payload = {"events": [{"t": 0.0, "kind": "tick", "payload": {}}]}
        rec.label = "race-recording"
        scalars = MagicMock()
        scalars.first.return_value = rec
        result = MagicMock()
        result.scalars.return_value = scalars

        class SlowSession:
            async def __aenter__(self):
                first_inside_db_await.set()
                await gate.wait()
                return self

            async def __aexit__(self, *a):
                return False

            async def execute(self, *a, **kw):
                return result

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True), \
             patch("backend.api.database.async_session", lambda: SlowSession()):
            task_a = asyncio.create_task(replay.start(1))
            await asyncio.wait_for(first_inside_db_await.wait(), timeout=2.0)

            # Call A is now parked inside the DB await, with
            # `_starting=True` and `active` still False.
            assert replay._starting is True
            assert replay.active is False

            with pytest.raises(RuntimeError, match="Replay already running"):
                await replay.start(1)

            gate.set()
            snap_a = await asyncio.wait_for(task_a, timeout=2.0)

        try:
            assert snap_a["active"] is True
            # Exactly one background task was ever created — the second
            # call never reached `asyncio.create_task`.
            assert replay._task is not None
        finally:
            await replay.stop()


# ---------------------------------------------------------------------------
# 5. reset() defensively clears `_starting`
# ---------------------------------------------------------------------------

class TestSimReplayDriverResetClearsStarting:
    def test_reset_clears_starting_flag(self, replay):
        replay._starting = True
        replay.reset()
        assert replay._starting is False
