"""
audit-2/P1-2 — a single DO chain with TWO OR MORE broker-hitting
actions shared ONE halt read across the WHOLE chain. `actions.execute()`
resolved `execution.halt_live_trading` exactly ONCE, before its
`for action in actions` loop, and every action in that chain dispatched
against that one cached value — even though an earlier action (e.g.
`close_position`, whose own live dispatch can run a real, slow
`chase_order()` cancel-and-replace loop) can take real wall-clock
seconds-to-minutes, during which an operator can flip the kill switch.

Confirmed failure mode: HALT is off when `execute()` begins and reads
it once. A "roll" agent's `DO close_position(...); place_order(...)`
chain dispatches action 1 (`close_position`) live; it runs its own
slow chase loop. The operator flips HALT on while that chase is still
in flight. Action 2 (`place_order`) in the SAME chain still dispatches
LIVE, using the stale pre-flip read from before action 1 even started
— the same staleness gap audit-2/G4 closed ACROSS fan-out rows,
reopened here WITHIN one row's own chain.

Fix (`actions.execute()`, per advisor review — see that function's own
comment for the full rationale): action 0 of a chain keeps sharing
whatever memo this `execute()` call was handed (the single-execution
path's entry-level memo, or G4's own fresh per-row memo for row i>0 of
a fan-out) — completely unchanged, including `_HALT_MEMO_KEY`'s
one-memo-per-fire contract. Every action AFTER THE FIRST gets an
independent fresh read, via `resolve_halt_once({})` — a brand-new,
memo-free dict, so the extra read can never read OR write
`context[_HALT_MEMO_KEY]` itself. `execute()` does not own `context`
(a caller may reuse it across several `execute()` calls, or may be the
`_resolve_agent_mode_bare()` memo installer itself), so mutating that
memo in place for a mid-chain re-read would leak into a LATER,
unrelated call sharing the same memo object — reopening audit-1/F7's
cross-agent staleness bug from the opposite direction. This is why the
fix reads into a throwaway `{}`, never `context[_HALT_MEMO_KEY]` — see
`test_audit2_g4_halt_fanout_staleness.py`'s own
`TestNoDoubleReadWithinOneRowsExecuteCall`, amended alongside this fix,
for the direct proof that the row's own memo is left untouched by a
mid-chain action's extra read.

Composition with audit-2/G4 (the row axis) is proven in section 3
below: the two axes stack independently. G4 decides ONLY which memo
object enters `execute()` for a row's action 0; this fix decides
whether each action AFTER the first in that SAME row's chain re-reads
— regardless of which row it belongs to, and regardless of whether
that row's own action 0 happened to share a memo or get a fresh one.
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
)

# Reuse the SAME fixtures the pre-existing fan-out and halt-memo test
# files already established, rather than inventing parallel ones.
from backend.tests.test_sprint17_explicit_alert_mode_tag import _Agent, _match
from backend.tests.test_agent_action_fanout import _row, _m


def _now():
    return datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc)


# A 2-action chain — mirrors the "roll" pattern named in the task brief
# (close one leg, open a replacement). Both actions are plain
# close_position calls (the action TYPE is irrelevant to this bug —
# only "is it a broker-hitting action, dispatched through
# _resolve_mode" matters), with distinct symbols so a test can tell
# which action a captured `mode` belongs to if ever needed.
_TWO_ACTION_CHAIN = [
    {"type": "close_position", "params": {"account": "ZG0790", "symbol": "LEG_A"}},
    {"type": "close_position", "params": {"account": "ZG0790", "symbol": "LEG_B"}},
]

# The fan-out-compatible version — both actions reference $row, exactly
# like the pre-existing G4 fixture's `_CLOSE_ACTION`, so a 2+-row
# fan-out with a 2-action chain per row actually activates fan-out
# (_ae_actions_use_row_ref requires at least one $row reference; both
# actions carry one here so either action alone would already qualify).
_TWO_ACTION_ROW_CHAIN = [
    {
        "type": "close_position",
        "params": {"account": {"$row": "account_id"}, "symbol": {"$row": "symbol"}},
    },
    {
        "type": "close_position",
        "params": {"account": {"$row": "account_id"}, "symbol": {"$row": "symbol"}},
    },
]


@pytest.fixture(autouse=True)
def _clear_latch():
    agent_engine._V2_LATCH.clear()
    yield
    agent_engine._V2_LATCH.clear()


# ═══════════════════════════════════════════════════════════════════════════
#  1. Core correctness proof — the confirmed within-chain staleness bug,
#     closed, driven through the REAL `execute()` directly.
# ═══════════════════════════════════════════════════════════════════════════

class TestWithinChainActionsGetIndependentHaltReads:
    @pytest.mark.asyncio
    async def test_two_action_chain_flag_flip_action1_live_action2_halt(self, monkeypatch):
        """The core proof. `get_bool_fresh` answers DIFFERENTLY across
        successive calls (an operator flipping HALT on mid-chain):
        [False, True]. Pre-fix, BOTH actions would share the ONE
        pre-loop read (False/live), so action 2 would wrongly dispatch
        live even though the flag flipped while action 1's own
        (simulated-slow) dispatch was in flight. Post-fix, action 1
        dispatches live (the shared pre-loop read); action 2
        independently re-reads and correctly observes the flipped
        value, dispatching halt. Exactly 2 reads total."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[False, True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=950, slug="test-p12-roll", actions=_TWO_ACTION_CHAIN, trade_mode="live")
        context: dict = {}

        with (
            patch.object(actions_mod, "_al_dispatch_by_mode",
                         new=AsyncMock(return_value=True)) as mock_dispatch,
            patch.object(actions_mod, "_exchange_gate_passes", return_value=(True, "")),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await actions_mod.execute(agent, agent.actions, context)

        assert fresh.await_count == 2, (
            f"expected exactly 2 fresh DB reads (1 per action in the "
            f"2-action chain), got {fresh.await_count}"
        )
        seen_modes = [c.args[1] for c in mock_dispatch.call_args_list]
        assert seen_modes == ["live", "halt"], (
            f"action 1 must dispatch live (shared pre-loop read, False); "
            f"action 2 must independently observe the FLIPPED value "
            f"(True) and dispatch halt — got {seen_modes}"
        )
        # The final scratch key reflects action 2's own read.
        assert context["halt_live_trading"] is True

    @pytest.mark.asyncio
    async def test_flag_never_flips_both_actions_agree_live(self, monkeypatch):
        """Sanity companion — when the flag does NOT flip mid-chain
        (every read would answer the same), both actions still
        correctly agree, proving the fix doesn't spuriously diverge
        actions when there is nothing to disagree about."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[False, False])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=951, slug="test-p12-stable", actions=_TWO_ACTION_CHAIN, trade_mode="live")
        context: dict = {}

        with (
            patch.object(actions_mod, "_al_dispatch_by_mode",
                         new=AsyncMock(return_value=True)) as mock_dispatch,
            patch.object(actions_mod, "_exchange_gate_passes", return_value=(True, "")),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await actions_mod.execute(agent, agent.actions, context)

        assert fresh.await_count == 2
        seen_modes = [c.args[1] for c in mock_dispatch.call_args_list]
        assert seen_modes == ["live", "live"]


# ═══════════════════════════════════════════════════════════════════════════
#  2. Regression — a 1-action chain is completely unaffected.
# ═══════════════════════════════════════════════════════════════════════════

class TestSingleActionChainUnaffected:
    @pytest.mark.asyncio
    async def test_single_action_chain_shares_one_read_exactly_one_call(self, monkeypatch):
        """A 1-action chain has no "action after the first" to re-read
        for — exactly 1 fresh read, byte-identical to the pre-fix
        behaviour, and to the single-execution path's existing
        audit-1/F7 guarantee."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(
            id=952, slug="test-p12-single-action", trade_mode="live",
            actions=[{"type": "close_position", "params": {"account": "ZG0790", "symbol": "A"}}],
        )
        context: dict = {}

        with (
            patch.object(actions_mod, "_al_dispatch_by_mode",
                         new=AsyncMock(return_value=True)) as mock_dispatch,
            patch.object(actions_mod, "_exchange_gate_passes", return_value=(True, "")),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await actions_mod.execute(agent, agent.actions, context)

        assert fresh.await_count == 1
        seen_modes = [c.args[1] for c in mock_dispatch.call_args_list]
        assert seen_modes == ["halt"]

    @pytest.mark.asyncio
    async def test_end_to_end_single_action_agent_via_survivor_entry_unaffected(self, monkeypatch):
        """Same regression, but through the REAL `_cycle_dispatch_
        survivors` -> `_ae_dispatch_survivor_entry` -> `execute()` call
        chain (no `$row`, no fan-out — today's unconditional single-
        execution behaviour), mirroring the pre-existing audit-1/F7
        coverage: exactly 1 fresh read shared by the alert tag and the
        single action's dispatch."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[False])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=953, slug="test-p12-e2e-single", trade_mode="live")  # default: 1 action

        pending: list = []
        fired = _cycle_maybe_buffer_fire(
            agent, [_match()], now=_now(),
            bypass_suppression=True, bypass_schedule=True,
            sim_mode=False, alert_state={}, cfg={'cooldown_min': 30},
            broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
        )
        assert fired

        with (
            patch.object(actions_mod, "_al_dispatch_by_mode",
                         new=AsyncMock(return_value=True)) as mock_dispatch,
            patch.object(actions_mod, "_exchange_gate_passes", return_value=(True, "")),
            patch.object(agent_engine, "_v2_send_rich_alert", new=AsyncMock(return_value=False)),
            patch.object(agent_engine, "dispatch", new=AsyncMock()),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await _cycle_dispatch_survivors(pending, _now(), {}, None)

        assert fresh.await_count == 1
        seen_modes = [c.args[1] for c in mock_dispatch.call_args_list]
        assert seen_modes == ["live"]


# ═══════════════════════════════════════════════════════════════════════════
#  3. Composition proof — audit-2/G4 (row axis) x audit-2/P1-2 (action
#     axis) stack independently, through the REAL production call chain.
# ═══════════════════════════════════════════════════════════════════════════

class TestG4RowAxisAndP12ActionAxisComposeIndependently:
    @pytest.mark.asyncio
    async def test_two_row_fanout_two_action_chains_both_axes_independently_fresh(
        self, monkeypatch,
    ):
        """2 rows x 2 actions per row = 4 action dispatches. HALT is
        sequenced [False, True, True, False] across all 4 reads, in
        dispatch order (row0/action0, row0/action1, row1/action0,
        row1/action1) — chosen (per advisor review) specifically so
        NEITHER fix alone can pass this test:

          - Without G4 (row axis): row1/action0 would reuse the
            entry-level memo (False, from row0/action0) instead of
            re-reading — row1/action0 would wrongly go live instead of
            halt, and the total read count would be 3, not 4.
          - Without P1-2 (action axis): row0/action1 and row1/action1
            would each reuse their OWN row's action-0 value instead of
            re-reading — row0/action1 would wrongly go live (sharing
            row0/action0's False) instead of halt, and the total read
            count would be 2, not 4.

        Expected modes, with BOTH fixes: [live, halt, halt, live].
        row0/action0 shares the entry-level (alert-tag) read (False);
        row0/action1 independently re-reads and observes the flip
        (True/halt); row1/action0 — per G4 — gets its OWN fresh memo
        and independently reads (True/halt); row1/action1 — per P1-2
        — independently re-reads this row's own chain and observes
        the flip BACK (False/live). Exactly 4 fresh DB reads total."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[False, True, True, False])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(
            id=960, slug="test-p12-g4-composition", actions=_TWO_ACTION_ROW_CHAIN,
            trade_mode="live",
        )
        rows = [
            _row("ZG0790", tradingsymbol="NIFTY26DEC22500CE"),
            _row("ZJ6294", tradingsymbol="BANKNIFTY26DEC48000PE"),
        ]
        matches = [_m(account=r['account'], row=r, value=-10.0 - i) for i, r in enumerate(rows)]

        pending: list = []
        fired = _cycle_maybe_buffer_fire(
            agent, matches, now=_now(),
            bypass_suppression=True, bypass_schedule=True,
            sim_mode=False, alert_state={}, cfg={'cooldown_min': 30},
            broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
        )
        assert fired, "fixture setup error — fan-out matches must latch and fire"

        with (
            patch.object(actions_mod, "_al_dispatch_by_mode",
                         new=AsyncMock(return_value=True)) as mock_dispatch,
            patch.object(actions_mod, "_exchange_gate_passes", return_value=(True, "")),
            patch.object(agent_engine, "_v2_send_rich_alert", new=AsyncMock(return_value=False)),
            patch.object(agent_engine, "dispatch", new=AsyncMock()),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await _cycle_dispatch_survivors(pending, _now(), {}, None)

        assert mock_dispatch.call_count == 4, (
            f"expected 4 real dispatch hand-offs (2 rows x 2 actions), "
            f"got {mock_dispatch.call_count}"
        )
        seen_modes = [c.args[1] for c in mock_dispatch.call_args_list]
        assert seen_modes == ["live", "halt", "halt", "live"], (
            f"expected [live, halt, halt, live] discriminating both the "
            f"row axis (G4) and the action axis (P1-2) — got {seen_modes}"
        )
        assert fresh.await_count == 4, (
            f"expected exactly 4 fresh DB reads (one per action dispatch, "
            f"across both rows), got {fresh.await_count}"
        )


# ═══════════════════════════════════════════════════════════════════════════
#  4. Dev/sim/replay gating is unaffected by the within-chain fix.
# ═══════════════════════════════════════════════════════════════════════════

class TestDevAndSimGatingUnaffected:
    @pytest.mark.asyncio
    async def test_dev_branch_two_action_chain_zero_reads(self, monkeypatch):
        """On dev, `resolve_halt_once()` short-circuits on `is_prod_
        branch() is False` before it ever reaches `get_bool_fresh()` —
        true for the pre-loop read AND for every per-action re-read
        this fix adds. A 2-action chain on dev must still cost ZERO DB
        reads, exactly as before this fix."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=954, slug="test-p12-dev-chain", actions=_TWO_ACTION_CHAIN, trade_mode="live")
        context: dict = {}

        with (
            patch.object(actions_mod, "_al_dispatch_by_mode",
                         new=AsyncMock(return_value=True)) as mock_dispatch,
            patch.object(actions_mod, "_exchange_gate_passes", return_value=(True, "")),
            patch("backend.shared.helpers.settings.get_bool", return_value=False),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await actions_mod.execute(agent, agent.actions, context)

        fresh.assert_not_awaited()
        # Dev's branch resolves to "paper" before halt is ever consulted.
        seen_modes = [c.args[1] for c in mock_dispatch.call_args_list]
        assert seen_modes == ["paper", "paper"]

    @pytest.mark.asyncio
    async def test_prod_sim_mode_two_action_chain_resolves_sim_regardless_of_halt(
        self, monkeypatch,
    ):
        """On PROD, a sim-mode 2-action chain's FINAL mode must still
        resolve to 'sim' for every action regardless of the halt
        flag's value — `_resolve_mode()` checks `context['sim_mode']`
        FIRST, before it ever looks at the halt key. This documents
        the real, honest cost (both the pre-loop read AND this fix's
        per-action re-reads happen on prod even for a sim chain, since
        `execute()` never forwards sim_mode into `resolve_halt_once()`
        — pre-existing design, confirmed unaffected by this fix) rather
        than asserting an idealized 'zero reads' claim."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[False, True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=955, slug="test-p12-prod-sim-chain", actions=_TWO_ACTION_CHAIN, trade_mode="live")
        context: dict = {"sim_mode": True}

        with (
            patch.object(actions_mod, "_al_dispatch_by_mode",
                         new=AsyncMock(return_value=True)) as mock_dispatch,
            patch.object(actions_mod, "_exchange_gate_passes", return_value=(True, "")),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await actions_mod.execute(agent, agent.actions, context)

        seen_modes = [c.args[1] for c in mock_dispatch.call_args_list]
        assert seen_modes == ["sim", "sim"], (
            f"a sim-mode chain must resolve every action to 'sim', "
            f"regardless of the halt flag's value — got {seen_modes}"
        )
        # Honest cost: reads still happen on prod (pre-existing design),
        # one per action, exactly like the non-sim case.
        assert fresh.await_count == 2


# ═══════════════════════════════════════════════════════════════════════════
#  5. No new double-read race inside one action's own dispatch.
# ═══════════════════════════════════════════════════════════════════════════

class TestNoDoubleReadWithinOneActionsOwnDispatch:
    @pytest.mark.asyncio
    async def test_execute_calls_get_bool_fresh_exactly_twice_for_a_two_action_chain(
        self, monkeypatch,
    ):
        """The real `execute()`'s own two halt-reading call sites (the
        unconditional pre-loop read, and this fix's per-action
        re-read for action_index > 0) must each fire exactly once for
        a 2-action chain — never a THIRD read that would mean one
        action's own dispatch observed two independent, possibly
        disagreeing values. `get_bool_fresh` is the lowest-level real
        DB entry point `resolve_halt_once()` calls; counting ITS calls
        — rather than `resolve_halt_once()`'s own, which may be called
        with a memo that short-circuits before ever reaching `get_bool_
        fresh` — is the honest proof of real DB cost."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[True, True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=956, slug="test-p12-no-double-read", actions=_TWO_ACTION_CHAIN, trade_mode="live")
        context: dict = {}

        with (
            patch.object(actions_mod, "_al_dispatch_by_mode", new=AsyncMock(return_value=True)),
            patch.object(actions_mod, "_exchange_gate_passes", return_value=(True, "")),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await actions_mod.execute(agent, agent.actions, context)

        assert fresh.await_count == 2, (
            f"expected exactly 2 real get_bool_fresh() calls for this "
            f"one execute() call (2 actions, 1 each) — never more, "
            f"which would mean a single action's own dispatch read "
            f"halt twice — got {fresh.await_count}"
        )
