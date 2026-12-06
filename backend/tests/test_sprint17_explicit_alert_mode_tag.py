"""
Sprint 17 — an explicit `alert(...)` DO-clause (events.py:dispatch()'s
own condition-breach path, distinct from the rich-alert table path) must
show `[PAPER]`/`[SHADOW]`/`[HALT]` on every channel when fired under
those modes, same as it already shows `[SIM]`/`[REPLAY]`. The audit
trail (`/admin/audit` rows for agent actions) must also show the
resolved mode as a prefix.

This file covers the two real "wiring" call sites that resolve
`mode_tag` and pass it into `dispatch()` (`agent_engine.py`'s
`_cycle_dispatch_preamble_entry` and `_ae_dispatch_survivor_entry`), and
the end-to-end audit-trail proof for `actions.py`'s already-existing
`tag` plumbing (`_log_action_success`/`_al_action_failed_audit`).

The golden-text proof that `mode_tag` reaches the FINAL rendered
Telegram/ntfy/email text lives in test_alert_golden.py
(`test_explicit_alert_dispatch_mode_tag_golden_round_trip` and its sim
regression sibling) and the per-function unit coverage for
`_build_dispatch_bodies`/`_classify_recorded_channel`/
`_emit_breach_record`/`_build_dispatch_email_body` lives in
test_events_dispatch.py — this file does not re-prove those, it proves
the two real callers compute and pass the right value.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import agent_engine
from backend.api.algo.agent_engine import (
    _cycle_maybe_buffer_fire,
    _cycle_dispatch_survivors,
)


def _now():
    return datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)


# ═══════════════════════════════════════════════════════════════════════════
#  1. Preamble site (_cycle_dispatch_preamble_entry, via the real
#     _cycle_run_preamble entry point) — resolved from the REAL agent,
#     never the `_PreambleAlertAgentView` shim.
# ═══════════════════════════════════════════════════════════════════════════

class _PreambleAgent:
    """Minimal Agent-row stand-in, mirrors test_agent_preamble_execution.py's
    own `_PreambleAgent`, but with a REAL broker action + `trade_mode` so
    `_agent_execution_mode_tag()` resolves to something other than ''."""

    def __init__(self, id=1, slug="pa", name="Preamble Agent", preamble=None,
                 preamble_fired_at=None, kind="cycle", cooldown_minutes=30,
                 preamble_alert_last_fired_at=None, trade_mode="paper"):
        self.id = id
        self.slug = slug
        self.name = name
        self.preamble = preamble or []
        self.preamble_fired_at = preamble_fired_at
        self.preamble_alert_last_fired_at = preamble_alert_last_fired_at
        self.kind = kind
        self.events = []
        # A real broker-hitting action — `_agent_execution_mode_tag()`
        # scans THIS list (never the `_PreambleAlertAgentView` shim's
        # forced-empty `.actions`) to pick the `_resolve_mode()` probe
        # action type.
        self.actions = [{"type": "close_position", "params": {}}]
        self.tier = "medium"
        self.topic = "general"
        self.cooldown_minutes = cooldown_minutes
        self.trade_mode = trade_mode


def _always_succeeds_session_factory():
    """Every claim UPDATE succeeds — mirrors
    test_agent_preamble_execution.py's own helper of the same name."""
    session = AsyncMock()
    res = MagicMock()
    res.rowcount = 1
    session.execute = AsyncMock(return_value=res)
    session.commit = AsyncMock()
    cm = AsyncMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return cm


class TestPreambleSiteModeTagWiring:
    @pytest.mark.asyncio
    async def test_dev_shadow_preamble_alert_dispatches_with_shadow_mode_tag(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool",
            lambda key, default=False: True if key == "execution.shadow_mode" else default,
        )
        agent = _PreambleAgent(preamble=[
            {"type": "alert", "events": [{"channel": "telegram", "enabled": True}]},
        ])

        with (
            patch.object(agent_engine, "dispatch", new=AsyncMock()) as dispatch_mock,
            patch.object(agent_engine, "async_session", side_effect=_always_succeeds_session_factory),
        ):
            await agent_engine._cycle_run_preamble(
                agent, {}, _now(), sim_mode=False, alert_state={},
            )

        dispatch_mock.assert_awaited_once()
        assert dispatch_mock.await_args.kwargs.get("mode_tag") == "[SHADOW]"

    @pytest.mark.asyncio
    async def test_prod_halt_preamble_alert_dispatches_with_halt_mode_tag(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=True),
        )
        agent = _PreambleAgent(preamble=[
            {"type": "alert", "events": [{"channel": "telegram", "enabled": True}]},
        ], trade_mode="live")

        with (
            patch.object(agent_engine, "dispatch", new=AsyncMock()) as dispatch_mock,
            patch.object(agent_engine, "async_session", side_effect=_always_succeeds_session_factory),
        ):
            await agent_engine._cycle_run_preamble(
                agent, {}, _now(), sim_mode=False, alert_state={},
            )

        dispatch_mock.assert_awaited_once()
        assert dispatch_mock.await_args.kwargs.get("mode_tag") == "[HALT]"

    @pytest.mark.asyncio
    async def test_mode_tag_is_resolved_from_the_real_agent_not_the_shim(self, monkeypatch):
        """Regression lock for the exact bug a naive `shim`-based call
        would reintroduce: `_PreambleAlertAgentView` forces
        `shim.actions = []`, which would make
        `_agent_execution_mode_tag()`'s own `BROKER_ACTIONS` scan find
        nothing and resolve to 'noop' -> '' regardless of the real
        agent's trade_mode/branch/halt state. Proven by asserting the
        tag is NON-EMPTY even though the dispatched `shim` (the first
        positional arg `dispatch()` receives) genuinely has
        `actions == []`."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool", lambda key, default=False: default)
        agent = _PreambleAgent(preamble=[
            {"type": "alert", "events": [{"channel": "telegram", "enabled": True}]},
        ])

        with (
            patch.object(agent_engine, "dispatch", new=AsyncMock()) as dispatch_mock,
            patch.object(agent_engine, "async_session", side_effect=_always_succeeds_session_factory),
        ):
            await agent_engine._cycle_run_preamble(
                agent, {}, _now(), sim_mode=False, alert_state={},
            )

        dispatch_mock.assert_awaited_once()
        dispatched_shim = dispatch_mock.await_args.args[0]
        assert dispatched_shim.actions == [], "sanity check: the shim really does force actions=[]"
        assert dispatch_mock.await_args.kwargs.get("mode_tag") == "[PAPER]", (
            "mode_tag must reflect the REAL agent's resolved mode (dev default -> paper), "
            "not the shim's forced-empty actions list resolving to noop/''"
        )

    @pytest.mark.asyncio
    async def test_sim_mode_preamble_alert_dispatches_with_sim_mode_tag(self, monkeypatch):
        """sim_mode short-circuits `_resolve_mode()` before branch/halt
        are even consulted — the tag must still resolve to [SIM], not
        be left blank just because mode_tag is now always passed."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        agent = _PreambleAgent(preamble=[
            {"type": "alert", "events": [{"channel": "telegram", "enabled": True}]},
        ])

        with (
            patch.object(agent_engine, "dispatch", new=AsyncMock()) as dispatch_mock,
            patch.object(agent_engine, "async_session", side_effect=_always_succeeds_session_factory),
        ):
            await agent_engine._cycle_run_preamble(
                agent, {}, _now(), sim_mode=True, alert_state={},
            )

        dispatch_mock.assert_awaited_once()
        assert dispatch_mock.await_args.kwargs.get("mode_tag") == "[SIM]"


# ═══════════════════════════════════════════════════════════════════════════
#  2. Survivor site (_ae_dispatch_survivor_entry, via the real
#     _cycle_maybe_buffer_fire -> _cycle_dispatch_survivors pipeline).
#     Mirrors test_agent_action_fanout.py's own `_run_tick` driver.
# ═══════════════════════════════════════════════════════════════════════════

class _Agent:
    """Mirrors test_agent_action_fanout.py's own `_Agent` stand-in, with
    a real broker action by default and an `events`/`has_explicit_alert`
    pair so the survivor path is exercised exactly like a real saved
    agent."""

    def __init__(self, id=1, slug="test-agent", name=None, tier="medium",
                 topic="general", actions=None, cooldown_minutes=0,
                 fire_at_time=None, status="active", trigger_count=0,
                 trade_mode="paper", events=None, has_explicit_alert=False):
        self.id = id
        self.slug = slug
        self.name = name or slug
        self.tier = tier
        self.topic = topic
        self.actions = actions if actions is not None else [{"type": "close_position", "params": {}}]
        self.cooldown_minutes = cooldown_minutes
        self.fire_at_time = fire_at_time
        self.status = status
        self.trigger_count = trigger_count
        self.trade_mode = trade_mode
        self.events = events if events is not None else [{"channel": "telegram", "enabled": True}]
        self.has_explicit_alert = has_explicit_alert


def _match(value=-60000.0, threshold=-50000.0):
    return {
        "metric": "pnl", "scope": "positions.total", "op": "<=",
        "value": value, "threshold": threshold,
        "row": {"account": "TOTAL"},
    }


async def _run_tick_capture_dispatch(agent, matches, *, context=None, sim_mode=False, replay_mode=False):
    """Drive the REAL dispatch gate: _cycle_maybe_buffer_fire ->
    _cycle_dispatch_survivors, with execute()/_v2_send_rich_alert mocked
    at the agent_engine boundary (mirrors test_agent_action_fanout.py's
    own `_run_tick`), but `dispatch` is captured (not a bare AsyncMock)
    so its `mode_tag` kwarg can be inspected."""
    pending: list = []
    fired = _cycle_maybe_buffer_fire(
        agent, matches, now=_now(),
        bypass_suppression=True, bypass_schedule=True,
        sim_mode=sim_mode, alert_state={}, cfg={'cooldown_min': 30},
        broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
        replay_mode=replay_mode,
    )
    ctx = dict(context or {})
    dispatch_mock = AsyncMock()
    with (
        patch.object(agent_engine, "execute", new=AsyncMock()),
        patch.object(agent_engine, "_v2_send_rich_alert", new=AsyncMock(return_value=False)),
        patch.object(agent_engine, "dispatch", new=dispatch_mock),
    ):
        if pending:
            await _cycle_dispatch_survivors(pending, _now(), ctx, None)
    return dispatch_mock, fired


@pytest.fixture(autouse=True)
def _clear_latch():
    agent_engine._V2_LATCH.clear()
    yield
    agent_engine._V2_LATCH.clear()


class TestSurvivorSiteModeTagWiring:
    @pytest.mark.asyncio
    async def test_dev_shadow_survivor_dispatches_with_shadow_mode_tag(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool",
            lambda key, default=False: True if key == "execution.shadow_mode" else default,
        )
        agent = _Agent()
        dispatch_mock, fired = await _run_tick_capture_dispatch(agent, [_match()])
        assert fired
        dispatch_mock.assert_awaited_once()
        assert dispatch_mock.await_args.kwargs.get("mode_tag") == "[SHADOW]"

    @pytest.mark.asyncio
    async def test_prod_halt_survivor_dispatches_with_halt_mode_tag(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=True),
        )
        agent = _Agent(trade_mode="live")
        dispatch_mock, fired = await _run_tick_capture_dispatch(agent, [_match()])
        assert fired
        dispatch_mock.assert_awaited_once()
        assert dispatch_mock.await_args.kwargs.get("mode_tag") == "[HALT]"

    @pytest.mark.asyncio
    async def test_sim_mode_survivor_dispatches_with_sim_mode_tag(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        agent = _Agent(trade_mode="live")
        dispatch_mock, fired = await _run_tick_capture_dispatch(agent, [_match()], sim_mode=True)
        assert fired
        dispatch_mock.assert_awaited_once()
        assert dispatch_mock.await_args.kwargs.get("mode_tag") == "[SIM]"

    @pytest.mark.asyncio
    async def test_alert_only_agent_with_no_broker_action_gets_blank_mode_tag(self, monkeypatch):
        """An alert-only agent (no broker action at all) resolves to
        'noop' -> '' -- matching the rich-alert path's own existing
        behaviour (see test_rich_alert_mode_tag_resolved.py's
        `test_dev_no_broker_actions_tags_noop_as_blank`). This is a
        deliberate, documented no-change, not an oversight."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool",
            lambda key, default=False: True if key == "execution.shadow_mode" else default,
        )
        agent = _Agent(actions=[{"type": "log", "params": {}}])
        dispatch_mock, fired = await _run_tick_capture_dispatch(agent, [_match()])
        assert fired
        dispatch_mock.assert_awaited_once()
        assert dispatch_mock.await_args.kwargs.get("mode_tag") == ""

    @pytest.mark.asyncio
    async def test_mode_tag_not_computed_on_rich_alert_nothing_to_report_path(self, monkeypatch):
        """Performance guard — `_agent_execution_mode_tag()` must NOT be
        called at all (no wasted fresh prod halt-flag DB read) when
        `_v2_send_rich_alert` reports `RICH_ALERT_NOTHING_TO_REPORT` and
        there is genuinely nothing to dispatch."""
        from backend.api.algo.agent_engine import RICH_ALERT_NOTHING_TO_REPORT

        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _Agent(trade_mode="live")

        pending: list = []
        fired = _cycle_maybe_buffer_fire(
            agent, [_match()], now=_now(),
            bypass_suppression=True, bypass_schedule=True,
            sim_mode=False, alert_state={}, cfg={'cooldown_min': 30},
            broadcast_fn=None, debounce_min=0, pending_dispatches=pending,
        )
        assert fired
        with (
            patch.object(agent_engine, "execute", new=AsyncMock()),
            patch.object(agent_engine, "_v2_send_rich_alert",
                         new=AsyncMock(return_value=RICH_ALERT_NOTHING_TO_REPORT)),
            patch.object(agent_engine, "dispatch", new=AsyncMock()) as dispatch_mock,
        ):
            await _cycle_dispatch_survivors(pending, _now(), {}, None)

        dispatch_mock.assert_not_awaited()
        fresh.assert_not_awaited()


# ═══════════════════════════════════════════════════════════════════════════
#  3. Audit-trail proof (item 1 of the sprint brief) — `tag` genuinely
#     reaches the real, persisted `audit_log.summary` field, end to end.
#     Drives `execute()` for real (never mocking write_audit_event
#     itself), patches only the DB session boundary (`async_session`)
#     and the mode handler the resolved mode actually calls
#     (`actions_paper._paper_trade`), and lets the REAL
#     `write_audit_event()` -> `_write_audit()` -> `AuditLog(...)`
#     construction run.
# ═══════════════════════════════════════════════════════════════════════════

class TestAuditTrailTagReachesRealAuditLogSummary:
    @pytest.mark.asyncio
    async def test_paper_action_tag_reaches_the_real_persisted_audit_log_summary(self, monkeypatch):
        from backend.api.algo import actions as actions_mod
        from contextlib import asynccontextmanager

        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool", lambda key, default=False: default)

        captured: dict = {}

        class _FakeSession:
            def add(self, row):
                captured["row"] = row

            async def commit(self):
                pass

        @asynccontextmanager
        async def _fake_async_session():
            yield _FakeSession()

        agent = SimpleNamespace(
            id=5, slug="paper-test-agent", name="Paper Test Agent", kind="cycle",
        )
        # nse_open/mcx_open: `_exchange_gate_passes`'s Phase-23 per-order
        # exchange-open gate needs real segment flags (never derivable
        # from a hand-built test context) — see that function's own
        # 2026-11-27 fail-closed comment. Not relevant to what THIS test
        # proves (the audit tag), so set both open to clear the gate.
        context = {"sim_mode": False, "replay_mode": False, "nse_open": True, "mcx_open": True}

        with (
            patch("backend.api.database.async_session", new=_fake_async_session),
            # `_al_dispatch_by_mode` lazy-imports `_paper_trade` fresh
            # from `actions_paper` on every call — patching `actions.
            # _paper_trade` (a module-level attribute `execute()` never
            # reads) would silently let the REAL paper writer run.
            patch("backend.api.algo.actions_paper._paper_trade", new=AsyncMock()),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await actions_mod.execute(
                agent, [{"type": "close_position", "params": {"symbol": "NIFTY", "account": "ZG0790"}}],
                context,
            )
            # write_audit_event() is fire-and-forget (asyncio.create_task) —
            # await every task this call scheduled so the real _write_audit()
            # coroutine actually runs before we inspect the result.
            import asyncio as _asyncio
            _current = _asyncio.current_task()
            pending = [t for t in _asyncio.all_tasks() if t is not _current and not t.done()]
            if pending:
                await _asyncio.gather(*pending)

        assert "row" in captured, "write_audit_event's real _write_audit() never constructed an AuditLog row"
        row = captured["row"]
        from backend.api.models import AuditLog
        assert isinstance(row, AuditLog)
        assert row.summary is not None
        assert row.summary.startswith("[PAPER]"), (
            f"the real persisted audit_log.summary must start with the resolved "
            f"mode tag: {row.summary!r}"
        )
        assert row.category == "agent.action"
        assert row.action == "AGENT_CLOSE_POSITION"

    @pytest.mark.asyncio
    async def test_sim_action_never_writes_an_audit_row_at_all(self, monkeypatch):
        """Regression — sim_mode stays skipped (unchanged pre-existing
        behaviour): `_log_action_success` never calls `write_audit_event`
        at all when `sim_mode=True`."""
        from backend.api.algo import actions as actions_mod
        from contextlib import asynccontextmanager

        captured: dict = {}

        class _FakeSession:
            def add(self, row):
                captured["row"] = row

            async def commit(self):
                pass

        @asynccontextmanager
        async def _fake_async_session():
            yield _FakeSession()

        agent = SimpleNamespace(
            id=5, slug="sim-test-agent", name="Sim Test Agent", kind="cycle",
        )
        context = {"sim_mode": True, "replay_mode": False}

        with (
            patch("backend.api.database.async_session", new=_fake_async_session),
            # Same lazy-import note as the paper test above — the real
            # source module is `actions_sim`, not `actions`.
            patch("backend.api.algo.actions_sim._sim_paper_trade", new=AsyncMock()),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await actions_mod.execute(
                agent, [{"type": "close_position", "params": {"symbol": "NIFTY", "account": "ZG0790"}}],
                context,
            )
            import asyncio as _asyncio
            _current = _asyncio.current_task()
            pending = [t for t in _asyncio.all_tasks() if t is not _current and not t.done()]
            if pending:
                await _asyncio.gather(*pending)

        assert "row" not in captured, "a sim-mode action must never write a real audit_log row"

    @pytest.mark.asyncio
    async def test_replay_action_currently_still_writes_an_audit_row(self, monkeypatch):
        """Documents the OPEN QUESTION the sprint brief asked us to
        investigate, resolved as: LEAVE AS-IS. `execute()`'s own
        `sim_mode = bool(context.get("sim_mode"))` is the TOP-LEVEL
        simulator-engine flag, never derived from `mode == "replay"` --
        so a genuine replay run (context carries `replay_mode=True`,
        `sim_mode=False`) reaches `_log_action_success`/
        `_al_action_failed_audit` with `sim_mode=False` and is NOT
        skipped. See this file's module docstring / the sprint report
        for the full reasoning (paper and shadow modes -- which are
        equally "isolated, no real broker/position touched" -- are ALSO
        not audit-skipped today, so singling out replay for a new skip
        would be an inconsistent, unasked-for special case)."""
        from backend.api.algo import actions as actions_mod
        from contextlib import asynccontextmanager

        captured: dict = {}

        class _FakeSession:
            def add(self, row):
                captured["row"] = row

            async def commit(self):
                pass

        @asynccontextmanager
        async def _fake_async_session():
            yield _FakeSession()

        agent = SimpleNamespace(
            id=5, slug="replay-test-agent", name="Replay Test Agent", kind="cycle",
        )
        context = {"sim_mode": False, "replay_mode": True}

        with (
            patch("backend.api.database.async_session", new=_fake_async_session),
            # Same lazy-import note as the paper/sim tests above.
            patch("backend.api.algo.actions_sim._replay_paper_trade", new=AsyncMock()),
            patch("backend.api.algo.events.log_event", new=AsyncMock()),
        ):
            await actions_mod.execute(
                agent, [{"type": "close_position", "params": {"symbol": "NIFTY", "account": "ZG0790"}}],
                context,
            )
            import asyncio as _asyncio
            _current = _asyncio.current_task()
            pending = [t for t in _asyncio.all_tasks() if t is not _current and not t.done()]
            if pending:
                await _asyncio.gather(*pending)

        assert "row" in captured, (
            "a replay-mode action currently DOES write a real audit_log row "
            "(tagged [REPLAY]) -- this is the documented, deliberately "
            "unchanged behaviour, not a bug this sprint fixes"
        )
        from backend.api.models import AuditLog
        row = captured["row"]
        assert isinstance(row, AuditLog)
        assert row.summary.startswith("[REPLAY]")
