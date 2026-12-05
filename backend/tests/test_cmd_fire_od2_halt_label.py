"""Sprint 6 (D1, OD-2) — `agents.py:_cmd_fire_mode_label` / `_cmd_fire`.

Test Fire (`agent fire <slug>`) always sets `ctx["force_paper"] = True`
so a stray fire can never hit the real broker. Before this sprint the
reported label was a hardcoded `"(paper)"` string regardless of what
actually happened. `_cmd_fire_mode_label` now reads the REAL
`_resolve_mode()` outcome:
  - dev: always "paper" (force_paper is irrelevant there — dev's own
    `_resolve_mode()` branch returns 'paper' unconditionally for a
    broker action, before force_paper is ever consulted).
  - prod: "halt — Test Fire executes on dev only" whenever
    `_resolve_mode()` resolves to 'halt' (the overwhelmingly common
    case, since `force_paper=True` is itself one of the reasons it
    resolves to halt) — or the bare resolved string for any other
    outcome (defensive; in practice `_resolve_mode()` can only return
    'live' or 'halt' on prod per Sprint 6's own two-outcome design, and
    force_paper=True makes 'live' structurally unreachable here).

Covers:
  - `_cmd_fire_mode_label` — dev/prod × halt/force_paper/trade_mode
    branches, directly, with no DB/background mocking.
  - `_cmd_fire` end-to-end — the full `InterpretResponse.output` string
    on dev (still "(paper)") and on prod (the new OD-2 text), with the
    real `_resolve_mode()` reached (not stubbed), only the DB/background
    fetch layer mocked.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# 1. _cmd_fire_mode_label — direct unit coverage
# ---------------------------------------------------------------------------

class TestCmdFireModeLabel:
    async def test_dev_always_reports_paper_regardless_of_force_paper(self):
        from backend.api.routes.agents import _cmd_fire_mode_label

        agent = MagicMock()
        agent.trade_mode = "live"

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False):
            label = await _cmd_fire_mode_label(agent, {"force_paper": True})

        assert label == "paper"

    async def test_prod_reports_the_od2_halt_text(self):
        from backend.api.routes.agents import _cmd_fire_mode_label

        agent = MagicMock()
        agent.trade_mode = "live"

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)):
            label = await _cmd_fire_mode_label(agent, {"force_paper": True})

        assert label == "halt — Test Fire executes on dev only"

    async def test_prod_reports_halt_text_even_when_halt_switch_also_on(self):
        from backend.api.routes.agents import _cmd_fire_mode_label

        agent = MagicMock()
        agent.trade_mode = "live"

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=True)):
            label = await _cmd_fire_mode_label(agent, {"force_paper": True})

        assert label == "halt — Test Fire executes on dev only"

    async def test_prod_reads_halt_fresh_not_cached(self):
        """Confirms the read-through call — a Test Fire's reported label
        must reflect a kill switch flipped on a sibling worker process,
        not a stale per-process cache."""
        from backend.api.routes.agents import _cmd_fire_mode_label

        agent = MagicMock()
        agent.trade_mode = "live"
        fresh_mock = AsyncMock(return_value=True)

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh", fresh_mock):
            await _cmd_fire_mode_label(agent, {"force_paper": True})

        fresh_mock.assert_awaited_once_with("execution.halt_live_trading", False)

    async def test_prod_without_force_paper_live_trade_mode_reports_live(self):
        """Defensive branch — if a caller somehow invoked this helper
        without `force_paper` set (never the real `_cmd_fire` path,
        which always sets it True), a live-promoted agent with halt off
        reports the bare 'live' string, not the halt text."""
        from backend.api.routes.agents import _cmd_fire_mode_label

        agent = MagicMock()
        agent.trade_mode = "live"

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=False)):
            label = await _cmd_fire_mode_label(agent, {})

        assert label == "live"


# ---------------------------------------------------------------------------
# 2. _cmd_fire end-to-end — real _resolve_mode, mocked DB/background layer
# ---------------------------------------------------------------------------

class _FakeAgentRow:
    def __init__(self, id=1, slug="test-agent", trade_mode="live"):
        self.id = id
        self.slug = slug
        self.trade_mode = trade_mode


class _FakeEventRow:
    def __init__(self, event_type="action_halted", detail="Action: place_order"):
        self.event_type = event_type
        self.detail = detail


def _fake_session_cm(scalar_result):
    """One `async with async_session() as session:` returning a session
    whose `.execute(...)` result's `.scalar_one_or_none()` returns
    `scalar_result`."""
    session = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none = MagicMock(return_value=scalar_result)
    session.execute = AsyncMock(return_value=result)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=cm)


class TestCmdFireEndToEnd:
    async def _run_fire(self, agent_row, event_row, *, is_prod, halt_fresh):
        from backend.api.routes.agents import AgentController

        controller = AgentController.__new__(AgentController)

        # Two separate `async with async_session() as session:` blocks in
        # _cmd_fire: the first resolves the Agent row, the second reads
        # the latest AgentEvent. A single mocked factory serving the
        # right row for each `select()` call, keyed by call order.
        call_state = {"n": 0}

        def _session_factory():
            call_state["n"] += 1
            scalar = agent_row if call_state["n"] == 1 else event_row
            session = MagicMock()
            result = MagicMock()
            result.scalar_one_or_none = MagicMock(return_value=scalar)
            session.execute = AsyncMock(return_value=result)
            cm = MagicMock()
            cm.__aenter__ = AsyncMock(return_value=session)
            cm.__aexit__ = AsyncMock(return_value=False)
            return cm

        with patch("backend.api.routes.agents.async_session", _session_factory), \
             patch("backend.api.background._fetch_holdings_direct",
                   return_value=(MagicMock(), MagicMock())), \
             patch("backend.api.background._fetch_positions_direct",
                   return_value=(MagicMock(), MagicMock())), \
             patch("backend.api.background._fetch_margins_direct",
                   return_value=MagicMock()), \
             patch("backend.shared.helpers.summarise.summarise_holdings",
                   return_value=MagicMock()), \
             patch("backend.shared.helpers.summarise.summarise_positions",
                   return_value=MagicMock()), \
             patch("backend.api.algo.agent_engine.run_cycle", new=AsyncMock()), \
             patch("backend.shared.helpers.utils.is_prod_branch", return_value=is_prod), \
             patch("backend.shared.helpers.settings.get_bool_fresh",
                   new=AsyncMock(return_value=halt_fresh)):
            return await controller._cmd_fire(agent_row.slug)

    async def test_dev_output_says_paper(self):
        agent_row = _FakeAgentRow(trade_mode="live")
        event_row = _FakeEventRow(event_type="action_success", detail="Action: place_order")

        resp = await self._run_fire(agent_row, event_row, is_prod=False, halt_fresh=False)

        assert resp.success is not False
        assert "(paper)" in resp.output
        assert "event=action_success" in resp.output

    async def test_prod_output_says_halt_test_fire_executes_on_dev_only(self):
        agent_row = _FakeAgentRow(trade_mode="live")
        event_row = _FakeEventRow(event_type="action_halted", detail="Action: place_order")

        resp = await self._run_fire(agent_row, event_row, is_prod=True, halt_fresh=False)

        assert "(halt — Test Fire executes on dev only)" in resp.output
        assert "event=action_halted" in resp.output

    async def test_agent_not_found_returns_failure_before_any_fetch(self):
        from backend.api.routes.agents import AgentController

        controller = AgentController.__new__(AgentController)
        session_factory = _fake_session_cm(None)

        with patch("backend.api.routes.agents.async_session", session_factory):
            resp = await controller._cmd_fire("does-not-exist")

        assert resp.success is False
        assert "not found" in resp.output
