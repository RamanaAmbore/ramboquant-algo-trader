"""
Regression tests for the 2026-10-31 alert mode-labeling fix (operator:
"the alerts should show paper and simulation mode explicitly in alert
notification. wire it ... this functionality should be in the base
code for all alerts").

Root cause: mode labeling was scattered and incomplete.
  - `_v2_send_rich_alert` blanked its own mode_tag entirely during sim
    mode (`'' if sim_mode else _agent_execution_mode_tag(agent)`) and
    never considered replay_mode at all, so a sim/replay alert that
    reached a channel read identically to a real live breach.
  - `send_summary()`/`_render_summary` hardcoded `sim_mode=False,
    mode_tag=""` unconditionally, so a summary fired via the
    `send_summary` DSL action inside a sim/replay cycle carried no tag.
  - `dispatch_payload()` (the one shared base dispatcher every alert
    type funnels through) required each caller to pre-compute the
    full bracket tag itself, instead of deriving it from the
    fundamental sim_mode/replay_mode flags every caller already has.

Fix: `dispatch_payload()` now derives `[SIM]`/`[REPLAY]` (word prefix,
bracket tag, and warning banner) itself from `sim_mode`/`replay_mode`
whenever the caller doesn't pass a more specific `mode_tag` (e.g. the
per-agent PAPER check, which needs the agent object dispatch_payload
doesn't have). Live mode (both flags False, no explicit mode_tag)
resolves to '' everywhere -- no pill, no prefix, no banner, matching
the operator's explicit "for live, pill is not required, as it is
assumed to be default."

Sprint 16 amendment — `TestAgentExecutionModeTagPrecedence` below was
rewritten: `_agent_execution_mode_tag` no longer re-derives its own
independent precedence table (which had gone stale relative to
`actions._resolve_mode()` — the function that actually decides how the
SAME agent's action gets dispatched). It now delegates to
`_resolve_mode()` directly and is `async` (it does a fresh,
`get_bool_fresh()`-backed halt-switch read on prod, mirroring
`actions.execute()`'s own read-through, since the rich alert fires
BEFORE `execute()` ever populates `context["halt_live_trading"]` for
that cycle). See `backend/tests/test_rich_alert_mode_tag_resolved.py`
for the dedicated per-branch coverage (sim/replay/shadow/halt/paper/
live/noop) and the halt-freshness proof; this file keeps only the
pre-existing regression cases, updated to the new, correct behaviour.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.shared.helpers.alert_utils import dispatch_payload
from backend.api.algo.agent_engine import _agent_execution_mode_tag


def _base_kwargs(**overrides):
    kwargs = dict(
        msg_type="alert", ist_display="2026-10-31 12:00 IST / 02:30 EDT",
        tg_table="body", email_table_html="<p>body</p>",
        subject_detail="Test Agent",
    )
    kwargs.update(overrides)
    return kwargs


class TestDispatchPayloadLiveModeIsSilent:
    def test_live_mode_has_no_prefix_no_tag_no_banner(self):
        p = dispatch_payload(**_base_kwargs())
        assert "SIMULATOR" not in p["telegram_msg"]
        assert "REPLAY" not in p["telegram_msg"]
        assert "[SIM]" not in p["telegram_msg"]
        assert "[REPLAY]" not in p["telegram_msg"]
        assert "RUN —" not in p["telegram_msg"]


class TestDispatchPayloadSimMode:
    def test_sim_mode_tags_telegram_and_title(self):
        p = dispatch_payload(**_base_kwargs(sim_mode=True))
        assert "[SIM]" in p["telegram_msg"]
        assert "SIMULATOR RUN" in p["telegram_msg"]
        assert "SIMULATOR" in p["title"]

    def test_sim_mode_tags_email_subject_and_banner(self):
        p = dispatch_payload(**_base_kwargs(sim_mode=True))
        assert "SIMULATOR" in p["email_subject"]
        assert "SIMULATOR RUN" in p["email_html"]


class TestDispatchPayloadReplayMode:
    def test_replay_mode_tags_telegram_and_title(self):
        p = dispatch_payload(**_base_kwargs(replay_mode=True))
        assert "[REPLAY]" in p["telegram_msg"]
        assert "REPLAY RUN" in p["telegram_msg"]
        assert "REPLAY" in p["title"]
        # Must never also claim SIMULATOR -- the two modes are mutually
        # exclusive within one cycle run.
        assert "SIMULATOR" not in p["telegram_msg"]
        assert "SIMULATOR" not in p["title"]

    def test_replay_mode_tags_email_subject_and_banner(self):
        p = dispatch_payload(**_base_kwargs(replay_mode=True))
        assert "REPLAY" in p["email_subject"]
        assert "REPLAY RUN" in p["email_html"]

    def test_replay_wins_over_sim_if_both_somehow_set(self):
        """Not a real reachable state (one cycle is either sim or
        replay, never both), but replay should win deterministically
        rather than producing a mixed/undefined tag."""
        p = dispatch_payload(**_base_kwargs(sim_mode=True, replay_mode=True))
        assert "[REPLAY]" in p["telegram_msg"]
        assert "[SIM]" not in p["telegram_msg"]


class TestDispatchPayloadExplicitModeTagWins:
    def test_caller_supplied_mode_tag_is_never_overridden(self):
        """The per-agent PAPER tag (computed by _agent_execution_mode_tag,
        which dispatch_payload has no way to derive itself -- it needs
        the agent object) must survive even though sim_mode/replay_mode
        are both False."""
        p = dispatch_payload(**_base_kwargs(mode_tag="[PAPER]"))
        assert "[PAPER]" in p["telegram_msg"]
        # No SIMULATOR/REPLAY word-prefix machinery kicks in just
        # because an explicit tag was given -- that's sim/replay-only.
        assert "SIMULATOR" not in p["telegram_msg"]
        assert "REPLAY RUN" not in p["telegram_msg"]


class TestAgentExecutionModeTagPrecedence:
    """_agent_execution_mode_tag: Sprint 16 rewrite — delegates to the
    real `actions._resolve_mode()` instead of re-deriving its own,
    now-stale precedence table. See that module's test file
    (test_rich_alert_mode_tag_resolved.py) for the dedicated coverage
    proving the tag equals `_resolve_mode()`'s own output branch-for-
    branch (sim/replay/shadow/halt/paper/live/noop) and for the halt-
    freshness fix. This class keeps only the regression cases that
    predate Sprint 16, rewritten for the new (correct) behaviour."""

    def _agent(self, actions=None, trade_mode="paper"):
        a = SimpleNamespace()
        a.actions = actions or [{"type": "place_order", "params": {}}]
        a.trade_mode = trade_mode
        return a

    @pytest.mark.asyncio
    async def test_replay_mode_wins_even_with_no_broker_actions(self):
        agent = self._agent(actions=[])
        assert await _agent_execution_mode_tag(agent, replay_mode=True) == "[REPLAY]"

    @pytest.mark.asyncio
    async def test_sim_mode_wins_even_with_no_broker_actions(self):
        agent = self._agent(actions=[])
        assert await _agent_execution_mode_tag(agent, sim_mode=True) == "[SIM]"

    @pytest.mark.asyncio
    async def test_sim_wins_over_replay_when_both_set(self):
        """Sprint 16 correction: pre-Sprint-16 this function had its OWN
        precedence (`replay > sim`), independent of `_resolve_mode()`.
        `_resolve_mode()`'s real, documented precedence is `sim > replay`
        (its own docstring: "sim > replay > ..." — it checks
        `context["sim_mode"]` before `context["replay_mode"]`). Both
        flags set is "not a real reachable state (one cycle is either
        sim or replay, never both)" per this file's own prior comment,
        but now that this function fully delegates, the tag must agree
        with whatever `_resolve_mode()` would ACTUALLY dispatch to —
        sim's paper-trade writer, not replay's — so the tag flips to
        match. This is exactly the kind of tag/dispatch drift this
        sprint exists to eliminate, even for a practically-unreachable
        edge case."""
        agent = self._agent()
        assert await _agent_execution_mode_tag(agent, sim_mode=True, replay_mode=True) == "[SIM]"

    @pytest.mark.asyncio
    async def test_live_mode_on_dev_branch_tags_paper(self, monkeypatch):
        """Sprint 16 correction: a dev-branch broker-hitting agent is no
        longer silently blanked to '' — `_resolve_mode()` has always
        resolved dev's default (shadow_mode off, no force_paper) to
        "paper", and this function must now report that honestly
        instead of hiding it. (Pre-Sprint-16 this test asserted the OLD,
        now-stale "dev is always silent" behaviour — see git history.)"""
        monkeypatch.setattr(
            "backend.shared.helpers.utils.is_prod_branch", lambda: False,
        )
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool",
            lambda key, default=False: default,
        )
        agent = self._agent()
        assert await _agent_execution_mode_tag(agent) == "[PAPER]"

    @pytest.mark.asyncio
    async def test_dev_shadow_mode_on_tags_shadow(self, monkeypatch):
        """NEW in Sprint 16 — dev's `execution.shadow_mode` toggle now
        shows [SHADOW], where it used to be silently blanked to ''."""
        monkeypatch.setattr(
            "backend.shared.helpers.utils.is_prod_branch", lambda: False,
        )
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool",
            lambda key, default=False: True if key == "execution.shadow_mode" else default,
        )
        agent = self._agent()
        assert await _agent_execution_mode_tag(agent) == "[SHADOW]"

    @pytest.mark.asyncio
    async def test_live_mode_prod_trade_mode_live_is_silent(self, monkeypatch):
        """Sprint 16 correction: prod no longer reads
        `execution.paper_trading_mode` at all (`_resolve_mode()` retired
        that read in Sprint 6) — the per-agent `trade_mode` decides, and
        halt is off, so a `trade_mode='live'` agent is silent (reports
        the real live outcome, not a paper substitute)."""
        monkeypatch.setattr(
            "backend.shared.helpers.utils.is_prod_branch", lambda: True,
        )
        from unittest.mock import AsyncMock
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool_fresh",
            AsyncMock(return_value=False),
        )
        agent = self._agent(trade_mode="live")
        assert await _agent_execution_mode_tag(agent) == ""

    @pytest.mark.asyncio
    async def test_live_mode_prod_halt_on_tags_halt(self, monkeypatch):
        """Sprint 16 correction + the halt-freshness fix: the OLD prod
        branch of this function never considered the kill switch at
        all. A halted prod agent must now show [HALT], read FRESH (via
        `get_bool_fresh`), never a stale/absent context value."""
        monkeypatch.setattr(
            "backend.shared.helpers.utils.is_prod_branch", lambda: True,
        )
        from unittest.mock import AsyncMock
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool_fresh", fresh,
        )
        agent = self._agent(trade_mode="live")
        assert await _agent_execution_mode_tag(agent) == "[HALT]"
        fresh.assert_awaited_once_with("execution.halt_live_trading", False)

    @pytest.mark.asyncio
    async def test_live_mode_prod_trade_mode_not_live_is_halt(self, monkeypatch):
        """Sprint 16 correction: prod's ONLY two outcomes are now 'live'
        (trade_mode == 'live', halt off) and 'halt' (everything else) —
        there is no more prod paper destination at all."""
        monkeypatch.setattr(
            "backend.shared.helpers.utils.is_prod_branch", lambda: True,
        )
        from unittest.mock import AsyncMock
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool_fresh",
            AsyncMock(return_value=False),
        )
        agent = self._agent(trade_mode="paper")
        assert await _agent_execution_mode_tag(agent) == "[HALT]"

    @pytest.mark.asyncio
    async def test_alert_only_agent_never_gets_a_broker_mode_tag(self, monkeypatch):
        """An agent with no broker action would never place a fake
        order in any mode, so `_resolve_mode()` returns 'noop' for it
        regardless of branch/halt/shadow/paper state — it must never
        claim [PAPER]/[SHADOW]/[HALT]."""
        monkeypatch.setattr(
            "backend.shared.helpers.utils.is_prod_branch", lambda: True,
        )
        from unittest.mock import AsyncMock
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool_fresh",
            AsyncMock(return_value=True),
        )
        agent = self._agent(actions=[{"type": "log", "params": {}}], trade_mode="live")
        assert await _agent_execution_mode_tag(agent) == ""
