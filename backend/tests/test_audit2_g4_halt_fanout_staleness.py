"""
audit-2/G4 — a multi-row Sprint 16 `$row` fan-out shared ONE entry-
level halt memo across every matched row, via `action_ctx = dict(
context)`'s SHALLOW copy (the memo is a nested dict object; a shallow
copy copies the key -> value reference, not the dict itself). So once
the first of (alert-tag read, row 0's `execute()` call) filled it,
every LATER row's `execute()` call silently reused that cached value
instead of re-checking `execution.halt_live_trading` — even though
`execute()` can run a real, slow broker call (e.g. `chase_order()`)
per row, and rows are awaited sequentially.

Confirmed failure mode: LOCK is off when row 1 reads it; an operator
flips LOCK on while row 1's broker call is still in flight; rows 2..N
still dispatch LIVE, frozen from before the operator's action — the
exact scenario the prod kill switch exists to stop.

Fix (`agent_engine._ae_dispatch_actions`'s fan-out loop, per advisor
review): row 0 keeps sharing the entry-level memo the caller installed
on `context` (`actions._HALT_MEMO_KEY`) — its gap from the alert's own
earlier read is the SAME gap the single-execution path already accepts
under audit-1/F7, and `_v2_send_rich_alert`'s own mode tag is computed
BEFORE this loop ever runs over the WHOLE entry's `matches_`, so it was
never "about" any one row past the first to begin with. Every row AFTER
the first gets its OWN fresh, independent memo dict, so its `resolve_
halt_once()` call always pays for a new DB round-trip rather than
reusing a value that may now be stale.

This file complements (does not duplicate) `test_audit1_f7_halt_
resolve_once.py`, which pins the single-execution / one-entry-one-memo
contract this fix leaves completely unchanged.

Amended for audit-2/P1-2 — section 4 below (`TestNoDoubleReadWithin
OneRowsExecuteCall`) originally proved "`execute()` reads halt exactly
ONCE per call, regardless of action count"; that was itself the
confirmed P1-2 bug (a chain's second broker-hitting action dispatching
against a value read before the chain's FIRST action). The test is
renamed and reasserted for the real, fixed behaviour — see that
class's own comment, and `test_audit2_p1_2_halt_within_chain_
staleness.py` for the dedicated fix coverage, including the row ×
action composition proof.

Two of the ORIGINAL task brief's test specs do not match the real
code and are corrected here (confirmed via a fresh read of `execute()`
and `_resolve_agent_mode_bare()`, and via advisor review):

  - "A fan-out entry where NO action references halt at all -> zero DB
    reads either way." False on PROD even before this fix:
    `_resolve_agent_mode_bare()` (the alert-tag resolver, called once
    per ENTRY regardless of action type) and `execute()`'s own
    unconditional pre-loop read (`actions.py` ~line 1108: `if is_prod_
    branch(): context["halt_live_trading"] = await resolve_halt_
    once(context)`, BEFORE the per-action loop even starts) both read
    regardless of whether any action in the chain is broker-hitting.
    "Zero reads" only holds on DEV (`is_prod_branch()` False short-
    circuits `resolve_halt_once()` before it ever reaches `get_bool_
    fresh()`) or under sim_mode/replay_mode passed explicitly to
    `resolve_halt_once()` (never how `execute()` itself calls it).
  - "A fan-out under sim_mode -> no DB read for every row." False on
    PROD for the identical reason: `execute()`'s pre-loop read never
    forwards `sim_mode`/`replay_mode` into `resolve_halt_once()`, so it
    always resolves fresh via `is_prod_branch()` alone. The FINAL mode
    for every row still correctly resolves to "sim" either way, because
    `_resolve_mode()` checks `context["sim_mode"]` FIRST, before ever
    looking at the halt value — so correctness is unaffected, but the
    read genuinely happens on prod. This file tests the REAL behaviour
    (dev: zero reads; prod: reads happen, outcome unaffected) rather
    than the brief's idealized claim.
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
from backend.tests.test_sprint17_explicit_alert_mode_tag import _Agent
from backend.tests.test_agent_action_fanout import _row, _m


def _now():
    return datetime(2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc)


_CLOSE_ACTION = [{
    "type": "close_position",
    "params": {
        "account": {"$row": "account_id"},
        "symbol":  {"$row": "symbol"},
    },
}]


@pytest.fixture(autouse=True)
def _clear_latch():
    agent_engine._V2_LATCH.clear()
    yield
    agent_engine._V2_LATCH.clear()


async def _run_fanout_tick(agent, matches, *, context=None):
    """Drive the REAL dispatch gate (`_cycle_maybe_buffer_fire` ->
    `_cycle_dispatch_survivors` -> `_ae_dispatch_survivor_entry` ->
    `_ae_dispatch_actions`), with `_v2_send_rich_alert` returning a
    real (non-sentinel) False and `dispatch` mocked, so the REAL
    `_resolve_agent_mode_bare()` runs for the alert-tag resolution
    (the entry-level read) exactly as it does in production.
    `execute` is replaced by a fake that calls the REAL `actions.
    resolve_halt_once()` against whatever `action_ctx` it is handed —
    mirroring `execute()`'s own ~line 1108 pre-loop call exactly, so
    the memo-sharing/fresh-memo behaviour under test is the real
    mechanism, not a re-implementation of it."""
    pending: list = []
    fired = _cycle_maybe_buffer_fire(
        agent, matches, now=_now(),
        bypass_suppression=True, bypass_schedule=True,
        sim_mode=False, alert_state={}, cfg={'cooldown_min': 30},
        broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
    )
    assert fired, "fixture setup error — fan-out matches must latch and fire"
    ctx = dict(context or {})
    observed_halt_values: list = []

    async def _fake_execute(agent, actions, action_ctx):
        from backend.shared.helpers.utils import is_prod_branch
        if is_prod_branch():
            value = await actions_mod.resolve_halt_once(action_ctx)
        else:
            value = False
        observed_halt_values.append(value)

    with (
        patch.object(agent_engine, "_v2_send_rich_alert", new=AsyncMock(return_value=False)),
        patch.object(agent_engine, "dispatch", new=AsyncMock()),
        patch.object(agent_engine, "execute", new=AsyncMock(side_effect=_fake_execute)),
    ):
        await _cycle_dispatch_survivors(pending, _now(), ctx, None)
    return observed_halt_values, ctx


# ═══════════════════════════════════════════════════════════════════════════
#  1. Core correctness proof — the confirmed staleness bug, closed.
# ═══════════════════════════════════════════════════════════════════════════

class TestFanoutRowsGetIndependentHaltReads:
    @pytest.mark.asyncio
    async def test_three_row_fanout_flag_flip_row0_live_rows1_and_2_halt(self, monkeypatch):
        """The core proof. `get_bool_fresh` answers DIFFERENTLY across
        successive calls (an operator flipping LOCK on mid-fan-out):
        [False, True, True]. Pre-fix, ALL THREE rows would share the
        ENTRY-level memo filled by the alert-tag read (the first call),
        so every row would observe False (live) — rows 1 and 2 would
        wrongly dispatch live even though the flag flipped. Post-fix,
        only row 0 reuses the entry read (also False); rows 1 and 2
        each get their own fresh read (True, True) and correctly halt.
        Exactly 3 reads total — not 4 (would mean row 0 also got a
        fresh read, over-correcting) and not 1 (the pre-fix bug)."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[False, True, True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=901, slug="test-g4-fanout", actions=_CLOSE_ACTION, trade_mode="live")
        rows = [
            _row("ZG0790", tradingsymbol="NIFTY26DEC22500CE"),
            _row("ZJ6294", tradingsymbol="BANKNIFTY26DEC48000PE"),
            _row("ZG0790", tradingsymbol="RELIANCE"),
        ]
        matches = [_m(account=r['account'], row=r, value=-10.0 - i) for i, r in enumerate(rows)]

        observed, ctx = await _run_fanout_tick(agent, matches)

        assert fresh.await_count == 3, (
            f"expected exactly 3 fresh DB reads (1 alert-tag + 2 independent "
            f"row reads for rows 1,2; row 0 reuses the alert's read), got "
            f"{fresh.await_count}"
        )
        assert observed == [False, True, True], (
            f"row 0 must reuse the alert's read (False/live); rows 1 and 2 "
            f"must each independently observe the FLIPPED value (True/halt) "
            f"— got {observed}"
        )
        assert actions_mod._HALT_MEMO_KEY not in ctx, (
            "the per-entry memo must be removed from the outer context once "
            "this entry's processing (including the whole fan-out) is done"
        )

    @pytest.mark.asyncio
    async def test_flag_never_flips_all_three_rows_agree_halt(self, monkeypatch):
        """Sanity companion — when the flag does NOT flip mid-fan-out
        (every read would answer the same), every row still correctly
        agrees, proving the fix doesn't spuriously diverge rows when
        there is nothing to disagree about."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[True, True, True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=902, slug="test-g4-fanout-stable", actions=_CLOSE_ACTION, trade_mode="live")
        rows = [
            _row("ZG0790", tradingsymbol="NIFTY26DEC22500CE"),
            _row("ZJ6294", tradingsymbol="BANKNIFTY26DEC48000PE"),
            _row("ZG0790", tradingsymbol="RELIANCE"),
        ]
        matches = [_m(account=r['account'], row=r, value=-10.0 - i) for i, r in enumerate(rows)]

        observed, _ = await _run_fanout_tick(agent, matches)

        assert fresh.await_count == 3
        assert observed == [True, True, True]

    @pytest.mark.asyncio
    async def test_single_row_fanout_shares_entry_memo_exactly_one_read(self, monkeypatch):
        """Boundary case distinguishing this fix's design from the
        rejected alternative (give EVERY row, including row 0, its own
        fresh memo): a genuine 1-row fan-out must still cost exactly 1
        DB read, not 2 — row 0 reuses the entry-level (alert-tag) read,
        exactly like the single-execution path already does under
        audit-1/F7. If row 0 got its own fresh memo too, this would
        assert 2 and fail, distinguishing the two designs."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[False, True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=903, slug="test-g4-fanout-single", actions=_CLOSE_ACTION, trade_mode="live")
        matches = [_m(account="ZG0790", row=_row("ZG0790", tradingsymbol="NIFTY26DEC22500CE"))]

        observed, _ = await _run_fanout_tick(agent, matches)

        assert fresh.await_count == 1, (
            f"a 1-row fan-out must share the entry-level memo for its one "
            f"row — exactly 1 read, got {fresh.await_count}"
        )
        assert observed == [False]


# ═══════════════════════════════════════════════════════════════════════════
#  2. Regression — the single-execution (non-fan-out) path is untouched.
# ═══════════════════════════════════════════════════════════════════════════

class TestSingleExecutionPathUnaffected:
    @pytest.mark.asyncio
    async def test_single_execution_path_shares_one_memo_exactly_one_read(self, monkeypatch):
        """An agent with NO `$row` usage fires `execute()` exactly once
        for the whole entry (today's unconditional behaviour,
        untouched by this fix). The alert-tag read and that one
        `execute()` call must still share the IDENTICAL single memo —
        exactly 1 DB read for the whole entry, matching audit-1/F7's
        pre-existing guarantee byte for byte."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[True, False])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=910, slug="test-g4-no-fanout", trade_mode="live",
                        actions=[{"type": "close_position", "params": {}}])
        matches = [_m()]

        observed, ctx = await _run_fanout_tick(agent, matches)

        assert fresh.await_count == 1, (
            f"the single-execution path must still cost exactly 1 DB read "
            f"for the whole entry (no fan-out means no per-row memo "
            f"splitting), got {fresh.await_count}"
        )
        assert observed == [True]
        assert actions_mod._HALT_MEMO_KEY not in ctx


# ═══════════════════════════════════════════════════════════════════════════
#  3. Dev/sim/replay gating is unaffected by the fan-out memo-splitting fix.
# ═══════════════════════════════════════════════════════════════════════════

class TestDevAndSimGatingUnaffected:
    @pytest.mark.asyncio
    async def test_dev_branch_fanout_zero_reads_regardless_of_row_count(self, monkeypatch):
        """On dev, `resolve_halt_once()` short-circuits on `is_prod_
        branch() is False` before it ever reaches `get_bool_fresh()` —
        true for the entry-level (alert-tag) call AND for every row's
        `execute()` call, fresh memo or not. A 3-row fan-out on dev
        must still cost ZERO DB reads, exactly as before this fix."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=920, slug="test-g4-dev-fanout", actions=_CLOSE_ACTION, trade_mode="live")
        rows = [
            _row("ZG0790", tradingsymbol="NIFTY26DEC22500CE"),
            _row("ZJ6294", tradingsymbol="BANKNIFTY26DEC48000PE"),
            _row("ZG0790", tradingsymbol="RELIANCE"),
        ]
        matches = [_m(account=r['account'], row=r, value=-10.0 - i) for i, r in enumerate(rows)]

        observed, _ = await _run_fanout_tick(agent, matches)

        fresh.assert_not_awaited()
        assert observed == [False, False, False]

    @pytest.mark.asyncio
    async def test_prod_fanout_sim_mode_resolves_sim_for_every_row_regardless_of_halt_value(
        self, monkeypatch,
    ):
        """On PROD, a sim-mode fan-out's FINAL per-row mode must still
        resolve to 'sim' for every row regardless of what the halt
        flag reads as — `_resolve_mode()` checks `context['sim_mode']`
        FIRST, before it ever looks at the halt key. This is unaffected
        by the memo-splitting fix: each row still independently reads
        the (irrelevant, for sim) halt value via its own fresh memo,
        but the fix never changes WHICH value wins the precedence
        check. This documents the real, honest cost (reads happen on
        prod even for a sim fan-out — pre-existing `execute()` design,
        not introduced by this fix) rather than asserting the brief's
        idealized 'zero reads' claim, which the fresh read of
        `execute()`'s own body disproves for the prod branch."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[False, True, True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(id=921, slug="test-g4-prod-sim-fanout", actions=_CLOSE_ACTION, trade_mode="live")
        rows = [
            _row("ZG0790", tradingsymbol="NIFTY26DEC22500CE"),
            _row("ZJ6294", tradingsymbol="BANKNIFTY26DEC48000PE"),
        ]
        matches = [_m(account=r['account'], row=r, value=-10.0 - i) for i, r in enumerate(rows)]

        pending: list = []
        fired = _cycle_maybe_buffer_fire(
            agent, matches, now=_now(),
            bypass_suppression=True, bypass_schedule=True,
            sim_mode=True, alert_state={}, cfg={'cooldown_min': 30},
            broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
        )
        assert fired
        seen_modes: list = []

        async def _fake_execute(agent, actions, action_ctx):
            from backend.api.algo.actions import _resolve_mode
            # Mirrors execute()'s own unconditional pre-loop read.
            action_ctx["halt_live_trading"] = await actions_mod.resolve_halt_once(action_ctx)
            seen_modes.append(_resolve_mode("close_position", agent, action_ctx))

        with (
            patch.object(agent_engine, "_v2_send_rich_alert", new=AsyncMock(return_value=False)),
            patch.object(agent_engine, "dispatch", new=AsyncMock()),
            patch.object(agent_engine, "execute", new=AsyncMock(side_effect=_fake_execute)),
        ):
            await _cycle_dispatch_survivors(pending, _now(), {}, None)

        assert seen_modes == ["sim", "sim"], (
            f"a sim-mode fan-out must resolve every row to 'sim', regardless "
            f"of the halt flag's value — got {seen_modes}"
        )


# ═══════════════════════════════════════════════════════════════════════════
#  4. No new double-read race inside a single row's own `execute()` call.
#
#  SUPERSEDED by audit-2/P1-2 (see test_audit2_p1_2_halt_within_chain_
#  staleness.py for the full fix and its own dedicated coverage). The
#  class name/test below used to prove "execute() reads halt exactly
#  ONCE per call, regardless of action count" — that was itself the
#  confirmed P1-2 bug (a chain's second broker-hitting action could
#  dispatch against a halt value read before the chain's first action,
#  which can run a real, slow broker round-trip, even started). Kept
#  here (renamed, reasserted) rather than deleted, because this test's
#  OWN original purpose — proving a fan-out row's fresh per-row memo
#  never causes a SECOND, independent read to disagree with the FIRST
#  read for that SAME action — is still a real, valid property P1-2
#  must not have broken: P1-2 adds one fresh read per action AFTER the
#  first, but never a second read for one action.
# ═══════════════════════════════════════════════════════════════════════════

class TestNoDoubleReadWithinOneRowsExecuteCall:
    @pytest.mark.asyncio
    async def test_execute_reads_halt_once_per_action_never_twice_for_one_action(
        self, monkeypatch,
    ):
        """audit-2/P1-2 narrowed this file's own original claim from
        "exactly ONCE per call" to "exactly once PER ACTION" — proven
        here with the REAL `execute()`, two broker actions in one
        agent, and a single fresh per-row memo dict (exactly what row
        1+ of a real fan-out would be handed). Two actions now cost
        two fresh reads (one each), never one (the P1-2 bug) and never
        more than two (which would mean some action read halt twice —
        a new race P1-2 must not introduce). The row's OWN memo value
        — written only by action 0's read, since action 1's read uses
        a brand-new memo-free dict per P1-2's own design — must still
        reflect action 0's read, never action 1's, proving P1-2's
        extra read never leaks back into the row's shared memo
        object."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[True, False])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(
            id=930, slug="test-g4-one-row-two-actions", trade_mode="live",
            actions=[
                {"type": "close_position", "params": {"account": "ZG0790", "symbol": "NIFTY26DECFUT"}},
                {"type": "close_position", "params": {"account": "ZG0790", "symbol": "NIFTY26DECFUT"}},
            ],
        )
        # A fresh, independent per-row memo — exactly what row 1+ of a
        # real fan-out would be handed.
        action_ctx = {actions_mod._HALT_MEMO_KEY: {}}
        with (
            patch.object(actions_mod, "_al_dispatch_by_mode",
                         new=AsyncMock(return_value=True)) as mock_dispatch,
            patch.object(actions_mod, "_exchange_gate_passes", return_value=(True, "")),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await actions_mod.execute(agent, agent.actions, action_ctx)

        assert fresh.await_count == 2, (
            f"expected exactly 2 fresh reads (1 per action, P1-2), got "
            f"{fresh.await_count} reads"
        )
        seen_modes = [c.args[1] for c in mock_dispatch.call_args_list]
        assert seen_modes == ["halt", "live"], (
            f"action 0 observes the row memo's read (True/halt); action 1 "
            f"independently observes the flipped second read (False/live) "
            f"— got {seen_modes}"
        )
        # The row's own memo (what G4 hands to row 1+, or what the
        # single-execution path shares with the alert tag) is written
        # ONLY by action 0's shared read — action 1's P1-2 read uses a
        # brand-new, memo-free dict and must never write back into it.
        assert action_ctx[actions_mod._HALT_MEMO_KEY]["value"] is True


# ═══════════════════════════════════════════════════════════════════════════
#  5. End-to-end through the REAL call chain — not just the memo mechanism.
# ═══════════════════════════════════════════════════════════════════════════

class TestEndToEndRealExecuteFanout:
    @pytest.mark.asyncio
    async def test_real_execute_flag_flip_mid_fanout_row0_live_rows1_and_2_halt(
        self, monkeypatch,
    ):
        """Drives the REAL `execute()` (real `$row` resolution, real
        `_resolve_mode()`, real `_al_dispatch_by_mode` hand-off point)
        through the real `_ae_dispatch_survivor_entry` ->
        `_ae_dispatch_actions` chain — not the isolated memo helper —
        proving the fix holds through the genuine production call path.
        `_al_dispatch_by_mode` is mocked at the lowest level whose
        `mode` argument reveals the real per-row outcome; the exchange-
        open gate and DB event logging are mocked (the market-hours and
        AgentEvent-write concerns are orthogonal to this bug)."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(side_effect=[False, True, True])
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(
            id=940, slug="test-g4-e2e-fanout", actions=_CLOSE_ACTION, trade_mode="live",
        )
        rows = [
            _row("ZG0790", tradingsymbol="NIFTY26DEC22500CE", exchange="NFO", product="NRML"),
            _row("ZJ6294", tradingsymbol="BANKNIFTY26DEC48000PE", exchange="NFO", product="NRML"),
            _row("ZG0790", tradingsymbol="RELIANCE", exchange="NFO", product="NRML"),
        ]
        matches = [_m(account=r['account'], row=r, value=-10.0 - i) for i, r in enumerate(rows)]

        pending: list = []
        fired = _cycle_maybe_buffer_fire(
            agent, matches, now=_now(),
            bypass_suppression=True, bypass_schedule=True,
            sim_mode=False, alert_state={}, cfg={'cooldown_min': 30},
            broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
        )
        assert fired

        with (
            patch.object(actions_mod, "_al_dispatch_by_mode",
                         new=AsyncMock(return_value=True)) as dispatch_mock,
            patch.object(actions_mod, "_exchange_gate_passes", return_value=(True, "")),
            patch.object(agent_engine, "_v2_send_rich_alert", new=AsyncMock(return_value=False)),
            patch.object(agent_engine, "dispatch", new=AsyncMock()),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await _cycle_dispatch_survivors(pending, _now(), {}, None)

        assert dispatch_mock.call_count == 3, (
            f"expected 3 real dispatch hand-offs (one per matched row), "
            f"got {dispatch_mock.call_count}"
        )
        seen_modes = [c.args[1] for c in dispatch_mock.call_args_list]
        assert seen_modes == ["live", "halt", "halt"], (
            f"row 0 must dispatch live (reused the alert's pre-flip read); "
            f"rows 1 and 2 must each independently observe the flipped "
            f"halt flag and dispatch halt — got {seen_modes}"
        )
        # Exactly 3 fresh reads for this whole entry (1 alert-tag read
        # reused by row 0, plus 2 independent reads for rows 1 and 2).
        assert fresh.await_count == 3, (
            f"expected exactly 3 real DB reads for this entry, got "
            f"{fresh.await_count}"
        )
