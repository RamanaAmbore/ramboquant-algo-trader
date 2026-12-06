"""
audit-1/F7 — HALT must be resolved exactly ONCE per agent-action
dispatch event, and both consumers who need it (the rich-alert mode
tag, computed BEFORE `execute()` ever runs, and `execute()`'s own
dispatch decision, which decides whether the action really gets
halted or really goes live) must agree on the IDENTICAL value — never
two independent `get_bool_fresh()` reads at two different moments
that could disagree if the flag flips in between.

Confirmed bug (pre-fix): `agent_engine._resolve_agent_mode_bare()` did
its own fresh `get_bool_fresh("execution.halt_live_trading", ...)`
read, completely independent of `actions.execute()`'s own fresh read
— two separate DB round-trips for the SAME fire, racing against a
live operator flipping the kill switch in between.

Fix: `actions.resolve_halt_once()` is the single shared resolver both
`execute()` and `_resolve_agent_mode_bare()` now delegate to.
`agent_engine._ae_dispatch_survivor_entry` installs a fresh, empty
per-ENTRY memo on the shared `context` dict (`actions._HALT_MEMO_KEY`)
for the lifetime of exactly one agent-action fire, and removes it
again in a `finally` once that one entry is fully processed —
including any `execute()` fan-out. `resolve_halt_once()` fills the
memo on whichever of the two consumers runs FIRST for that entry and
lets the other reuse it, lazily (never an eager pre-resolution, so the
pre-existing "no wasted DB read when _v2_send_rich_alert reports
RICH_ALERT_NOTHING_TO_REPORT" optimisation — covered by the pre-
existing `test_mode_tag_not_computed_on_rich_alert_nothing_to_report_
path` in test_sprint17_explicit_alert_mode_tag.py, confirmed still
green after this fix with NO modification needed — is preserved
exactly).

Scoping the memo to ONE ENTRY, not the whole `run_cycle()` tick
(`context` is the SAME dict object shared across every agent
evaluated in one tick — `_cycle_dispatch_survivors` passes the
identical `context` to every entry in `pending_dispatches`), is the
critical correctness property this file pins most carefully: a tick-
wide cache would let a LATER agent's dispatch silently reuse an
EARLIER agent's halt read, reopening the exact same class of bug this
fix exists to close, just moved from "alert vs. dispatch of the SAME
agent" to "agent A vs. agent B" in the same tick.

Regression coverage for "HALT on -> both agree HALT" / "HALT off ->
both agree LIVE" / every other mode ([SIM]/[REPLAY]/[SHADOW]/[PAPER]/
blank) already lives in test_sprint17_explicit_alert_mode_tag.py's
`TestSurvivorSiteModeTagWiring` (re-run, confirmed still green,
unmodified) — not duplicated here.

audit-2/G4 amendment — "exactly ONE per agent-action dispatch event"
above holds for the single-execution path and for row 0 of a Sprint 16
`$row` fan-out, but NOT for row 1+ of a MULTI-row fan-out:
`agent_engine._ae_dispatch_actions` deliberately gives each row AFTER
the first its own fresh, independent memo, so a flag flip mid-fan-out
(while an earlier row's `execute()` call is still mid-broker-round-
trip) is correctly re-checked rather than reused stale. This is a
narrower, deliberate exception — not a regression of this file's own
fix — closed separately in `test_audit2_g4_halt_fanout_staleness.py`.
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import agent_engine
from backend.api.algo import actions as actions_mod
from backend.api.algo.agent_engine import (
    _cycle_maybe_buffer_fire,
    _cycle_dispatch_survivors,
    _cycle_dispatch_preamble_entry,
)

# Reuse the exact same minimal Agent/match fixtures
# test_sprint17_explicit_alert_mode_tag.py already established for the
# survivor-site dispatch pipeline, so this file drives the identical
# real code path (_cycle_maybe_buffer_fire -> _cycle_dispatch_survivors
# -> _ae_dispatch_survivor_entry) rather than inventing a parallel one.
from backend.tests.test_sprint17_explicit_alert_mode_tag import _Agent, _match


def _now():
    return datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc)


# ═══════════════════════════════════════════════════════════════════════════
#  1. Unit coverage — `actions.resolve_halt_once()` itself.
# ═══════════════════════════════════════════════════════════════════════════

class TestResolveHaltOnceUnit:
    @pytest.mark.asyncio
    async def test_no_memo_present_always_fresh_reads_every_call(self, monkeypatch):
        """A context with no `_HALT_MEMO_KEY` installed (the pre-fix
        shape, and the shape every caller outside the new survivor-
        entry wiring still uses) must get a genuinely independent
        fresh read on EVERY call — never silently cached."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[True, False, True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        ctx: dict = {}
        assert await actions_mod.resolve_halt_once(ctx) is True
        assert await actions_mod.resolve_halt_once(ctx) is False
        assert await actions_mod.resolve_halt_once(ctx) is True
        assert fresh.await_count == 3

    @pytest.mark.asyncio
    async def test_empty_memo_present_first_call_resolves_and_caches(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        ctx = {actions_mod._HALT_MEMO_KEY: {}}
        value = await actions_mod.resolve_halt_once(ctx)
        assert value is True
        fresh.assert_awaited_once()
        assert ctx[actions_mod._HALT_MEMO_KEY]["value"] is True

    @pytest.mark.asyncio
    async def test_populated_memo_second_call_reuses_never_reads_again(self, monkeypatch):
        """Core mechanism proof: once a memo already carries a
        resolved value, a SECOND call against the SAME context must
        NOT pay for a second DB round-trip, and must return the exact
        cached value even if `get_bool_fresh` would now answer
        differently (simulating the flag flipping mid-dispatch)."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[True, False])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        ctx = {actions_mod._HALT_MEMO_KEY: {}}
        first = await actions_mod.resolve_halt_once(ctx)
        second = await actions_mod.resolve_halt_once(ctx)
        assert first == second == True
        fresh.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_sim_mode_skips_entirely_no_memo_write(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        ctx = {actions_mod._HALT_MEMO_KEY: {}}
        value = await actions_mod.resolve_halt_once(ctx, sim_mode=True)
        assert value is False
        fresh.assert_not_awaited()
        assert "value" not in ctx[actions_mod._HALT_MEMO_KEY]

    @pytest.mark.asyncio
    async def test_replay_mode_skips_entirely_no_memo_write(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        ctx = {actions_mod._HALT_MEMO_KEY: {}}
        value = await actions_mod.resolve_halt_once(ctx, replay_mode=True)
        assert value is False
        fresh.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_dev_branch_skips_entirely_no_memo_write(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        ctx = {actions_mod._HALT_MEMO_KEY: {}}
        value = await actions_mod.resolve_halt_once(ctx)
        assert value is False
        fresh.assert_not_awaited()
        assert "value" not in ctx[actions_mod._HALT_MEMO_KEY]


# ═══════════════════════════════════════════════════════════════════════════
#  2. Integration — the real race this finding describes, closed.
# ═══════════════════════════════════════════════════════════════════════════

class TestSurvivorEntryHaltRaceClosed:
    @pytest.mark.asyncio
    async def test_flag_flip_between_what_would_be_two_independent_reads_no_longer_disagrees(
        self, monkeypatch,
    ):
        """The core correctness proof. `get_bool_fresh` is primed to
        answer DIFFERENTLY across successive calls (simulating an
        operator flipping the kill switch mid-dispatch) — if the old,
        buggy double-read behaviour were still present, the alert's
        resolved mode and the real dispatch outcome `execute()` acts
        on would disagree. With the fix, both consumers share the
        SAME single resolved value: `get_bool_fresh` is awaited
        exactly once for this one agent-action fire, and the alert's
        resolved mode and the value `execute()` observed are
        identical."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[True, False, False])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(trade_mode="live")

        observed: dict = {}

        async def _fake_resolve_agent_mode_bare(agent, *, sim_mode=False,
                                                  replay_mode=False, context=None):
            value = await actions_mod.resolve_halt_once(
                context, sim_mode=sim_mode, replay_mode=replay_mode,
            )
            observed["alert_tag_halt_value"] = value
            return "halt" if value else "live"

        async def _fake_execute(agent, actions, context):
            value = await actions_mod.resolve_halt_once(context)
            observed["dispatch_halt_value"] = value

        pending: list = []
        fired = _cycle_maybe_buffer_fire(
            agent, [_match()], now=_now(),
            bypass_suppression=True, bypass_schedule=True,
            sim_mode=False, alert_state={}, cfg={'cooldown_min': 30},
            broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
        )
        assert fired

        with (
            patch.object(agent_engine, "_v2_send_rich_alert", new=AsyncMock(return_value=False)),
            patch.object(agent_engine, "_resolve_agent_mode_bare",
                         new=AsyncMock(side_effect=_fake_resolve_agent_mode_bare)),
            patch.object(agent_engine, "dispatch", new=AsyncMock()),
            patch.object(agent_engine, "execute", new=AsyncMock(side_effect=_fake_execute)),
        ):
            await _cycle_dispatch_survivors(pending, _now(), {}, None)

        # Exactly ONE fresh read for this one agent-action fire — not two.
        fresh.assert_awaited_once()
        # Both consumers observed the IDENTICAL value — the alert tag and
        # the real dispatch outcome can never disagree.
        assert observed["alert_tag_halt_value"] == observed["dispatch_halt_value"] == True

    @pytest.mark.asyncio
    async def test_memo_scoped_to_one_entry_not_shared_across_agents_in_same_tick(
        self, monkeypatch,
    ):
        """Two DIFFERENT agents firing in the SAME `run_cycle()` tick
        (sharing the identical `context` dict) must each get their OWN
        independent fresh halt read — agent B must never silently
        reuse agent A's earlier-cached value from the same tick. This
        is the critical scoping property: a tick-wide cache would
        reopen the identical class of bug this fix closes, just moved
        from 'alert vs. dispatch of the SAME agent' to 'agent A vs.
        agent B'."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[False, True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)

        agent_a = _Agent(id=1, slug="agent-a", trade_mode="live")
        agent_b = _Agent(id=2, slug="agent-b", trade_mode="live")

        observed: dict = {}

        async def _fake_resolve_agent_mode_bare(agent, *, sim_mode=False,
                                                  replay_mode=False, context=None):
            value = await actions_mod.resolve_halt_once(
                context, sim_mode=sim_mode, replay_mode=replay_mode,
            )
            observed[agent.slug] = value
            return "halt" if value else "live"

        pending: list = []
        for ag in (agent_a, agent_b):
            fired = _cycle_maybe_buffer_fire(
                ag, [_match()], now=_now(),
                bypass_suppression=True, bypass_schedule=True,
                sim_mode=False, alert_state={}, cfg={'cooldown_min': 30},
                broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
            )
            assert fired

        shared_context: dict = {}
        with (
            patch.object(agent_engine, "_v2_send_rich_alert", new=AsyncMock(return_value=False)),
            patch.object(agent_engine, "_resolve_agent_mode_bare",
                         new=AsyncMock(side_effect=_fake_resolve_agent_mode_bare)),
            patch.object(agent_engine, "dispatch", new=AsyncMock()),
            patch.object(agent_engine, "execute", new=AsyncMock()),
        ):
            await _cycle_dispatch_survivors(pending, _now(), shared_context, None)

        # Each agent's OWN fresh read — never shared across entries.
        assert fresh.await_count == 2
        assert observed["agent-a"] is False
        assert observed["agent-b"] is True
        # No leftover memo key on the shared context once both entries
        # have finished processing — the per-entry `finally` must clean
        # up after itself every time, not just on the last entry.
        assert actions_mod._HALT_MEMO_KEY not in shared_context

    @pytest.mark.asyncio
    async def test_no_leftover_memo_key_after_single_entry_processing(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=False),
        )
        agent = _Agent(trade_mode="live")
        pending: list = []
        fired = _cycle_maybe_buffer_fire(
            agent, [_match()], now=_now(),
            bypass_suppression=True, bypass_schedule=True,
            sim_mode=False, alert_state={}, cfg={'cooldown_min': 30},
            broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
        )
        assert fired
        ctx: dict = {}
        with (
            patch.object(agent_engine, "_v2_send_rich_alert", new=AsyncMock(return_value=False)),
            patch.object(agent_engine, "dispatch", new=AsyncMock()),
            patch.object(agent_engine, "execute", new=AsyncMock()),
        ):
            await _cycle_dispatch_survivors(pending, _now(), ctx, None)
        assert actions_mod._HALT_MEMO_KEY not in ctx

    @pytest.mark.asyncio
    async def test_memo_cleared_even_when_entry_processing_raises(self, monkeypatch):
        """The `finally` must remove the memo even on a raised
        exception, so a broken entry can never leak its memo into the
        next entry's turn in the same tick."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=False),
        )
        agent = _Agent(trade_mode="live")
        pending: list = []
        fired = _cycle_maybe_buffer_fire(
            agent, [_match()], now=_now(),
            bypass_suppression=True, bypass_schedule=True,
            sim_mode=False, alert_state={}, cfg={'cooldown_min': 30},
            broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
        )
        assert fired
        ctx: dict = {}
        with (
            patch.object(agent_engine, "_v2_send_rich_alert",
                         new=AsyncMock(side_effect=RuntimeError("boom"))),
        ):
            with pytest.raises(RuntimeError):
                await agent_engine._ae_dispatch_survivor_entry(pending[0], _now(), ctx, None)
        assert actions_mod._HALT_MEMO_KEY not in ctx


# ═══════════════════════════════════════════════════════════════════════════
#  3. Preamble side-effecting path is genuinely out of this fix's scope
#     — no sibling alert-tag call for the SAME fire exists there, so
#     it correctly has no memo installed and is left untouched.
# ═══════════════════════════════════════════════════════════════════════════

class TestPreambleSideEffectingPathUnaffected:
    @pytest.mark.asyncio
    async def test_preamble_order_dispatch_has_no_memo_installed(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=True),
        )
        agent = _Agent(trade_mode="live")
        context: dict = {}
        execute_mock = AsyncMock()
        with patch.object(agent_engine, "execute", new=execute_mock):
            await _cycle_dispatch_preamble_entry(
                agent, {"type": "close_position", "params": {}}, "close_position",
                action_ctx=dict(context), sim_mode=False, context=context,
                broadcast_fn=None, can_fire_once=True, alert_log_ready=False,
            )
        execute_mock.assert_awaited_once()
        assert actions_mod._HALT_MEMO_KEY not in context
