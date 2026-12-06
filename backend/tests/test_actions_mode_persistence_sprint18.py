"""
Sprint 18 (D5) — `actions.py`'s already-resolved `mode` local (computed
once per action inside `execute()`'s own loop, right alongside `tag`)
must reach the persisted `AgentEvent.mode` column for every one of
`execute()`'s four logging call sites: `_log_action_success`,
`_al_action_failed_audit`, `_al_log_action_skipped` (both its
$row/$given and exchange-gate call sites), and `_al_dispatch_halt_action`.

Each test drives the REAL `execute()` -> real logging helper -> real
`log_event()` -> real `_log_event()` -> `agent_event_queue.enqueue()`
chain, faking only the DB boundary (`agent_event_queue.enqueue`) and
whatever broker-adjacent call would otherwise fire
(`_al_dispatch_by_mode`/`_exchange_gate_passes`/`_resolve_mode`) — same
discipline `test_sprint17_explicit_alert_mode_tag.py`'s audit-trail
section already uses for the sibling `write_audit_event()` proof.
"""
from __future__ import annotations

import contextlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo.actions import execute


def _agent(slug="test-agent", id=1, trade_mode="live"):
    agent = MagicMock()
    agent.slug = slug
    agent.id = id
    agent.kind = "cycle"
    # `_al_dispatch_halt_action`'s detail dict includes the agent's own
    # `trade_mode`, JSON-serialized by `_log_event()` -- a bare
    # MagicMock() auto-vivifies a non-serializable child Mock for any
    # unset attribute, so this must be a real string.
    agent.trade_mode = trade_mode
    return agent


async def _run_execute_capture_enqueue(agent, actions, context=None, **extra_patches) -> list[dict]:
    """Runs the real execute() with only the DB boundary faked, and
    returns every captured `agent_event_queue.enqueue()` call's kwargs,
    in call order.

    `extra_patches` maps a `target` dotted path to either a dict of
    `patch(...)` kwargs (e.g. `{"return_value": "paper"}`) or a bare
    replacement object (e.g. an `AsyncMock(...)` instance) — both forms
    are used by the call sites below, mirroring `unittest.mock.patch`'s
    own `new=`/kwarg split.
    """
    context = dict(context or {})
    captured: list[dict] = []

    async def _capture_enqueue(**kwargs):
        captured.append(kwargs)

    with contextlib.ExitStack() as stack:
        stack.enter_context(patch(
            "backend.api.algo.events.agent_event_queue.enqueue",
            new=AsyncMock(side_effect=_capture_enqueue),
        ))
        stack.enter_context(patch("backend.shared.helpers.utils.is_prod_branch", return_value=False))
        for target, value in extra_patches.items():
            if isinstance(value, dict):
                stack.enter_context(patch(target, **value))
            else:
                stack.enter_context(patch(target, new=value))
        await execute(agent, actions, context)
    return captured


class TestLogActionSuccessPersistsMode:
    @pytest.mark.asyncio
    async def test_paper_action_persists_mode_paper(self):
        agent = _agent()
        actions = [{"type": "place_order", "params": {"symbol": "NIFTY25JULFUT"}}]
        captured = await _run_execute_capture_enqueue(
            agent, actions,
            **{
                "backend.api.algo.actions._resolve_mode": {"return_value": "paper"},
                "backend.api.algo.actions._exchange_gate_passes": {"return_value": (True, "")},
                "backend.api.algo.actions._al_dispatch_by_mode": AsyncMock(return_value=True),
            },
        )
        assert len(captured) == 1
        assert captured[0]["event_type"] == "action_success"
        assert captured[0]["mode"] == "paper"

    @pytest.mark.asyncio
    async def test_noop_action_persists_mode_live_not_literal_noop(self):
        """A non-broker action (e.g. `log`) resolves bare 'noop' via the
        real `_resolve_mode()` (never mocked here) — `_log_event()`'s own
        normalization must still turn that into 'live' at persistence
        time, exactly like the dispatch()-path alert-only-agent case."""
        agent = _agent()
        actions = [{"type": "log", "params": {"message": "hi"}}]
        captured = await _run_execute_capture_enqueue(
            agent, actions,
            **{
                "backend.api.algo.actions._dispatch_noop_action": AsyncMock(return_value=True),
            },
        )
        assert len(captured) == 1
        assert captured[0]["event_type"] == "action_success"
        assert captured[0]["mode"] == "live"


class TestActionFailedAuditPersistsMode:
    @pytest.mark.asyncio
    async def test_failed_shadow_action_persists_mode_shadow(self):
        agent = _agent()
        actions = [{"type": "place_order", "params": {"symbol": "NIFTY25JULFUT"}}]
        boom = RuntimeError("broker error")
        captured = await _run_execute_capture_enqueue(
            agent, actions,
            **{
                "backend.api.algo.actions._resolve_mode": {"return_value": "shadow"},
                "backend.api.algo.actions._exchange_gate_passes": {"return_value": (True, "")},
                "backend.api.algo.actions._al_dispatch_by_mode": AsyncMock(side_effect=boom),
            },
        )
        assert len(captured) == 1
        assert captured[0]["event_type"] == "action_failed"
        assert captured[0]["mode"] == "shadow"


class TestLogActionSkippedPersistsMode:
    @pytest.mark.asyncio
    async def test_exchange_closed_skip_persists_resolved_mode(self):
        agent = _agent()
        actions = [{"type": "place_order", "params": {"symbol": "NIFTY25JULFUT"}}]
        captured = await _run_execute_capture_enqueue(
            agent, actions,
            **{
                "backend.api.algo.actions._resolve_mode": {"return_value": "live"},
                "backend.api.algo.actions._exchange_gate_passes": {"return_value": (False, "market closed")},
            },
        )
        assert len(captured) == 1
        assert captured[0]["event_type"] == "action_skipped"
        assert captured[0]["mode"] == "live"

    @pytest.mark.asyncio
    async def test_row_ref_resolution_failure_skip_persists_resolved_mode(self):
        agent = _agent()
        actions = [{"type": "place_order", "params": {"symbol": {"$row": "symbol"}}}]
        captured = await _run_execute_capture_enqueue(
            agent, actions,
            **{
                "backend.api.algo.actions._resolve_mode": {"return_value": "paper"},
            },
        )
        assert len(captured) == 1
        assert captured[0]["event_type"] == "action_skipped"
        assert captured[0]["mode"] == "paper"


class TestDispatchHaltActionPersistsMode:
    @pytest.mark.asyncio
    async def test_halted_action_persists_mode_halt_literally(self):
        """`_al_dispatch_halt_action` is reached ONLY when `_resolve_mode()`
        already returned 'halt' — it passes the literal string, never a
        re-derivation, and this is the ONE case where persisting the raw
        value matters most for operator safety-visibility."""
        agent = _agent()
        actions = [{"type": "place_order", "params": {"symbol": "NIFTY25JULFUT"}}]
        captured = await _run_execute_capture_enqueue(
            agent, actions,
            **{
                "backend.api.algo.actions._resolve_mode": {"return_value": "halt"},
                "backend.api.algo.actions._exchange_gate_passes": {"return_value": (True, "")},
            },
        )
        assert len(captured) == 1
        assert captured[0]["event_type"] == "action_halted"
        assert captured[0]["mode"] == "halt"
