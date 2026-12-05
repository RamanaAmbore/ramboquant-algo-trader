"""
Coverage tests for backend/api/algo/actions.py

Covers:
  - _resolve_mode: sim/replay/paper/live/noop routing
  - _action_target_exchanges: extract target exchanges from action params
  - _exchange_gate_passes: market open checks
  - execute: action sequencing and error handling
  - _maybe_attach_template_from_action: template override resolution
  - _write_live_order: AlgoOrder persistence
"""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch
from datetime import datetime


# ─────────────────────────────────────────────────────────────────────────────
# _resolve_mode tests
# ─────────────────────────────────────────────────────────────────────────────

def test_resolve_mode_sim_precedence():
    """Sim mode takes precedence over all others."""
    from backend.api.algo.actions import _resolve_mode

    agent = MagicMock()
    agent.trade_mode = "live"  # even if agent is live

    mode = _resolve_mode("place_order", agent, {"sim_mode": True})
    assert mode == "sim"


def test_resolve_mode_replay_precedence():
    """Replay mode has next highest precedence after sim."""
    from backend.api.algo.actions import _resolve_mode

    agent = MagicMock()
    agent.trade_mode = "live"

    mode = _resolve_mode("place_order", agent, {"replay_mode": True})
    assert mode == "replay"


def test_resolve_mode_noop_non_broker_action():
    """Non-broker actions resolve to 'noop' regardless of mode."""
    from backend.api.algo.actions import _resolve_mode

    agent = MagicMock()
    agent.trade_mode = "live"

    mode = _resolve_mode("send_summary", agent, {})
    assert mode == "noop"

    mode = _resolve_mode("log", agent, {})
    assert mode == "noop"

    mode = _resolve_mode("monitor_order", agent, {})
    assert mode == "noop"


def test_resolve_mode_dev_branch_paper():
    """Dev branch (not prod), shadow_mode off → paper. Unchanged by
    Sprint 8 (regression)."""
    from backend.api.algo.actions import _resolve_mode

    agent = MagicMock()
    agent.trade_mode = "live"

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.shared.helpers.settings.get_bool", return_value=False):
        mode = _resolve_mode("place_order", agent, {})
        assert mode == "paper"


def test_resolve_mode_dev_branch_shadow():
    """Sprint 8 — dev branch, `execution.shadow_mode` on → 'shadow'.
    SHADOW moved from prod-only (Sprint 4/5) to dev-only (prod has no
    non-live destination left at all as of Sprint 6/7)."""
    from backend.api.algo.actions import _resolve_mode

    agent = MagicMock()
    agent.trade_mode = "live"

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.shared.helpers.settings.get_bool",
               side_effect=lambda key, default=False: key == "execution.shadow_mode"):
        mode = _resolve_mode("place_order", agent, {})
        assert mode == "shadow"


def test_resolve_mode_dev_branch_shadow_force_paper_wins():
    """Sprint 8 — a manual Test Fire (`force_paper`) still forces
    'paper' on dev even when `execution.shadow_mode` is on — OD-2's
    'bypasses gates, never touches the broker for real' guarantee must
    hold for shadow's real margin-check call too, not just live."""
    from backend.api.algo.actions import _resolve_mode

    agent = MagicMock()
    agent.trade_mode = "live"

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.shared.helpers.settings.get_bool",
               side_effect=lambda key, default=False: key == "execution.shadow_mode"):
        mode = _resolve_mode("place_order", agent, {"force_paper": True})
        assert mode == "paper"


# NOTE — a dedicated "_resolve_mode prod branch unaffected by Sprint 8"
# test was considered here and dropped as redundant: the pre-existing
# `test_resolve_mode_paper_trading_master_killswitch_halt_switch` above
# already asserts the identical thing this sprint needs regression-
# proven (prod branch resolves 'live' with `get_bool()` mocked to
# always-True and asserts `mock_get_bool.assert_not_called()`) — adding
# a byte-identical second test under a new name would only be
# maintenance debt, not new coverage.


def test_resolve_mode_paper_trading_master_killswitch_halt_switch():
    """Sprint 6 (D1) — renamed from
    `test_resolve_mode_paper_trading_master_killswitch`. The OLD master
    kill-switch (`execution.paper_trading_mode`) is no longer read by
    `_resolve_mode()`'s prod branch AT ALL — it has zero effect now,
    proven here by mocking `get_bool` to return True unconditionally
    (if it were still read, this would force 'paper'/'halt' regardless
    of trade_mode) and confirming the result still tracks
    `agent.trade_mode` alone. `execution.halt_live_trading` — read via
    `context['halt_live_trading']`, never `get_bool()` — is the ONLY
    real kill switch left on prod."""
    from backend.api.algo.actions import _resolve_mode

    agent = MagicMock()
    agent.trade_mode = "live"

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.shared.helpers.settings.get_bool") as mock_get_bool:
        # paper_trading_mode = True (and everything else True too) —
        # must have NO effect: _resolve_mode's prod branch no longer
        # calls get_bool() at all.
        mock_get_bool.return_value = True
        mode = _resolve_mode("place_order", agent, {})
        assert mode == "live", (
            "execution.paper_trading_mode must have ZERO effect on "
            "prod after Sprint 6 — got %r" % mode
        )
        mock_get_bool.assert_not_called()

    # The real kill switch: context['halt_live_trading'] still wins.
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
        mode = _resolve_mode("place_order", agent, {"halt_live_trading": True})
        assert mode == "halt"


def test_resolve_mode_force_paper_context():
    """Sprint 6 (D1/OD-2) — `force_paper` in context still overrides
    `agent.trade_mode`, but now maps to 'halt' (the only non-live prod
    outcome left), never the old 'paper' — prod has no paper
    destination any more. This is the exact mechanism that keeps
    `agents.py:_cmd_fire` (Test Fire) off the real broker on prod."""
    from backend.api.algo.actions import _resolve_mode

    agent = MagicMock()
    agent.trade_mode = "live"

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
        mode = _resolve_mode("place_order", agent, {"force_paper": True})
        assert mode == "halt"


def test_resolve_mode_agent_trade_mode_live():
    """When halt is off and force_paper is absent, agent.trade_mode='live'
    → live. No `get_bool` patch needed any more — the prod branch
    doesn't call it."""
    from backend.api.algo.actions import _resolve_mode

    agent = MagicMock()
    agent.trade_mode = "live"

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
        mode = _resolve_mode("place_order", agent, {})
        assert mode == "live"


def test_resolve_mode_agent_trade_mode_paper_default():
    """Sprint 6 (D1) — when `agent.trade_mode` is not 'live', prod's
    strict two-outcome decision now resolves 'halt', never the old
    'paper' (prod has no paper destination any more)."""
    from backend.api.algo.actions import _resolve_mode

    agent = MagicMock()
    agent.trade_mode = "paper"

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True):
        mode = _resolve_mode("place_order", agent, {})
        assert mode == "halt"


# ─────────────────────────────────────────────────────────────────────────────
# _action_target_exchanges tests
# ─────────────────────────────────────────────────────────────────────────────

def test_action_target_exchanges_place_order_default_nfo():
    """place_order with no exchange defaults to NFO."""
    from backend.api.algo.actions import _action_target_exchanges

    targets = _action_target_exchanges("place_order", {}, {})
    assert targets == ["NFO"]


def test_action_target_exchanges_place_order_mcx():
    """place_order with explicit exchange extracts it."""
    from backend.api.algo.actions import _action_target_exchanges

    targets = _action_target_exchanges("place_order", {"exchange": "mcx"}, {})
    assert targets == ["MCX"]


def test_action_target_exchanges_close_position_nfo():
    """close_position extracts exchange."""
    from backend.api.algo.actions import _action_target_exchanges

    targets = _action_target_exchanges("close_position", {"exchange": "NFO"}, {})
    assert targets == ["NFO"]


def test_action_target_exchanges_chase_close_empty():
    """chase_close_positions returns [] (handled per position)."""
    from backend.api.algo.actions import _action_target_exchanges

    targets = _action_target_exchanges("chase_close_positions", {}, {})
    assert targets == []


def test_action_target_exchanges_chase_close_empty():
    """chase_close returns [] (handled per position)."""
    from backend.api.algo.actions import _action_target_exchanges

    targets = _action_target_exchanges("chase_close", {}, {})
    assert targets == []


def test_action_target_exchanges_cancel_order():
    """cancel_order extracts exchange."""
    from backend.api.algo.actions import _action_target_exchanges

    targets = _action_target_exchanges("cancel_order", {"exchange": "NSE"}, {})
    assert targets == ["NSE"]


def test_action_target_exchanges_modify_order():
    """modify_order extracts exchange."""
    from backend.api.algo.actions import _action_target_exchanges

    targets = _action_target_exchanges("modify_order", {"exchange": "BSE"}, {})
    assert targets == ["BSE"]


def test_action_target_exchanges_expiry_auto_close_no_exchange():
    """expiry_auto_close with no exchange returns []."""
    from backend.api.algo.actions import _action_target_exchanges

    targets = _action_target_exchanges("expiry_auto_close", {}, {})
    assert targets == []


def test_action_target_exchanges_expiry_auto_close_with_exchange():
    """expiry_auto_close with exchange extracts it."""
    from backend.api.algo.actions import _action_target_exchanges

    targets = _action_target_exchanges("expiry_auto_close", {"exchange": "MCX"}, {})
    assert targets == ["MCX"]


# ─────────────────────────────────────────────────────────────────────────────
# _exchange_gate_passes tests
# ─────────────────────────────────────────────────────────────────────────────

def test_exchange_gate_passes_sim_mode_bypass():
    """Sim mode bypasses exchange gate."""
    from backend.api.algo.actions import _exchange_gate_passes

    allowed, reason = _exchange_gate_passes("place_order", {"exchange": "NFO"}, {"sim_mode": True})
    assert allowed is True
    assert reason == ""


def test_exchange_gate_passes_replay_mode_bypass():
    """Replay mode bypasses exchange gate."""
    from backend.api.algo.actions import _exchange_gate_passes

    allowed, reason = _exchange_gate_passes("place_order", {"exchange": "MCX"}, {"replay_mode": True})
    assert allowed is True
    assert reason == ""


def test_exchange_gate_passes_noop_action_allowed():
    """Non-broker actions are always allowed."""
    from backend.api.algo.actions import _exchange_gate_passes

    allowed, reason = _exchange_gate_passes("send_summary", {}, {})
    assert allowed is True
    assert reason == ""


def test_exchange_gate_passes_no_targets_allowed():
    """Actions with no target exchanges are always allowed."""
    from backend.api.algo.actions import _exchange_gate_passes

    allowed, reason = _exchange_gate_passes("chase_close_positions", {}, {})
    assert allowed is True
    assert reason == ""


def test_exchange_gate_passes_open_exchange_allowed():
    """Exchange open → allowed."""
    from backend.api.algo.actions import _exchange_gate_passes

    context = {"nse_open": True, "mcx_open": False}
    with patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=True):
        allowed, reason = _exchange_gate_passes("place_order", {"exchange": "NSE"}, context)
        assert allowed is True
        assert reason == ""


def test_exchange_gate_passes_closed_exchange_blocked():
    """Exchange closed → blocked."""
    from backend.api.algo.actions import _exchange_gate_passes

    context = {"nse_open": False, "mcx_open": True}
    with patch("backend.api.algo.agent_engine._symbol_exchange_open", return_value=False):
        allowed, reason = _exchange_gate_passes("place_order", {"exchange": "NSE"}, context)
        assert allowed is False
        assert "closed" in reason.lower()
        assert "NSE" in reason


# _build_template_overrides tests removed (Bracket/Template-GTT
# removal, T3.6, 2026-11) — the function itself was deleted; its only
# caller (`actions_live._al_place_build_overrides`) was removed in the
# same commit.
#
# _maybe_attach_template_from_action tests removed (Bracket/
# Template-GTT removal, T3.1, 2026-11) — _maybe_attach_template_from_action
# and _al_apply_template (actions.py) were deleted; both called
# apply_template_to_order, deleted along with
# backend.api.algo.template_attach.


# ─────────────────────────────────────────────────────────────────────────────
# _write_live_order tests
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_write_live_order_success():
    """_write_live_order persists AlgoOrder and returns id."""
    from backend.api.algo.actions import _write_live_order

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 123

    resolved = {
        "account": "ZG0790",
        "symbol": "NIFTY25JULFUT",
        "side": "SELL",
        "qty": 1,
        "price": 24500.0,
        "exchange": "NFO",
    }

    # Mock the database session
    mock_row = MagicMock()
    mock_row.id = 999

    mock_session = AsyncMock()
    mock_session.__aenter__.return_value = MagicMock()
    mock_session.__aenter__.return_value.add = MagicMock()
    mock_session.__aenter__.return_value.commit = AsyncMock()

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.api.models.AlgoOrder") as mock_order_class:
        mock_order_class.return_value = mock_row
        result = await _write_live_order(agent, "place_order", resolved)

    assert result == 999


@pytest.mark.asyncio
async def test_write_live_order_market_order():
    """Market order (no price) writes correctly."""
    from backend.api.algo.actions import _write_live_order

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 123

    resolved = {
        "account": "ZG0790",
        "symbol": "NIFTY25JULFUT",
        "side": "BUY",
        "qty": 2,
        # no price
        "exchange": "NFO",
    }

    mock_row = MagicMock()
    mock_row.id = 888

    mock_session = AsyncMock()
    mock_session.__aenter__.return_value = MagicMock()
    mock_session.__aenter__.return_value.add = MagicMock()
    mock_session.__aenter__.return_value.commit = AsyncMock()

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.api.models.AlgoOrder") as mock_order_class:
        mock_order_class.return_value = mock_row
        result = await _write_live_order(agent, "close_position", resolved)

    assert result == 888


@pytest.mark.asyncio
async def test_write_live_order_db_error_returns_none():
    """DB error during write returns None."""
    from backend.api.algo.actions import _write_live_order

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 123

    resolved = {
        "account": "ZG0790",
        "symbol": "NIFTY25JULFUT",
        "side": "SELL",
        "qty": 1,
        "price": 24500.0,
        "exchange": "NFO",
    }

    mock_session = AsyncMock()
    mock_session.__aenter__.side_effect = RuntimeError("DB error")

    with patch("backend.api.database.async_session", return_value=mock_session):
        result = await _write_live_order(agent, "place_order", resolved)

    assert result is None


# ─────────────────────────────────────────────────────────────────────────────
# execute tests — action sequencing
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_execute_empty_actions():
    """Empty action list → no-op."""
    from backend.api.algo.actions import execute

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 1

    context = {}
    await execute(agent, [], context)
    # No exception, no side effects


@pytest.mark.asyncio
async def test_execute_noop_action():
    """Non-broker action runs through _dispatch_noop_action."""
    from backend.api.algo.actions import execute

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 1

    actions = [
        {"type": "log", "params": {"message": "test"}}
    ]
    context = {}

    with patch("backend.api.algo.actions._dispatch_noop_action", new=AsyncMock(return_value=True)), \
         patch("backend.api.algo.actions._log_action_success", new=AsyncMock()):
        await execute(agent, actions, context)


@pytest.mark.asyncio
async def test_execute_broker_action_paper_mode():
    """Broker action in paper mode routes through _al_dispatch_by_mode."""
    from backend.api.algo.actions import execute

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 1
    agent.trade_mode = "paper"

    actions = [
        {"type": "place_order", "params": {"symbol": "NIFTY25JULFUT"}}
    ]
    context = {}

    with patch("backend.api.algo.actions._resolve_mode", return_value="paper"), \
         patch("backend.api.algo.actions._exchange_gate_passes", return_value=(True, "")), \
         patch("backend.api.algo.actions._al_dispatch_by_mode", new=AsyncMock(return_value=True)), \
         patch("backend.api.algo.actions._log_action_success", new=AsyncMock()):
        await execute(agent, actions, context)


@pytest.mark.asyncio
async def test_execute_broker_action_dev_shadow_mode_reaches_shadow_engine():
    """Sprint 8 end-to-end agent-path proof: dev branch + real
    (unmocked) `_resolve_mode` + real (unmocked) `_al_dispatch_by_mode`
    + `execution.shadow_mode=True` → `ShadowTradeEngine.capture_order`
    is actually awaited. Confirms `backend/api/algo/shadow.py` carries
    no `is_prod_branch`/capability gate of its own that would make dev
    shadow a silent no-op on the agent-dispatch path (verified by
    inspection: `shadow.py` has no such check at all)."""
    from backend.api.algo.actions import execute

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 1
    agent.trade_mode = "live"  # irrelevant on dev — shadow_mode wins

    actions = [
        {"type": "place_order",
         "params": {"symbol": "NIFTY25JULFUT", "side": "BUY",
                     "quantity": 1, "exchange": "NFO"}}
    ]
    context = {}

    capture_order_mock = AsyncMock(return_value={"ok": True, "margin_info": {}})
    shadow_engine_mock = MagicMock(capture_order=capture_order_mock)

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.shared.helpers.settings.get_bool",
               side_effect=lambda key, default=False: key == "execution.shadow_mode"), \
         patch("backend.api.algo.actions._exchange_gate_passes", return_value=(True, "")), \
         patch("backend.api.algo.shadow.get_shadow_engine", return_value=shadow_engine_mock), \
         patch("backend.api.algo.actions._log_action_success", new=AsyncMock()):
        await execute(agent, actions, context)

    capture_order_mock.assert_awaited_once()
    _, kwargs = capture_order_mock.call_args
    assert kwargs["agent"] is agent
    assert kwargs["action_type"] == "place_order"
    assert kwargs["resolved"]["symbol"] == "NIFTY25JULFUT"


@pytest.mark.asyncio
async def test_execute_exchange_gate_blocks_action():
    """Exchange gate blocks action → skip without logging success."""
    from backend.api.algo.actions import execute

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 1

    actions = [
        {"type": "place_order", "params": {"exchange": "NSE"}}
    ]
    context = {}

    with patch("backend.api.algo.actions._resolve_mode", return_value="paper"), \
         patch("backend.api.algo.actions._exchange_gate_passes", return_value=(False, "NSE closed")), \
         patch("backend.api.algo.actions._al_dispatch_by_mode", new=AsyncMock()) as mock_dispatch:
        with patch("backend.api.algo.events.log_event", new=AsyncMock()):
            await execute(agent, actions, context)

    # _al_dispatch_by_mode should NOT be called
    mock_dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_execute_action_failure_audit_logged():
    """Action exception → audit logged."""
    from backend.api.algo.actions import execute

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 1

    actions = [
        {"type": "place_order", "params": {"symbol": "NIFTY25JULFUT"}}
    ]
    context = {}

    mock_error = RuntimeError("broker error")

    with patch("backend.api.algo.actions._resolve_mode", return_value="paper"), \
         patch("backend.api.algo.actions._exchange_gate_passes", return_value=(True, "")), \
         patch("backend.api.algo.actions._al_dispatch_by_mode", side_effect=mock_error), \
         patch("backend.api.algo.actions._al_action_failed_audit", new=AsyncMock()) as mock_audit:
        await execute(agent, actions, context)

    mock_audit.assert_called_once()


# `test_emit_log_with_level` / `test_emit_log_name_and_tags_threaded_into_
# extra_and_result` / `test_emit_log_without_name_or_tags_is_byte_identical_
# to_before` (emit_log's OWN resolver-level behavior, formerly here under a
# "Grammar token action handlers" header) moved to
# backend/tests/grammar_tokens/test_action_log.py (Wave 1, DSL-token-
# unification plan, Part A) — the resolver itself moved to
# backend/api/algo/grammar_tokens/action_log.py. The dispatch-mechanism
# tests immediately below (Phase 3) stay here unchanged — they test
# `_al_run_noop_handler`/`_dispatch_live_action`/`execute`, using emit_log
# etc. as a patched probe, not emit_log's own logic.

# ═══════════════════════════════════════════════════════════════════════════
# Phase 3 — registry-driven dispatch (_LIVE_ACTION_HANDLERS / _NOOP_ACTION_HANDLERS)
#
# These tests prove the dict-lookup registries added in actions.py route to
# the IDENTICAL handler, with IDENTICAL error-handling semantics, as the
# hardcoded if/elif chains they replaced.
# ═══════════════════════════════════════════════════════════════════════════

def _mk_agent(slug="test-agent", id_=1):
    agent = MagicMock()
    agent.slug = slug
    agent.id = id_
    return agent


# ── Live dispatch — every registered action_type reaches its handler ──────

@pytest.mark.asyncio
async def test_dispatch_live_action_place_order():
    from backend.api.algo.actions import _dispatch_live_action

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions_live._action_place_order", new=mock):
        await _dispatch_live_action(agent, "place_order", {"a": 1}, {"c": 2})
    mock.assert_called_once_with(agent, {"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_dispatch_live_action_close_position():
    from backend.api.algo.actions import _dispatch_live_action

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions_live._action_live_close_position", new=mock):
        await _dispatch_live_action(agent, "close_position", {"a": 1}, {"c": 2})
    mock.assert_called_once_with(agent, {"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_dispatch_live_action_modify_order():
    from backend.api.algo.actions import _dispatch_live_action

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions_live._action_live_modify_order", new=mock):
        await _dispatch_live_action(agent, "modify_order", {"a": 1}, {"c": 2})
    mock.assert_called_once_with(agent, {"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_dispatch_live_action_cancel_order():
    from backend.api.algo.actions import _dispatch_live_action

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions_live._action_live_cancel_order", new=mock):
        await _dispatch_live_action(agent, "cancel_order", {"a": 1}, {"c": 2})
    mock.assert_called_once_with(agent, {"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_dispatch_live_action_cancel_all_orders():
    from backend.api.algo.actions import _dispatch_live_action

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions_live._action_live_cancel_all_orders", new=mock):
        await _dispatch_live_action(agent, "cancel_all_orders", {"a": 1}, {"c": 2})
    mock.assert_called_once_with(agent, {"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_dispatch_live_action_expiry_auto_close():
    from backend.api.algo.actions import _dispatch_live_action

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions_live._action_live_expiry_auto_close", new=mock):
        await _dispatch_live_action(agent, "expiry_auto_close", {"a": 1}, {"c": 2})
    mock.assert_called_once_with(agent, {"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_dispatch_live_action_chase_close_alias():
    """chase_close and chase_close_positions both route to the SAME handler."""
    from backend.api.algo.actions import _dispatch_live_action

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions_live._action_live_chase_close_positions", new=mock):
        await _dispatch_live_action(agent, "chase_close", {"a": 1}, {"c": 2})
        await _dispatch_live_action(agent, "chase_close_positions", {"a": 1}, {"c": 2})
    assert mock.await_count == 2
    mock.assert_any_call(agent, {"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_dispatch_live_action_unregistered_type_warns_no_handler_call():
    """Unregistered action_type: no handler invoked, warning logged, no raise."""
    from backend.api.algo.actions import _dispatch_live_action

    agent = _mk_agent(slug="warn-agent")
    with patch("backend.api.algo.actions.logger") as mock_logger:
        await _dispatch_live_action(agent, "totally_bogus_type", {}, {})
    mock_logger.warning.assert_called_once_with(
        "Agent [warn-agent]: live action 'totally_bogus_type' has no wired handler"
    )


# ── Noop dispatch — every registered action_type reaches its handler ──────

@pytest.mark.asyncio
async def test_al_run_noop_handler_monitor_order():
    from backend.api.algo.actions import _al_run_noop_handler

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions.monitor_order", new=mock):
        ok = await _al_run_noop_handler(agent, "monitor_order", {"a": 1}, {"c": 2})
    assert ok is True
    mock.assert_called_once_with({"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_al_run_noop_handler_deactivate_agent():
    from backend.api.algo.actions import _al_run_noop_handler

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions.deactivate_agent", new=mock):
        ok = await _al_run_noop_handler(agent, "deactivate_agent", {"a": 1}, {"c": 2})
    assert ok is True
    mock.assert_called_once_with({"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_al_run_noop_handler_set_flag():
    from backend.api.algo.actions import _al_run_noop_handler

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions.set_flag", new=mock):
        ok = await _al_run_noop_handler(agent, "set_flag", {"a": 1}, {"c": 2})
    assert ok is True
    mock.assert_called_once_with({"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_al_run_noop_handler_emit_log():
    from backend.api.algo.actions import _al_run_noop_handler

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions.emit_log", new=mock):
        ok = await _al_run_noop_handler(agent, "log", {"a": 1}, {"c": 2})
    assert ok is True
    mock.assert_called_once_with({"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_al_run_noop_handler_send_summary():
    from backend.api.algo.actions import _al_run_noop_handler

    agent = _mk_agent()
    mock = AsyncMock()
    with patch("backend.api.algo.actions_live._action_send_summary", new=mock):
        ok = await _al_run_noop_handler(agent, "send_summary", {"a": 1}, {"c": 2})
    assert ok is True
    mock.assert_called_once_with({"c": 2}, {"a": 1})


@pytest.mark.asyncio
async def test_al_run_noop_handler_unregistered_type_warns_and_returns_false():
    """Unregistered action_type: no handler invoked, warning logged, returns False."""
    from backend.api.algo.actions import _al_run_noop_handler

    agent = _mk_agent(slug="warn-agent")
    with patch("backend.api.algo.actions.logger") as mock_logger:
        ok = await _al_run_noop_handler(agent, "totally_bogus_type", {}, {})
    assert ok is False
    mock_logger.warning.assert_called_once_with(
        "Agent [warn-agent]: unknown action type 'totally_bogus_type'"
    )


# ── Asymmetric exception-handling: send_summary NEVER wrapped, the other
#    four handlers always are ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_al_run_noop_handler_send_summary_exception_propagates():
    """send_summary raising must propagate (NOT be swallowed) — matches
    the original un-wrapped early-return behavior."""
    from backend.api.algo.actions import _al_run_noop_handler

    agent = _mk_agent()
    boom = RuntimeError("summary boom")
    with patch("backend.api.algo.actions_live._action_send_summary",
               new=AsyncMock(side_effect=boom)):
        with pytest.raises(RuntimeError, match="summary boom"):
            await _al_run_noop_handler(agent, "send_summary", {}, {})


@pytest.mark.asyncio
async def test_al_run_noop_handler_emit_log_exception_swallowed():
    """emit_log (a `_raising`-dict handler) raising must be swallowed and
    logged, returning False — matches the original wrapped try/except."""
    from backend.api.algo.actions import _al_run_noop_handler

    agent = _mk_agent()
    boom = RuntimeError("emit_log boom")
    with patch("backend.api.algo.actions.emit_log", new=AsyncMock(side_effect=boom)):
        ok = await _al_run_noop_handler(agent, "log", {}, {})
    assert ok is False


@pytest.mark.asyncio
async def test_al_run_noop_handler_monitor_order_exception_swallowed():
    """monitor_order raising must be swallowed and logged, returning False."""
    from backend.api.algo.actions import _al_run_noop_handler

    agent = _mk_agent()
    boom = RuntimeError("monitor boom")
    with patch("backend.api.algo.actions.monitor_order", new=AsyncMock(side_effect=boom)):
        ok = await _al_run_noop_handler(agent, "monitor_order", {}, {})
    assert ok is False


# ── End-to-end through execute(): the asymmetry is visible to the caller ──

@pytest.mark.asyncio
async def test_execute_send_summary_failure_triggers_action_failed_audit():
    """Through execute(): a send_summary exception must bubble all the way
    out to the outer try/except → _al_action_failed_audit (NOT swallowed
    inside the noop handler, unlike emit_log/monitor_order/etc.)."""
    from backend.api.algo.actions import execute

    agent = _mk_agent()
    actions = [{"type": "send_summary", "params": {}}]
    context = {}

    with patch("backend.api.algo.actions._resolve_mode", return_value="noop"), \
         patch("backend.api.algo.actions_live._action_send_summary",
               new=AsyncMock(side_effect=RuntimeError("boom"))), \
         patch("backend.api.algo.actions._log_action_success", new=AsyncMock()) as mock_success, \
         patch("backend.api.algo.actions._al_action_failed_audit", new=AsyncMock()) as mock_audit:
        await execute(agent, actions, context)

    mock_audit.assert_called_once()
    mock_success.assert_not_called()


@pytest.mark.asyncio
async def test_execute_emit_log_failure_does_not_trigger_action_failed_audit():
    """Through execute(): an emit_log exception is swallowed inside the
    noop handler (returns False) — execute() `continue`s without calling
    _log_action_success OR _al_action_failed_audit."""
    from backend.api.algo.actions import execute

    agent = _mk_agent()
    actions = [{"type": "log", "params": {"message": "x"}}]
    context = {}

    with patch("backend.api.algo.actions._resolve_mode", return_value="noop"), \
         patch("backend.api.algo.actions.emit_log",
               new=AsyncMock(side_effect=RuntimeError("boom"))), \
         patch("backend.api.algo.actions._log_action_success", new=AsyncMock()) as mock_success, \
         patch("backend.api.algo.actions._al_action_failed_audit", new=AsyncMock()) as mock_audit:
        await execute(agent, actions, context)

    mock_success.assert_not_called()
    mock_audit.assert_not_called()
