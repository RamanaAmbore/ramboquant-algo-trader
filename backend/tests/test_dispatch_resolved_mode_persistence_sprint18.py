"""
Sprint 18 (D5) — `events.dispatch()`'s new `resolved_mode` parameter
must reach the persisted `AgentEvent.mode` column, via a REAL
`_log_event()` call (never mocked out) — only the DB boundary
(`agent_event_queue.enqueue()`) is faked, so this proves the full
normalization chain (`dispatch()` -> `_log_event()` ->
`agent_event_queue.enqueue(mode=...)`), not just that a parameter was
passed through unexamined.

`agent.events = []` keeps every per-channel branch a no-op (no
telegram/email/ntfy/log/websocket/inapp dispatch to mock out), isolating
this test to dispatch()'s own final persistence call.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo.events import EvalResult, dispatch


def _agent(id=1, slug="x", name="X"):
    return SimpleNamespace(id=id, slug=slug, name=name, events=[])


def _eval_result():
    return EvalResult(triggered=True, condition_text="pnl <= -50000", detail={"pnl": -60000})


async def _run_dispatch_capture_enqueue(agent, **dispatch_kwargs) -> dict:
    """Runs the REAL dispatch() -> _log_event() -> enqueue() chain,
    faking only the DB boundary, and returns the captured enqueue kwargs."""
    with patch("backend.api.algo.events.agent_event_queue") as mock_queue:
        mock_queue.enqueue = AsyncMock()
        await dispatch(agent, _eval_result(), **dispatch_kwargs)
        mock_queue.enqueue.assert_called_once()
        return dict(mock_queue.enqueue.call_args.kwargs)


class TestResolvedModeReachesPersistedAgentEventMode:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("resolved_mode", ["paper", "shadow", "halt", "sim", "replay", "live"])
    async def test_every_real_mode_persists_verbatim(self, resolved_mode):
        agent = _agent()
        kwargs = await _run_dispatch_capture_enqueue(agent, resolved_mode=resolved_mode)
        assert kwargs["mode"] == resolved_mode, (
            f"resolved_mode={resolved_mode!r} must persist verbatim into "
            f"AgentEvent.mode, got {kwargs['mode']!r}"
        )

    @pytest.mark.asyncio
    async def test_noop_resolved_mode_persists_as_live(self):
        """An alert-only agent's rich-path sibling would resolve 'noop'
        -- never persisted literally, see events._log_event()'s own
        normalization and AgentEvent.mode's column comment."""
        agent = _agent()
        kwargs = await _run_dispatch_capture_enqueue(agent, resolved_mode="noop")
        assert kwargs["mode"] == "live"

    @pytest.mark.asyncio
    async def test_no_resolved_mode_falls_back_to_sim_mode_flag(self):
        """Pre-Sprint-18 callers of dispatch() never pass resolved_mode
        at all (default None) -- _log_event()'s own sim_mode/replay_mode
        fallback must still apply, so a sim-fired alert's AgentEvent row
        is never silently un-tagged."""
        agent = _agent()
        kwargs = await _run_dispatch_capture_enqueue(agent, sim_mode=True)
        assert kwargs["mode"] == "sim"
        assert kwargs["sim_mode"] is True

    @pytest.mark.asyncio
    async def test_no_resolved_mode_falls_back_to_replay_mode_flag(self):
        """The exact D5 bug this sprint closes: a replay-fired dispatch()
        call with no resolved_mode must still persist mode='replay', not
        silently read as live."""
        agent = _agent()
        kwargs = await _run_dispatch_capture_enqueue(agent, replay_mode=True)
        assert kwargs["mode"] == "replay"
        assert kwargs["sim_mode"] is False

    @pytest.mark.asyncio
    async def test_no_resolved_mode_and_no_sim_or_replay_persists_none(self):
        """Genuinely unknown (every flag absent) -- NULL, never a guess."""
        agent = _agent()
        kwargs = await _run_dispatch_capture_enqueue(agent)
        assert kwargs["mode"] is None

    @pytest.mark.asyncio
    async def test_explicit_resolved_mode_wins_over_sim_mode_flag(self):
        """A caller that resolved a real mode (e.g. 'paper') AND also
        passed sim_mode=False must never have the bare flag override
        the already-resolved value -- resolved_mode is authoritative
        whenever present."""
        agent = _agent()
        kwargs = await _run_dispatch_capture_enqueue(
            agent, resolved_mode="paper", sim_mode=False, replay_mode=False,
        )
        assert kwargs["mode"] == "paper"
