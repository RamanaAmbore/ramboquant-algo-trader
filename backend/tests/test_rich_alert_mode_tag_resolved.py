"""
Sprint 16 — a rich alert's `[PAPER]`/`[SHADOW]`/`[HALT]`/`[SIM]`/
`[REPLAY]` mode tag must come from the SAME `actions._resolve_mode()`
function that actually decides how the agent's action gets dispatched,
never from a separate, independently-derived precedence table.

`_agent_execution_mode_tag()` (agent_engine.py) now delegates directly
to `_resolve_mode()` and maps its return value to the display bracket.
Every test in `TestAgentExecutionModeTagMatchesResolveMode` proves the
tag EQUALS the real `_resolve_mode()` output for the identical inputs
-- never a hand-written parallel expectation that could silently drift
from the real function again.

The one real wrinkle this sprint had to resolve: `_resolve_mode()`
reads `context["halt_live_trading"]`, which is normally populated by
`actions.execute()`'s own fresh `get_bool_fresh()` read -- but that
read happens LATER in the pipeline than the rich alert fires (see
`_agent_execution_mode_tag()`'s own docstring for the exact call-order
evidence). `TestHaltFreshnessFix` proves the tag function does its OWN
fresh read on prod, via a mocked `get_bool_fresh`, rather than trusting
a stale or absent `context["halt_live_trading"]` value -- this is the
one case (a genuinely halted prod agent) that matters most for
operator safety-awareness.

`TestGoldenTextReachesRenderedAlert` proves the computed tag actually
reaches the final rendered Telegram/email text through the real
dispatch pipeline (`event_agents.dispatch()` -> `RICH_ALERT_AGENT`),
not just the bare function's return value.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo.actions import _resolve_mode
from backend.api.algo.agent_engine import _agent_execution_mode_tag, _v2_send_rich_alert

_TAG_FOR = {
    "sim": "[SIM]", "replay": "[REPLAY]", "halt": "[HALT]",
    "shadow": "[SHADOW]", "paper": "[PAPER]", "live": "", "noop": "",
}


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
    """Mirrors what `_agent_execution_mode_tag()` itself picks as the
    `_action_type` argument to `_resolve_mode()` -- the first
    broker-hitting action type on the agent, or '' when none."""
    from backend.api.algo.actions import BROKER_ACTIONS
    return next(
        (a.get('type') or '' for a in (agent.actions or [])
         if (a.get('type') or '') in BROKER_ACTIONS),
        '',
    )


# ═══════════════════════════════════════════════════════════════════════════
#  1. The tag equals _resolve_mode()'s own output, for every branch
# ═══════════════════════════════════════════════════════════════════════════

class TestAgentExecutionModeTagMatchesResolveMode:
    """Each test builds the identical (agent, context) pair, calls the
    REAL `_resolve_mode()` directly to get the ground-truth dispatch
    decision, then calls `_agent_execution_mode_tag()` and asserts its
    result is exactly `_TAG_FOR[ground_truth]` -- proving the tag can
    never drift from the real dispatch outcome again."""

    @pytest.mark.asyncio
    async def test_sim_mode_tags_sim_regardless_of_branch_or_trade_mode(self, monkeypatch):
        # sim/replay are cycle-wide properties, checked by _resolve_mode()
        # before branch or trade_mode are ever consulted -- prove the tag
        # agrees even with a prod branch + halt=True in the mix, which
        # would otherwise dominate.
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        agent = _agent(trade_mode="live")
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent,
            {"sim_mode": True, "replay_mode": False, "halt_live_trading": True},
        )
        assert ground_truth == "sim"
        tag = await _agent_execution_mode_tag(agent, sim_mode=True)
        assert tag == _TAG_FOR[ground_truth] == "[SIM]"

    @pytest.mark.asyncio
    async def test_replay_mode_tags_replay(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        agent = _agent(trade_mode="live")
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent,
            {"sim_mode": False, "replay_mode": True, "halt_live_trading": True},
        )
        assert ground_truth == "replay"
        tag = await _agent_execution_mode_tag(agent, replay_mode=True)
        assert tag == _TAG_FOR[ground_truth] == "[REPLAY]"

    @pytest.mark.asyncio
    async def test_dev_shadow_mode_on_tags_shadow(self, monkeypatch):
        """NEW in Sprint 16 -- dev used to be unconditionally blanked to
        '' by the old, independently-derived precedence table. Dev DOES
        hit the broker in shadow mode (a real margin-check call, no
        fill/position tracked), so the operator must see it."""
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
        tag = await _agent_execution_mode_tag(agent)
        assert tag == _TAG_FOR[ground_truth] == "[SHADOW]"

    @pytest.mark.asyncio
    async def test_dev_default_tags_paper(self, monkeypatch):
        """NEW in Sprint 16 -- dev's default (shadow off, no
        force_paper) resolves to 'paper', and the tag must say so
        instead of being silently blanked."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool", lambda key, default=False: default)
        agent = _agent()
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent, {"sim_mode": False, "replay_mode": False},
        )
        assert ground_truth == "paper"
        tag = await _agent_execution_mode_tag(agent)
        assert tag == _TAG_FOR[ground_truth] == "[PAPER]"

    @pytest.mark.asyncio
    async def test_dev_no_broker_actions_tags_noop_as_blank(self, monkeypatch):
        """An alert-only agent (no broker action at all) resolves to
        'noop' regardless of dev/shadow state -- never claims a mode it
        would never actually place an order under."""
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
        tag = await _agent_execution_mode_tag(agent)
        assert tag == _TAG_FOR[ground_truth] == ""

    @pytest.mark.asyncio
    async def test_prod_halt_true_freshly_read_tags_halt(self, monkeypatch):
        """The critical safety-visibility case: a prod kill-switch halt
        must tag [HALT], not be silently blanked the way the old
        prod-paper-only check used to render it."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _agent(trade_mode="live")
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent, {"sim_mode": False, "replay_mode": False, "halt_live_trading": True},
        )
        assert ground_truth == "halt"
        tag = await _agent_execution_mode_tag(agent)
        assert tag == _TAG_FOR[ground_truth] == "[HALT]"

    @pytest.mark.asyncio
    async def test_prod_halt_false_trade_mode_live_is_silent(self, monkeypatch):
        """Regression: the genuine live case must stay silent -- a
        live, un-halted prod agent reports no tag at all."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=False))
        agent = _agent(trade_mode="live")
        ground_truth = _resolve_mode(
            _broker_action_type(agent), agent, {"sim_mode": False, "replay_mode": False, "halt_live_trading": False},
        )
        assert ground_truth == "live"
        tag = await _agent_execution_mode_tag(agent)
        assert tag == _TAG_FOR[ground_truth] == ""

    @pytest.mark.asyncio
    async def test_prod_force_paper_tags_halt(self, monkeypatch):
        """OD-2 (Test Fire) on prod: `_resolve_mode()` maps a manual
        one-shot `force_paper` fire to 'halt' (prod has no paper
        destination any more) -- the tag must agree."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=False))
        agent = _agent(trade_mode="live")
        ctx = {"sim_mode": False, "replay_mode": False, "halt_live_trading": False, "force_paper": True}
        ground_truth = _resolve_mode(_broker_action_type(agent), agent, ctx)
        assert ground_truth == "halt"
        tag = await _agent_execution_mode_tag(agent, context={"force_paper": True})
        assert tag == _TAG_FOR[ground_truth] == "[HALT]"


# ═══════════════════════════════════════════════════════════════════════════
#  2. Halt-freshness fix — never trust a stale/absent context value
# ═══════════════════════════════════════════════════════════════════════════

class TestHaltFreshnessFix:
    """`_v2_send_rich_alert` fires BEFORE `actions.execute()` ever
    populates `context["halt_live_trading"]` for this cycle (see
    `_agent_execution_mode_tag()`'s own docstring for the call-order
    evidence), so the context dict this function receives can never be
    trusted to carry a fresh value. These tests prove the function does
    its OWN fresh read -- mirroring `execute()`'s own
    `get_bool_fresh("execution.halt_live_trading", ...)` call -- instead
    of silently reading whatever (stale or absent) value `context`
    might already hold."""

    @pytest.mark.asyncio
    async def test_fresh_read_is_actually_exercised_not_a_stale_context_value(self, monkeypatch):
        """A MOCKED get_bool_fresh returning True must win even though
        the passed-in context carries NO halt_live_trading key at all
        -- proving the fresh-read path, not a pre-populated context
        key, is what produces [HALT]."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _agent(trade_mode="live")
        tag = await _agent_execution_mode_tag(agent, context={})
        assert tag == "[HALT]"
        fresh.assert_awaited_once_with("execution.halt_live_trading", False)

    @pytest.mark.asyncio
    async def test_fresh_read_overrides_a_stale_false_value_already_in_context(self, monkeypatch):
        """The dangerous case this sprint exists to close: a context
        dict carrying a STALE `halt_live_trading=False` (e.g. left over
        from a prior cycle, or simply never refreshed) must NOT survive
        -- the fresh True read must win, tagging [HALT]."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _agent(trade_mode="live")
        stale_context = {"halt_live_trading": False}
        tag = await _agent_execution_mode_tag(agent, context=stale_context)
        assert tag == "[HALT]"
        fresh.assert_awaited_once_with("execution.halt_live_trading", False)

    @pytest.mark.asyncio
    async def test_fresh_read_is_skipped_entirely_for_sim_mode(self, monkeypatch):
        """Performance/correctness guard: sim_mode short-circuits
        _resolve_mode() before halt is ever consulted, so the fresh DB
        read must not even be attempted -- a real cost on every rich
        alert that it can never change the outcome of."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: True)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _agent(trade_mode="live")
        tag = await _agent_execution_mode_tag(agent, sim_mode=True)
        assert tag == "[SIM]"
        fresh.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fresh_read_is_skipped_entirely_on_dev(self, monkeypatch):
        """Mirrors execute()'s own "dev never reads halt_live_trading"
        discipline -- _resolve_mode()'s halt check sits entirely behind
        the prod-branch split, so the fresh DB read is never attempted
        on dev either."""
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool", lambda key, default=False: default)
        fresh = AsyncMock(return_value=True)
        monkeypatch.setattr("backend.shared.helpers.settings.get_bool_fresh", fresh)
        agent = _agent()
        tag = await _agent_execution_mode_tag(agent)
        assert tag == "[PAPER]"
        fresh.assert_not_awaited()


# ═══════════════════════════════════════════════════════════════════════════
#  3. Golden-text proof — the resolved tag reaches the real rendered alert
# ═══════════════════════════════════════════════════════════════════════════

async def _capture_rich_alert_extra(agent, matches, eval_result, *, sim_mode=False,
                                     replay_mode=False, context=None):
    """Run the REAL `_v2_send_rich_alert()` and capture the `extra`
    dict its `logger.log()` call builds -- the exact dict
    `event_agents.py`'s `RICH_ALERT_AGENT` renderer reads
    `tg_table`/`email_table_html`/`mode_tag` off of. Mirrors
    `test_rich_alert_custom_message.py`'s own `_capture_rich_alert`
    helper (same pattern, same reason for patching `.log` not `.info`)."""
    from backend.api.algo import agent_engine as ae_mod
    calls = []
    with patch.object(ae_mod.logger, "log",
                      side_effect=lambda level, msg, **kw: calls.append(kw.get("extra"))):
        sent = await _v2_send_rich_alert(
            agent, matches, _dt_now(), sim_mode=sim_mode, context=context,
            eval_result=eval_result, replay_mode=replay_mode,
        )
    assert sent is True, "rich alert must report sent=True for a real breach"
    assert len(calls) == 1
    return calls[0]


def _dt_now():
    from datetime import datetime, timezone
    return datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)


def _match(value=-60000.0, threshold=-50000.0):
    return {
        "metric": "pnl", "scope": "positions.total", "op": "<=",
        "value": value, "threshold": threshold,
        "row": {"account": "TOTAL"},
    }


def _eval_result():
    from backend.api.algo.events import EvalResult
    return EvalResult(triggered=True, condition_text="pnl <= -50000", detail={"matches": []})


class TestGoldenTextReachesRenderedAlert:
    """Proves the computed mode tag reaches the FINAL rendered
    Telegram/email text through the real dispatch pipeline, not just
    the bare `_agent_execution_mode_tag()` return value."""

    @pytest.mark.asyncio
    async def test_dev_shadow_tag_reaches_the_rendered_telegram_and_email_text(self, monkeypatch):
        monkeypatch.setattr("backend.shared.helpers.utils.is_prod_branch", lambda: False)
        monkeypatch.setattr(
            "backend.shared.helpers.settings.get_bool",
            lambda key, default=False: True if key == "execution.shadow_mode" else default,
        )
        monkeypatch.setattr("backend.shared.helpers.utils.is_enabled", lambda cap: True)

        agent = _agent(name="Loss Guard", slug="loss-guard-test")
        extra = await _capture_rich_alert_extra(agent, [_match()], _eval_result())
        assert extra["mode_tag"] == "[SHADOW]"

        # Feed the REAL captured record through the REAL channel
        # dispatcher (RICH_ALERT_AGENT) -- same shape
        # test_alert_golden.py's pre-migration golden test uses -- and
        # confirm [SHADOW] actually lands in the rendered Telegram/ntfy
        # text and the email subject/body, not just the bare extra dict.
        import backend.shared.helpers.alert_utils as au
        import backend.shared.helpers.mail_utils as mu
        from backend.api.algo import event_agents

        sent = {"tg": [], "ntfy": [], "mail": []}
        monkeypatch.setattr(au, "config", {"deploy_branch": "dev"})
        monkeypatch.setattr("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", "dev")
        monkeypatch.setattr(au, "get_alert_recipients", lambda: ["a@x.com"])
        monkeypatch.setattr(mu, "send_email", lambda *a, **k: sent["mail"].append(a))
        monkeypatch.setitem(
            event_agents.CHANNELS, "telegram",
            ("telegram", lambda t, b, tg=None, **k: sent["tg"].append(tg)),
        )
        monkeypatch.setitem(
            event_agents.CHANNELS, "ntfy",
            ("ntfy", lambda t, b, tg=None, priority=None: sent["ntfy"].append((t, b, priority))),
        )
        monkeypatch.setattr(event_agents, "_channel_enabled", lambda cap: True)

        rec = {
            "ts": _dt_now(), "level": "INFO",
            "logger": "backend.api.algo.agent_engine", "message": "x",
            "tags": ["info", "agent"], "extra": extra,
        }
        rich_agent = SimpleNamespace(
            slug="agent-alert-rich",
            **{k: event_agents.RICH_ALERT_AGENT.get(k, []) for k in ("conditions", "events", "actions")},
        )
        await event_agents.dispatch([rec], [rich_agent])

        assert "[SHADOW]" in sent["tg"][0]
        assert "[SHADOW]" in sent["ntfy"][0][1] or "[SHADOW]" in sent["ntfy"][0][0]
        subj, body = sent["mail"][0][2], sent["mail"][0][3]
        assert "[SHADOW]" in subj or "[SHADOW]" in body
