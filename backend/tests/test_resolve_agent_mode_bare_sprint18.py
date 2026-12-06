"""
Sprint 18 (D5) — `agent_engine._resolve_agent_mode_bare()` is the
extracted, halt-freshness-safe ground-truth resolution
`_agent_execution_mode_tag()` used to do inline (Sprint 16). Every test
here proves `_resolve_agent_mode_bare()`'s return value equals the REAL
`actions._resolve_mode()` output for the identical inputs — same
ground-truth discipline `test_rich_alert_mode_tag_resolved.py` already
established for the wrapper, now pinned directly on the extracted
function Sprint 18 needs for `AgentEvent.mode` persistence.

Also proves:
  - `_agent_execution_mode_tag()` is now a byte-identical thin wrapper
    (`_MODE_TAG_FOR.get(await _resolve_agent_mode_bare(...), "")`) —
    the Sprint 16/17 regression suites
    (`test_rich_alert_mode_tag_resolved.py`,
    `test_sprint17_explicit_alert_mode_tag.py`,
    `test_alert_mode_labeling.py`) already re-run unmodified and green
    elsewhere; this file does not duplicate them.
  - The one real wrinkle Sprint 16 already fixed (the fresh prod
    `halt_live_trading` DB read, never a stale/absent `context` value)
    survived the extraction verbatim.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.api.algo.actions import _resolve_mode, BROKER_ACTIONS
from backend.api.algo.agent_engine import (
    _MODE_TAG_FOR,
    _agent_execution_mode_tag,
    _resolve_agent_mode_bare,
)


def _agent(actions=None, trade_mode="paper", id=1, slug="x", name="X", tier="medium"):
    a = SimpleNamespace()
    a.id = id
    a.slug = slug
    a.name = name
    a.tier = tier
    a.actions = actions if actions is not None else [{"type": "place_order", "params": {}}]
    a.trade_mode = trade_mode
    a.events = []
    a.fire_at_time = None
    return a


def _broker_action_type(agent):
    return next(
        (a.get('type') or '' for a in (agent.actions or [])
         if (a.get('type') or '') in BROKER_ACTIONS),
        '',
    )


class TestResolveAgentModeBareMatchesResolveMode:
    """Each test builds the identical (agent, context) pair, calls the
    REAL `_resolve_mode()` directly for ground truth, then calls
    `_resolve_agent_mode_bare()` and asserts an EXACT match — never a
    hand-written parallel expectation."""

    @pytest.mark.asyncio
    async def test_sim_mode_resolves_sim(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        agent = _agent(trade_mode="live")
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent,
            {"sim_mode": True, "replay_mode": False, "halt_live_trading": True},
        )
        assert ground_truth == "sim"
        bare = await _resolve_agent_mode_bare(agent, sim_mode=True)
        assert bare == ground_truth == "sim"

    @pytest.mark.asyncio
    async def test_replay_mode_resolves_replay(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        agent = _agent(trade_mode="live")
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent,
            {"sim_mode": False, "replay_mode": True, "halt_live_trading": True},
        )
        assert ground_truth == "replay"
        bare = await _resolve_agent_mode_bare(agent, replay_mode=True)
        assert bare == ground_truth == "replay"

    @pytest.mark.asyncio
    async def test_dev_shadow_mode_on_resolves_shadow(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool",
            lambda key, default=False: True if key == "execution.shadow_mode" else default,
        )
        agent = _agent()
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent, {"sim_mode": False, "replay_mode": False},
        )
        assert ground_truth == "shadow"
        bare = await _resolve_agent_mode_bare(agent)
        assert bare == ground_truth == "shadow"

    @pytest.mark.asyncio
    async def test_dev_default_resolves_paper(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool", lambda key, default=False: default)
        agent = _agent()
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent, {"sim_mode": False, "replay_mode": False},
        )
        assert ground_truth == "paper"
        bare = await _resolve_agent_mode_bare(agent)
        assert bare == ground_truth == "paper"

    @pytest.mark.asyncio
    async def test_no_broker_action_resolves_noop(self, monkeypatch):
        """An alert-only agent (no broker action at all) resolves to
        'noop' regardless of dev/shadow state — the BARE value stays
        the literal 'noop' here (unlike the persisted AgentEvent.mode
        column, which `events._log_event()` normalizes 'noop' -> 'live'
        at the persistence boundary, never this resolution function)."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool",
            lambda key, default=False: True if key == "execution.shadow_mode" else default,
        )
        agent = _agent(actions=[{"type": "log", "params": {}}])
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent, {"sim_mode": False, "replay_mode": False},
        )
        assert ground_truth == "noop"
        bare = await _resolve_agent_mode_bare(agent)
        assert bare == ground_truth == "noop"

    @pytest.mark.asyncio
    async def test_prod_halt_true_resolves_halt(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _agent(trade_mode="live")
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent,
            {"sim_mode": False, "replay_mode": False, "halt_live_trading": True},
        )
        assert ground_truth == "halt"
        bare = await _resolve_agent_mode_bare(agent)
        assert bare == ground_truth == "halt"
        fresh.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_prod_live_resolves_live(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=False))
        agent = _agent(trade_mode="live")
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent,
            {"sim_mode": False, "replay_mode": False, "halt_live_trading": False},
        )
        assert ground_truth == "live"
        bare = await _resolve_agent_mode_bare(agent)
        assert bare == ground_truth == "live"

    @pytest.mark.asyncio
    async def test_prod_force_paper_resolves_halt(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=False))
        agent = _agent(trade_mode="live")
        ctx = {"sim_mode": False, "replay_mode": False, "halt_live_trading": False, "force_paper": True}
        ground_truth = _resolve_mode(_broker_action_type(agent), agent, ctx)
        assert ground_truth == "halt"
        bare = await _resolve_agent_mode_bare(agent, context={"force_paper": True})
        assert bare == ground_truth == "halt"


class TestHaltFreshnessFixSurvivedExtraction:
    """Sprint 16's one real wrinkle: `_resolve_mode()` reads
    `context['halt_live_trading']`, normally populated LATER in the
    pipeline than this resolution runs — so a prod caller must do its
    OWN fresh `get_bool_fresh()` read, never trust a stale/absent
    `context` value. Proven directly on the extracted function."""

    @pytest.mark.asyncio
    async def test_fresh_read_happens_on_prod_when_sim_and_replay_both_false(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _agent(trade_mode="live")
        # A stale context explicitly claims halt=False — the fresh read
        # must override it, proving this function never trusts context.
        bare = await _resolve_agent_mode_bare(agent, context={"halt_live_trading": False})
        assert bare == "halt"
        fresh.assert_awaited_once_with("execution.halt_live_trading", False)

    @pytest.mark.asyncio
    async def test_fresh_read_is_skipped_when_sim_mode_set(self, monkeypatch):
        """`_resolve_mode()` checks sim_mode/replay_mode BEFORE branch or
        halt, so the fresh DB read is a wasted round-trip when either is
        already set — skipped entirely."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _agent(trade_mode="live")
        bare = await _resolve_agent_mode_bare(agent, sim_mode=True)
        assert bare == "sim"
        fresh.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fresh_read_is_skipped_on_dev(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool", lambda key, default=False: default)
        agent = _agent()
        bare = await _resolve_agent_mode_bare(agent)
        assert bare == "paper"
        fresh.assert_not_awaited()


class TestAgentExecutionModeTagIsAThinWrapper:
    """`_agent_execution_mode_tag()` must now equal
    `_MODE_TAG_FOR.get(await _resolve_agent_mode_bare(...), "")` for
    every mode — the Sprint 18 refactor's own external-behaviour
    regression guard (the Sprint 16/17 suites already pin this
    byte-for-byte; this is an additional, file-local cross-check)."""

    @pytest.mark.asyncio
    async def test_tag_equals_bare_resolution_mapped_through_mode_tag_for(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool",
            lambda key, default=False: True if key == "execution.shadow_mode" else default,
        )
        agent = _agent()
        bare = await _resolve_agent_mode_bare(agent)
        tag = await _agent_execution_mode_tag(agent)
        assert tag == _MODE_TAG_FOR.get(bare, "") == "[SHADOW]"

    def test_mode_tag_for_covers_every_resolve_mode_output(self):
        """`_MODE_TAG_FOR` must have an entry for every value
        `_resolve_mode()` can return, so a bare->bracket lookup never
        silently falls through to the generic default for a real mode."""
        for value in ("sim", "replay", "halt", "shadow", "paper", "live", "noop"):
            assert value in _MODE_TAG_FOR, f"_MODE_TAG_FOR is missing an entry for {value!r}"
