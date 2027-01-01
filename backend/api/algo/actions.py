"""
Agent action executor — runs automated responses when an agent triggers.

Actions are stored in Agent.actions as a JSON list:
  [{"type": "chase_close", "params": {"exchange": "NFO"}}]

Empty list means alert-only (no action taken).

Module layout (split from the original 2580-line file):
  actions.py          — coordinator: execute(), _resolve_mode(), gate helpers,
                        _write_live_order(), grammar stubs, re-exports of all
                        sub-module symbols.
  actions_preflight.py — preflight helpers + run_preflight() + diagnose_live_failure()
  actions_sim.py       — sim (mode-1), replay (mode-4), shadow (mode-5) writers
  actions_paper.py     — paper-trade writer + dispatcher (mode-2)
  actions_live.py      — live broker handlers (mode-3)
"""

import asyncio
from backend.api.algo.order_inflight import Ledger, current_ledger, ledger
from backend.api.priority_levels import at_action_level  # agent actions: level 1 (#197)
from backend.shared.helpers.tasks import spawn_retained
import importlib
import sys
from typing import Any, NamedTuple

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.exchanges import exch_or_default
from backend.api.algo.expr_eval import eval_expr, ExprError
from backend.api.algo.mode_tags import mode_prefix
from backend.api.algo.grammar import get_action_params_schema, exposed_columns_for_scope
logger = get_logger(__name__)


# Broker-hitting actions — the three-way gate (sim / paper / live) only
# applies to these. Non-broker actions (log, set_flag, help,
# monitor_order, deactivate_agent, send_summary) run uniformly regardless
# of mode.
BROKER_ACTIONS = {
    # "order" is the order/place_order unification's Phase A canonical
    # name (2026-10, widen-not-rename) — "place_order" stays accepted
    # alongside it (both dispatch to the exact same handler, see
    # _LIVE_ACTION_HANDLERS below); dropping "place_order" acceptance is
    # Phase B, explicitly deferred.
    "order", "place_order", "modify_order",
    "cancel_order", "cancel_all_orders",
    "close_position",
    "chase_close", "chase_close_positions",
    "expiry_auto_close", "expiry_close_cycle",
}


def _resolve_mode(_action_type: str, agent, context: dict) -> str:
    """
    Decide how this action should be executed:
      * 'sim'    — agent was fired by the simulator → route to the sim
                   paper-trade writer (SimDriver owns the lifecycle)
      * 'replay' — agent was fired by the replay engine → route to replay
                   paper-trade writer (informational only)
      * 'halt'   — prod's ONLY non-live outcome (Sprint 6, D1). Logged,
                   never executed — no AlgoOrder row, no broker call.
                   Reached on prod whenever the kill switch is on, OR
                   the fire is a manual one-shot trigger (force_paper,
                   e.g. Test Fire — OD-2), OR agent.trade_mode != 'live'.
      * 'shadow' — mode 5: real data, real broker margin-check call, no
                   fill/position tracked. Reached on dev ONLY when
                   `execution.shadow_mode` is on AND the fire isn't a
                   manual `force_paper` one-shot (Sprint 8 — shadow
                   moves from prod-only, Sprint 4/5, to dev-only, since
                   prod has no non-live destination left at all as of
                   Sprint 6/7).
      * 'paper'  — mode 2: real data, paper order. Reached on dev for
                   every broker-hitting action whenever shadow_mode is
                   off (or force_paper is set) — prod has NO paper
                   destination any more (see below).
      * 'live'   — mode 3: real data, real order. Reached on prod ONLY
                   when halt is off AND force_paper is absent AND
                   agent.trade_mode == 'live'. The ONE other prod outcome.
      * 'noop'   — non-broker action (no gate); the existing handler
                   (send_summary, log, help, …) runs as-is

    Precedence:
      sim > replay > (prod-branch check) >
        dev: force_paper > shadow_mode > paper
        prod: halt > force_paper > agent.trade_mode

    Sprint 6 (D1) — prod's chain is now a STRICT two-outcome decision:
    `"live"` iff `not halt and not force_paper and trade_mode == "live"`,
    else `"halt"` for every other combination. `execution.shadow_mode`
    and `execution.paper_trading_mode` are NO LONGER READ on prod at
    all — Sprint 4/5 had them ahead of this check (shadow > paper >
    force_paper > trade_mode); that whole precedence is retired, since
    neither SHADOW nor PAPER has any live infrastructure left on prod
    (see execution.py's `_PROD_MODES`). A leftover `shadow_mode=true`/
    `paper_trading_mode=true` row from before this sprint deployed is
    NOT a silent safety regression: the one-shot prod migration in
    `paper.py` (`run_prod_live_only_migration()`) forces
    `halt_live_trading=true` at the moment of cutover if either legacy
    flag was still set, closing the window before this function could
    ever see a stale flag resolve straight to "live".

    `force_paper` (OD-2) is still an explicit check here, deliberately
    — it is a context flag set only by `agents.py:_cmd_fire` (manual
    Test Fire / `agent fire <slug>`), never a settings row, so it is
    never stale the way shadow/paper_trading_mode could be. Dropping it
    entirely would mean a Test Fire of a `trade_mode='live'` agent with
    halt off resolves to "live" — a real broker order from a command
    whose own purpose is "fire once now ... bypasses gates" without
    ever touching Kite. It is mapped to "halt" (not the old "paper",
    which no longer exists on prod) so Test Fire's own output can read
    the real outcome off `_resolve_mode()` instead of a hardcoded string
    — see `_cmd_fire`'s own OD-2 wiring.

    Reads `context["halt_live_trading"]`, refreshed via `settings.
    get_bool_fresh()` — never a direct settings read here, so this
    function stays sync and cheap to call per-action. `execute()`
    refreshes this key once before the first action and again before
    every action AFTER the first in the SAME DO chain (audit-2/P1-2 —
    see `execute()`'s own comment for why a single value shared across
    an entire multi-action chain was unsafe: a broker-hitting action
    earlier in the chain can run for real wall-clock time, during which
    an operator can flip the flag).

    Sprint 8 — dev's branch is no longer an unconditional "paper,
    always". SHADOW moved from prod-only (Sprint 4/5) to dev-only, since
    prod has no non-live destination left at all (Sprint 6/7). On dev:
    `force_paper` (OD-2, Test Fire) is checked FIRST and always wins —
    a manual one-shot test fire must never place a real shadow-mode
    broker margin-check call, same "bypasses gates, never touches Kite"
    guarantee the prod branch already gives it. Then
    `execution.shadow_mode` (a cached `get_bool()` read — dev runs
    `--workers 1`, same as prod, so there is no cross-worker staleness
    in practice on either branch today; `execution.halt_live_trading`'s
    own `get_bool_fresh()` read-through on the prod side is defense in
    depth for a hypothetical multi-worker future, not evidence prod
    currently runs more than one worker — see
    `execution.py:_get_current_mode`'s own comment on this). Anything
    else falls through to "paper", unchanged from before this sprint.
    """
    if context.get("sim_mode"):
        return "sim"
    if context.get("replay_mode"):
        return "replay"
    if _action_type not in BROKER_ACTIONS:
        return "noop"
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        # Sprint 8 — force_paper (Test Fire) wins ahead of shadow_mode,
        # same precedence idea the prod branch below uses for its own
        # halt/force_paper check. Dev DOES now hit the broker when
        # shadow_mode is on (a real margin-check call, no fill/position
        # tracked) — the old "dev never hits broker" comment this
        # replaces is no longer true for that one case.
        if context.get("force_paper"):
            return "paper"
        from backend.shared.helpers.settings import get_bool
        if get_bool("execution.shadow_mode", False):
            return "shadow"
        return "paper"
    # Sprint 6 (D1) — the prod kill switch, and the one other reason to
    # refuse ("force_paper" — OD-2), both win ahead of trade_mode. See
    # this function's own docstring for why shadow/paper_trading_mode
    # are gone from this chain entirely.
    if context.get("halt_live_trading"):
        return "halt"
    if context.get("force_paper"):
        return "halt"
    # Per-agent decides: 'live' goes to the broker, anything else halts.
    return "live" if getattr(agent, "trade_mode", "paper") == "live" else "halt"


def _action_target_exchanges(action_type: str, params: dict, context: dict) -> list[str]:
    """Phase 23 — return the exchange(s) an action would touch.

    Returns the target exchange for SINGLE-symbol actions that need
    to be gated at the agent layer:
      place_order / modify_order / cancel_order / close_position
        → params.exchange (default NFO matches TicketOrderRequest).

    Returns [] for actions that target multiple symbols at once
    (chase_close_positions / chase_close). Those go through to the
    handler, which iterates positions and lets Kite reject closed-
    exchange ones individually — partial-close behaviour without
    invasive per-position pre-filtering here.

    Returns uppercased exchange codes (or [] when not applicable)."""
    at = (action_type or "").lower()
    if at in ("order", "place_order", "modify_order", "cancel_order", "close_position"):
        ex = (params.get("exchange") or "").upper().strip()
        if not ex:
            # Default mirrors TicketOrderRequest's default: NFO.
            ex = "NFO"
        return [ex]
    if at in ("expiry_auto_close", "expiry_close_cycle"):
        # Single-exchange action: a misconfigured agent (e.g. NFO retimed after 15:30)
        # gets a clean "exchange closed" skip, not a Kite reject. ALL is not gated here.
        ex = (params.get("exchange") or "").upper().strip()
        return [ex] if ex and ex != "ALL" else []
    # chase_close / chase_close_positions: skip gate. Handler iterates
    # positions; each broker call gets per-symbol exchange validation
    # from Kite itself. Partial close falls out naturally.
    return []


def _al_sim_replay_bypass(context: dict) -> bool:
    """Return True when the action should skip the exchange gate (sim/replay)."""
    return bool(context.get("sim_mode") or context.get("replay_mode"))


def _exchange_gate_passes(action_type: str, params: dict, context: dict) -> tuple[bool, str]:
    """Phase 23 — return (allowed, reason).

    `allowed=True` when EVERY exchange this action targets is open
    (or the gate is bypassed entirely). `reason` is empty on allow,
    a short human-readable explanation on block.

    Bypasses:
      - sim mode (the simulator drives its own clock + has its own
        market_state_preset override)
      - replay mode (historical bars are only available for trading
        hours by definition; gate is a no-op)
      - non-broker actions (returns allowed=True with no checks)
      - empty target list (action_type doesn't touch a broker)

    Per-position partial close (chase_close_positions): when SOME
    positions are on a closed exchange, returns allowed=True but
    annotates `reason` with the skipped count. The caller separately
    filters params before dispatching to the live/paper handler.
    """
    if _al_sim_replay_bypass(context):
        return True, ""

    targets = _action_target_exchanges(action_type, params, context)
    if not targets:
        return True, ""

    from backend.api.algo.agent_engine import _symbol_exchange_open
    # BUG FIX (2026-11-27, live incident — expiry-day-mcx-itm-auto-close
    # skipped 3x the night of a real MCX GOLD26NOV expiry with
    # "exchange closed: MCX" while MCX was genuinely open): `context`
    # here is `run_cycle`'s TOP-LEVEL dict (threaded through
    # `_ae_dispatch_actions`'s `action_ctx = dict(context)`). `run_cycle`
    # computes the real open/closed flags into a LOCAL `base_ctx` and
    # ONLY EVER merges them into `context["segment_flags"]` (see
    # `_build_context`'s docstring + `run_cycle`'s own
    # `context["segment_flags"] = dict(base_ctx)` line) — it never
    # flattens them onto `context` itself. The comment this replaced
    # ("context carries flat nse_open / mcx_open flags from
    # _build_context") was wrong the day it was written (commit
    # dbe6f1100, 2026-05-26) and has been wrong ever since: every
    # action fired by a saved cycle agent (the only real-world caller of
    # `execute()`) read `context.get('nse_open')`/`context.get('mcx_open')`
    # as `None`, which `_symbol_exchange_open` treats as closed. The gate
    # stayed a silent no-op for any action whose `_action_target_
    # exchanges()` returned [] (nothing to check), so this was invisible
    # until 2026-11-26 wired a real `exchange` param onto
    # `expiry_auto_close`'s action for the first time — at which point
    # the gate began actively (and always incorrectly) blocking it.
    # Prefer the nested `segment_flags` dict `run_cycle` actually
    # populates; fall back to `context` itself for a caller that hands
    # this function an already-flat dict directly (e.g. `_build_now_ctx()`
    # output, or a hand-built test context with no `segment_flags` key).
    flags = context.get("segment_flags")
    if not isinstance(flags, dict):
        flags = context
    closed = [e for e in targets if not _symbol_exchange_open(e, flags, params.get("tradingsymbol") or params.get("symbol"))]
    if not closed:
        return True, ""
    return False, (
        f"exchange{'es' if len(closed) > 1 else ''} closed: "
        f"{', '.join(sorted(set(closed)))}"
    )


class _HandlerRef(NamedTuple):
    """Deferred (module, attr) reference to an action handler.

    Registries store NAMES, not function objects, and `_resolve_handler`
    re-resolves the attribute off the live module on every single call
    (never cached). This is deliberate: every existing dispatch test
    patches a handler via `unittest.mock.patch("<module>.<attr>", ...)`
    — the same pattern the original per-call
    `from <module> import <attr>` lazy-import satisfied. Binding the
    function object into the registry once at build time would capture
    a stale pre-patch reference that `patch()` could no longer reach,
    silently breaking those tests (and any future one written the same
    way). `swallow_errors` is only meaningful for `_NOOP_ACTION_HANDLERS`
    entries — see `_al_run_noop_handler`.
    """
    module: str
    attr: str
    swallow_errors: bool = False


def _resolve_handler(ref: _HandlerRef):
    """Resolve a `_HandlerRef` to its current callable, read fresh each call."""
    mod = sys.modules.get(ref.module) or importlib.import_module(ref.module)
    return getattr(mod, ref.attr)


# action_type → live (mode-3) broker handler. `chase_close` and
# `chase_close_positions` are a deliberate alias — both route to the
# same positions-sweep handler.
_LIVE_ACTION_HANDLERS: dict[str, _HandlerRef] = {
    # "order"/"place_order" — order/place_order unification Phase A
    # (2026-10): both names resolve to the exact same handler. "order" is
    # the canonical name the frontend compiler emits going forward;
    # "place_order" stays accepted (CLI backward-compat typing + any
    # already-stored Agent.actions JSON predating the backfill
    # migration). Never remove "place_order" here without a separate,
    # explicitly-confirmed Phase B.
    "order":                 _HandlerRef("backend.api.algo.actions_live", "_action_place_order"),
    "place_order":           _HandlerRef("backend.api.algo.actions_live", "_action_place_order"),
    "close_position":        _HandlerRef("backend.api.algo.actions_live", "_action_live_close_position"),
    "modify_order":          _HandlerRef("backend.api.algo.actions_live", "_action_live_modify_order"),
    "cancel_order":          _HandlerRef("backend.api.algo.actions_live", "_action_live_cancel_order"),
    "cancel_all_orders":     _HandlerRef("backend.api.algo.actions_live", "_action_live_cancel_all_orders"),
    "chase_close":           _HandlerRef("backend.api.algo.actions_live", "_action_live_chase_close_positions"),
    "chase_close_positions": _HandlerRef("backend.api.algo.actions_live", "_action_live_chase_close_positions"),
    "expiry_auto_close":     _HandlerRef("backend.api.algo.actions_live", "_action_live_expiry_auto_close"),
    "expiry_close_cycle":    _HandlerRef("backend.api.algo.expiry_close_cycle_action", "action_live_expiry_close_cycle"),
}


# action_type → noop (non-broker) handler. `swallow_errors=False` for
# `send_summary` preserves its EXISTING un-wrapped behavior (an
# exception propagates out of `_al_run_noop_handler` to `execute()`'s
# outer try/except → `_al_action_failed_audit`).
# `swallow_errors=True` for the other four preserves their existing
# wrapped behavior (exception is logged + swallowed, handler returns
# False, `execute()` continues without logging success or failure).
# `chase_close` was REMOVED from this dict (2026-10 cleanup) — it was
# dead code: `chase_close` is in `BROKER_ACTIONS` (above), so
# `_resolve_mode` always routes it to `_LIVE_ACTION_HANDLERS` first;
# this noop entry's own comment admitted reaching it meant
# BROKER_ACTIONS was already misconfigured. Its target function,
# `_action_chase_close` in actions_live.py, was deleted alongside it.
_NOOP_ACTION_HANDLERS: dict[str, _HandlerRef] = {
    "send_summary":     _HandlerRef("backend.api.algo.actions_live", "_action_send_summary", False),
    # send_market_status (Item 3, 2026-10-22) — mirrors send_summary's
    # wiring exactly (alert-sending side effect, no broker call), so it
    # belongs in this table, not _LIVE_ACTION_HANDLERS.
    "send_market_status": _HandlerRef("backend.api.algo.actions_live", "_action_live_send_market_status", False),
    "monitor_order":    _HandlerRef(__name__, "monitor_order", True),
    "deactivate_agent": _HandlerRef(__name__, "deactivate_agent", True),
    "set_flag":         _HandlerRef(__name__, "set_flag", True),
    # "log" (renamed from "emit_log" 2026-10-23 — operator wants simple/
    # small DSL words; zero existing saved Agent rows depended on the old
    # string, confirmed via live DB check on both prod and dev, so this is
    # a clean rename with no migration/alias needed). The dispatch KEY
    # must match the grammar token string exactly — the Python function
    # itself stays named `emit_log` (dotted resolver paths don't have to
    # match their DSL token name, same precedent as help/help_lookup
    # below).
    "log":              _HandlerRef(__name__, "emit_log", True),
    # "help" — read-only catalog introspection, logged at DEBUG only (see
    # `help_lookup`'s own docstring + event_agents.py's structural DEBUG
    # exemption in `_dispatch_agent`). `help` collides with the Python
    # builtin, so the resolver function is named `help_lookup`.
    "help":             _HandlerRef(__name__, "help_lookup", True),
}


async def _dispatch_live_action(agent, action_type: str, params: dict, context: dict) -> None:
    """Route a live-mode action to its broker handler via `_LIVE_ACTION_HANDLERS`.

    Handler names are resolved fresh off their module on every call (see
    `_resolve_handler`). Exceptions bubble to execute()'s outer try/except.

    Sprint 3 (auto-close-short-option plan) `require_release` hold check
    — generic infra, reusable by any future agent, not only the one
    this plan eventually seeds. Deliberately lives INSIDE this function,
    never hoisted into a mode-agnostic part of `execute()`'s loop: this
    function is reached ONLY when `mode == 'live'` (decided one level up
    by `_resolve_mode()`, via `_al_dispatch_by_mode`) — every other mode
    (sim/replay/shadow/paper) never calls this at all. Putting the check
    anywhere else risks the exact bug class the 2026-10-31
    `expiry-day-itm-auto-close` incident was: a safety gate that
    silently never engaged because the code reached it only in the
    wrong mode. `getattr(..., False) is True` (never bare truthiness) —
    a MagicMock test double auto-vivifies a truthy, non-`True` attribute
    on bare access, which this guard must not treat as an opt-in.
    """
    from backend.api.algo.profit_hold import opted_in  # #223: hold params also hold
    if action_type == "close_position" and (getattr(agent, "require_release", False) is True or opted_in(params)):
        from backend.api.algo.actions_live import _al_maybe_stage_agent_close_hold
        await _al_maybe_stage_agent_close_hold(agent, params, context)
        return
    ref = _LIVE_ACTION_HANDLERS.get(action_type)
    if ref is None:
        logger.warning(f"Agent [{agent.slug}]: live action '{action_type}' has no wired handler")
        return
    handler = _resolve_handler(ref)
    await handler(agent, context, params)


async def _al_dispatch_halt_action(agent, action_type: str, params: dict, context: dict) -> None:
    """Sprint 4 (D1) — the HALT branch. Reached ONLY when `_resolve_mode()`
    returned "halt" (prod `execution.halt_live_trading` is on). A pure
    no-op-with-a-record: no `AlgoOrder` row, no broker call, and no
    fall-through to `actions_paper._paper_trade` — the action is logged
    as not-executed and nothing else happens.

    Mirrors `_log_action_success`'s shape (logger line + `log_event`)
    but with its own `action_halted` event type, so the Agents events
    tab can distinguish "fired, halted" from "fired, succeeded".
    """
    halt_flag  = bool(context.get("halt_live_trading"))
    trade_mode = getattr(agent, "trade_mode", "paper")
    logger.info(f"[HALT] Agent [{agent.slug}]: action '{action_type}' not executed "
                f"— halt_live_trading={halt_flag} trade_mode={trade_mode}")
    from backend.api.algo.expiry_readiness import alert_if_expiry_blocked  # #116
    alert_if_expiry_blocked(agent, action_type, context)
    from backend.api.algo.events import log_event
    detail = {
        **params,
        "agent_kind": getattr(agent, "kind", None),
        "action_type": action_type,
        "halt_live_trading": halt_flag,
        "trade_mode": trade_mode,
    }
    await log_event(
        agent, "action_halted", f"[HALT] Action: {action_type}", detail,
        sim_mode=False,
        # Sprint 18 (D5) — this branch is reached ONLY when
        # `_resolve_mode()` already returned "halt" (see this
        # function's own docstring), so the mode is known literally,
        # never re-derived. Without it, a halted-action row persists
        # `mode=NULL`, which coalesces to "live" on every read path —
        # `mode="halt"` would then return nothing for exactly the rows
        # it exists for.
        mode="halt",
    )


async def _al_run_noop_handler(
    agent, action_type: str, params: dict, context: dict,
) -> bool:
    """Execute a single noop (non-broker) action handler via `_NOOP_ACTION_HANDLERS`.

    Returns True on success, False on failure. `send_summary`/`chase_close`
    (ref.swallow_errors=False) are NOT wrapped — an exception propagates
    to the caller, matching their original un-wrapped behavior. The
    remaining handlers (swallow_errors=True) wrap individually, logging
    and returning False on failure, so the outer execute() loop can
    `continue`.
    """
    ref = _NOOP_ACTION_HANDLERS.get(action_type)
    if ref is None:
        logger.warning(f"Agent [{agent.slug}]: unknown action type '{action_type}'")
        return False
    handler = _resolve_handler(ref)
    if not ref.swallow_errors:
        await handler(context, params)
        return True
    try:
        await handler(context, params)
        return True
    except Exception as e:
        logger.error(f"Agent [{agent.slug}]: {action_type} failed: {e}")
        return False


async def _dispatch_noop_action(agent, action_type: str, params: dict, context: dict) -> bool:
    """Route a noop-mode (non-broker) action to its handler.

    Returns True when the action completed successfully and the caller
    should proceed to log action_success.  Returns False when the handler
    raised an internally-swallowed exception — in that case the caller
    must `continue` (skip success logging) to match the original semantics
    where each inner try/except did `continue` on failure.

    All imports are lazy to preserve the existing circular-import pattern.
    """
    return await _al_run_noop_handler(agent, action_type, params, context)


async def _log_action_success(
    agent, action_type: str, params: dict, tag: str, sim_mode: bool,
    mode: "str | None" = None,
) -> None:
    """Log a successful action dispatch: logger line + log_event + optional audit.

    `mode` (2026-12-05, Sprint 18, D5) — the caller's ALREADY-RESOLVED
    bare execution-mode word (`execute()`'s own loop computes it once
    per action, right alongside `tag`, before either `_al_dispatch_by_
    mode()` or this function is ever reached), forwarded unmodified to
    `log_event()`. `None` (the default) leaves `log_event()`'s own
    sim_mode/replay_mode fallback in charge — see that function's
    docstring.
    """
    logger.info(f"{tag}Agent [{agent.slug}]: action '{action_type}' completed")
    from backend.api.algo.events import log_event
    # agent_kind rides on the persisted AgentEvent.detail (not just the
    # emit_log return value or raw logger line, both of which are
    # discarded by execute() before reaching here) so LogPanel's
    # Agents-tab kind filter has real data from the row `agent` already
    # carries — no new param/context threading needed, `agent.kind` is
    # already in hand at this call site.
    detail = {**params, "agent_kind": getattr(agent, "kind", None)}
    await log_event(agent, "action_success", f"{tag}Action: {action_type}",
                    detail, sim_mode=sim_mode, mode=mode)
    # Audit trail for every agent-triggered action that mutates state.
    # Skipped when sim — sim_mode actions are already isolated in their own
    # logs + don't touch real broker / DB state beyond agent_events.
    if not sim_mode:
        try:
            from backend.api.audit import write_audit_event
            _sym = (params.get("symbol") or params.get("tradingsymbol") or "")
            _acct = (params.get("account") or "")
            write_audit_event(
                category="agent.action",
                action=f"AGENT_{action_type.upper()}",
                actor_username=f"agent:{agent.slug}",
                actor_role="system",
                target_type="agent",
                target_id=str(agent.id) if getattr(agent, "id", None) else None,
                summary=(f"{tag}{action_type} {_sym} acct={_acct}".strip())[:1000],
                status_code=200,
            )
        except Exception as _aud_e:
            logger.debug(f"agent action audit skipped: {_aud_e}")


async def _al_action_failed_audit(
    agent, action_type: str, params: dict, tag: str, sim_mode: bool, exc: Exception,
    mode: "str | None" = None,
) -> None:
    """Log action_failed event + optional audit trail (fire-and-forget).

    `mode` (2026-12-05, Sprint 18, D5) — same already-resolved bare
    execution-mode word `_log_action_success()` accepts; see that
    function's docstring.
    """
    logger.error(f"{tag}Agent [{agent.slug}]: action '{action_type}' failed: {exc}")
    from backend.api.algo.events import log_event
    detail = {**params, "agent_kind": getattr(agent, "kind", None)}
    await log_event(agent, "action_failed",
                    f"{tag}Action: {action_type} — {exc}",
                    detail, sim_mode=sim_mode, mode=mode)
    if sim_mode:
        return
    try:
        from backend.api.audit import write_audit_event
        write_audit_event(
            category="agent.action",
            action=f"AGENT_{action_type.upper()}_FAILED",
            actor_username=f"agent:{agent.slug}",
            actor_role="system",
            target_type="agent",
            target_id=str(agent.id) if getattr(agent, "id", None) else None,
            summary=f"{tag}{action_type} failed: {exc}"[:1000],
            status_code=500,
        )
    except Exception:
        pass


async def _al_dispatch_by_mode(
    agent, mode: str, action_type: str, params: dict, context: dict,
) -> bool:
    """Dispatch one action to the appropriate mode handler.

    Returns True when the action succeeded and action_success should be
    logged.  Returns False when a noop handler failed, OR when mode is
    "halt" (Sprint 4, D1 — logged via its own `action_halted` event,
    never a success) and the loop should `continue` (success NOT
    logged).  Raises on hard errors so the outer try/except can log
    action_failed.
    """
    from backend.api.algo.actions_sim import (
        _sim_paper_trade, _replay_paper_trade, _shadow_trade,
    )
    from backend.api.algo.actions_paper import _paper_trade

    if mode == "sim":
        await _sim_paper_trade(agent, action_type, params, context)
    elif mode == "replay":
        await _replay_paper_trade(agent, action_type, params, context)
    elif mode == "halt":
        # Sprint 4 (D1) — prod kill switch. Logged, never executed: no
        # AlgoOrder row, no broker call, no fall-through to
        # `_paper_trade`. Returns False so `execute()`'s caller skips
        # `_log_action_success` (the halt handler already logged its own
        # `action_halted` event) and `continue`s to the next action —
        # same "False means already handled, don't double-log" contract
        # the noop branch below uses.
        await _al_dispatch_halt_action(agent, action_type, params, context)
        return False
    elif mode == "shadow":
        await _shadow_trade(agent, action_type, params, context)
    elif mode == "paper":
        await _paper_trade(agent, action_type, params, context)
    elif mode == "live":
        # Real broker path. Only reached on main AND with
        # execution.paper_trading_mode = False (navbar LIVE).
        await _dispatch_live_action(agent, action_type, params, context)
    else:  # 'noop' — non-broker action
        return await _dispatch_noop_action(agent, action_type, params, context)
    return True


# Fields that represent a COUNT (lots/contracts), not a continuous price or
# percentage. `order_fields.yaml`'s shared catalog types every numeric
# field identically as plain `"number"` — `qty` and `price` share the
# exact same shape — so this int-vs-float distinction cannot be read off
# the schema itself. Hand-maintained here instead: these are the two field
# names (across place_order/modify_order's params_schema) that represent a
# literal order quantity. A non-integer expression result landing on one
# of these is a real defect (half a lot/contract is meaningless), so it is
# rejected rather than silently truncated — see `resolve_action_params`.
_INTEGER_ONLY_PARAM_KEYS = frozenset({"qty", "new_qty"})


# ═══════════════════════════════════════════════════════════════════════════
#  Matched-row binding (Sprint 16 — bare-NAME action params, DO-clause fan-out)
# ═══════════════════════════════════════════════════════════════════════════
#
# Marker shape, FINAL (coordinate with the CLI compiler on the frontend):
# a bare NAME written inside a DO-clause action call (e.g.
# `close_position(account=account_id, symbol=symbol)`) compiles to a
# single-key dict `{"$row": "<exposed_column_name>"}` as that param's
# stored JSON value — never a plain string (a plain string is, and stays,
# a literal value; a literal string value colliding with an exposed
# column's spelling, e.g. a literal `account="account_id"`, must never be
# misread as a row-reference). `<exposed_column_name>` is one of Sprint 15's
# per-scope exposed names (`grammar.EXPOSED_COLUMNS` / `exposed_columns_
# for_scope()`), e.g. `account_id`, `symbol`, `qty` — the SAME vocabulary
# the WHEN-clause's dot-access already uses, never the raw DataFrame
# column name. `$` is the established "this is a reference, not a literal"
# sigil already used elsewhere in this grammar (`$ref:` in
# agent_grammar.yaml's own schema authoring). The marker is recognised
# ONLY as a bare, top-level, SINGLE-KEY param value (`_is_row_ref_marker`)
# — never nested inside a larger object-literal param (a different,
# unrelated feature) — so a legitimate multi-key object value can never
# be misread as a row reference.
#
# Scope resolution uses the MATCHED LEAF's own scope
# (`context["_matched_row_scope"]`, set per fan-out execution from that
# specific match entry's `scope` key — see agent_evaluator.py's
# `_eval_leaf`), never a single "the agent's scope" — a condition tree
# can legally combine leaves across different scopes (e.g. an `any[]` of
# a `positions.total` leaf and a `positions.any_acct` leaf), so there is
# no single well-defined "agent scope" to resolve against in general.
#
# Compile-time guard (frontend CLI, not enforced here — this module is
# the runtime backstop only): a `$row` reference is a compile error when
# ANY leaf in the condition tree is scoped `*.total` (aggregate — single
# TOTAL row, `account='TOTAL'`, no real per-row identity; this module
# always fails closed on it at runtime — see TestAggregateRowRefFailsClosed)
# — or when the referenced exposed name isn't present on EVERY leaf scope
# in the tree. `watchlist.*` scopes are a SEPARATE case worth calling out
# explicitly: their `account` column holds the WATCHLIST NAME ('Default',
# 'Markets', …), not a real trading account (`grammar.py`'s own
# `_WATCHLIST_COLUMNS` comment) — `exposed_columns_for_scope('watchlist.*')`
# deliberately has NO `account_id` key (only `watchlist_name`), so
# `$row:account_id` under a watchlist leaf already fails closed here via
# the ordinary "not an exposed column for this scope" path, with no
# special-case needed. Still worth a compile-time rejection on the
# frontend too (a watchlist row has no qty/account suitable for an
# order-placing DO action at all, `$row:symbol` included) — but the
# runtime backstop here is already safe without it.
#
# Resolved by `resolve_row_ref_params()` below, called from `execute()`
# BEFORE the exchange-open gate and before `resolve_action_params()`'s
# expression evaluator — so a $row-bound `symbol`/`account` is a real
# string by the time anything else inspects `params`. Resolution reads
# `context["_matched_row"]` (the matched entry's full `row` dict) and
# `context["_matched_row_scope"]` (that entry's `scope` token, used to
# look up the exposed-column schema) — both set once per fan-out
# execution by `agent_engine._ae_dispatch_survivor_entry`.
#
# Fails CLOSED, never silently to None/"TOTAL": an unresolvable $row
# reference (no row bound for this execution, or the name isn't exposed
# for this scope — e.g. `symbol` under an aggregate `positions.total`
# scope, which carries no per-symbol identity) returns a non-None error
# string; `execute()` skips that one action (same treatment as the
# existing exchange-closed gate) and logs an `action_skipped` event
# rather than placing an order with a wrong/blank field. The CLI's own
# compile-time guard (frontend) is expected to reject this case before
# it is ever saved, but this is the runtime backstop.
def _is_row_ref_marker(v: Any) -> bool:
    """True iff `v` is EXACTLY the single-key marker dict
    `{"$row": "<name>"}` — a single-key check, not merely "contains
    '$row'", so a legitimate multi-key object-literal param value (a
    different, unrelated feature) is never misread as a row-reference
    marker. `$row` is reserved ONLY as a bare top-level param value in
    this exact shape, never nested inside a larger object literal."""
    return isinstance(v, dict) and len(v) == 1 and "$row" in v


def resolve_row_ref_params(params: dict, context: dict) -> tuple[dict, str | None]:
    """Resolve `{"$row": "<exposed_name>"}` markers in `params` against
    `context["_matched_row"]` / `context["_matched_row_scope"]`.

    Returns `(resolved_params, error)`. `error` is `None` on success
    (including the common case of no markers present at all — a true
    no-op, byte-identical `params` returned, for every agent that
    doesn't use this feature). On failure, returns the ORIGINAL
    (unresolved) `params` alongside a short human-readable reason —
    callers must not dispatch the action when `error` is not None.
    """
    if not isinstance(params, dict) or not params:
        return params, None
    if not any(_is_row_ref_marker(v) for v in params.values()):
        return params, None

    row = context.get("_matched_row")
    if row is None:
        return params, (
            "action references matched-row data ($row) but no row is "
            "bound for this execution"
        )
    scope_tok = context.get("_matched_row_scope")
    exposed = exposed_columns_for_scope(scope_tok) if scope_tok else {}

    resolved = dict(params)
    for key, value in params.items():
        if not _is_row_ref_marker(value):
            continue
        exposed_name = value["$row"]
        col = exposed.get(exposed_name)
        if not col:
            return params, (
                f"'{exposed_name}' is not an exposed column for scope "
                f"'{scope_tok}'"
            )
        val = _native_row_value(row.get(col["from_column"]))
        if val is None or (isinstance(val, float) and val != val):  # None or NaN
            return params, (
                f"'{exposed_name}' is missing (None/NaN) on the matched "
                f"row for scope '{scope_tok}'"
            )
        resolved[key] = val
    return resolved, None


# ═══════════════════════════════════════════════════════════════════════════
#  GIVEN binding reference ($given) — Part 2 of the RamboQL GIVEN upgrade
# ═══════════════════════════════════════════════════════════════════════════
#
# Marker shape, parallel to `$row` above: `{"$given": "<name>"}` as a
# single-key, top-level param value. Compiled by the frontend CLI
# (separate change) when a `DO` action param references an
# OPERATOR-BASED `GIVEN` binding by bare name (e.g.
# `DO order(..., tag=msg_txt)` where `GIVEN msg_txt = "Loss: " + p`) —
# a PURE-ALIAS GIVEN binding (no operator) keeps compiling to a plain
# literal/text substitution exactly as before, so never produces this
# marker.
#
# Resolved against `context["given"][agent.id]` — the per-agent
# bindings dict `agent_engine._cycle_evaluate_given_bindings` computed
# once this tick, BEFORE this agent's condition was even evaluated (see
# that function's own docstring for the per-agent-key isolation
# rationale: `context` is shared across every agent in a cycle).
#
# Fails CLOSED like `$row`: a name absent from this agent's bindings
# (binding never defined, or its own evaluation failed/was skipped this
# tick — e.g. the per-row-scope Phase-1 limitation, or an upstream
# ExprError) returns a non-None error string; `execute()` skips that one
# action rather than dispatching a broker call with a missing/blank
# field.
def _is_given_ref_marker(v: Any) -> bool:
    """True iff `v` is EXACTLY the single-key marker dict
    `{"$given": "<name>"}` — mirrors `_is_row_ref_marker`'s single-key
    check so a legitimate multi-key object-literal param value is never
    misread as a GIVEN reference."""
    return isinstance(v, dict) and len(v) == 1 and "$given" in v


def resolve_given_ref_params(params: dict, agent, context: dict) -> tuple[dict, str | None]:
    """Resolve `{"$given": "<name>"}` markers in `params` against
    `context["given"][agent.id]`.

    Returns `(resolved_params, error)` — same contract as
    `resolve_row_ref_params`: `error` is `None` on success (including
    the common no-markers-present case, a true no-op returning `params`
    unchanged), and a short human-readable reason on failure. Callers
    must not dispatch the action when `error` is not `None`.
    """
    if not isinstance(params, dict) or not params:
        return params, None
    if not any(_is_given_ref_marker(v) for v in params.values()):
        return params, None

    agent_id = getattr(agent, "id", None)
    bindings = (context.get("given") or {}).get(agent_id)
    if bindings is None:
        bindings = {}

    resolved = dict(params)
    for key, value in params.items():
        if not _is_given_ref_marker(value):
            continue
        name_raw = value["$given"]
        # The frontend compiler always lowercases a $given reference (a
        # binding's own `name` field preserves the operator's original
        # typed case, but every REFERENCE to it is `.toLowerCase()`'d) —
        # `agent_engine._cycle_evaluate_given_bindings` stores under
        # `name.lower()` for exactly this reason; lowercase here too.
        name = name_raw.lower() if isinstance(name_raw, str) else name_raw
        if name not in bindings:
            return params, (
                f"GIVEN label '{name}' did not resolve to a value this tick"
            )
        val = bindings[name]
        if val is None:
            return params, (
                f"GIVEN label '{name}' resolved to None (missing data) "
                f"this tick"
            )
        resolved[key] = val
    return resolved, None


def _native_row_value(v: Any) -> Any:
    """Convert a pandas/numpy scalar (the real shape `row.to_dict()`
    produces, e.g. `numpy.int64`/`numpy.float64`) to a native Python
    type via `.item()`. `json.dumps` (log_event, order-write payloads)
    rejects numpy scalars outright, so this must run before a $row-
    resolved value is placed into `params`. Strings/bytes are excluded
    even though they don't have `.item()` normally — defensive, in case
    a future pandas dtype ever added one. Any other type (including
    None/NaN, which the caller checks separately) passes through
    unchanged."""
    if isinstance(v, (str, bytes)):
        return v
    item = getattr(v, "item", None)
    if callable(item):
        try:
            return item()
        except Exception:
            return v
    return v


def resolve_action_params(action_type: str, params: dict, context: dict) -> dict:
    """
    Resolve any expression-string param values for this action into real
    numbers/booleans via `expr_eval.eval_expr`, before the action is
    dispatched to its sim/paper/live/noop handler.

    Activation rule (zero-sigil, zero behavior change for every existing
    agent): a param is expression-evaluated **iff all three** hold:
      (a) the action's params_schema entry for that key has
          `token_ref_ok: true`
      (b) that entry's `type` is `"number"` or `"boolean"` (never
          `"string"`/`"enum"` — keeps fields like `account`/`symbol` safe
          even if one of them ever carries a stale `token_ref_ok` flag)
      (c) the actual value in `params` for that key is a Python `str`

    Any value that is already a native JSON number/bool is left
    COMPLETELY UNTOUCHED — every currently-seeded agent stores native JSON
    numbers/bools, never expression strings, so this is a true no-op for
    all existing agents.

    Namespace scope (deliberately narrow): only sibling keys already
    present as literal `int`/`float`/`bool` values in the SAME action's
    own `params` dict, in the dict's natural iteration order.
    Cross-action / condition-match-value binding is explicitly out of
    scope for this phase.

    Returns a NEW dict (`dict(params)` with only the resolved keys
    overwritten) — never mutates `params` in place, since it may be the
    same object backing the agent's ORM row.
    """
    if not isinstance(params, dict) or not params:
        return params

    schema = get_action_params_schema(action_type)
    if not schema:
        return params

    resolved = dict(params)
    for key, spec in schema.items():
        if not _is_expr_eligible_param(spec, params.get(key)):
            continue
        resolved[key] = _resolve_one_expr_param(action_type, key, spec, params)

    return resolved


def _is_expr_eligible_param(spec: Any, value: Any) -> bool:
    """The 3-part activation rule from `resolve_action_params`'s own
    docstring, split out as its own predicate: schema entry opts in via
    `token_ref_ok`, is typed number/boolean, and the actual value is a
    `str` (a native JSON number/bool is left untouched)."""
    if not isinstance(spec, dict) or not spec.get("token_ref_ok"):
        return False
    if spec.get("type") not in ("number", "boolean"):
        return False
    return isinstance(value, str)


def _resolve_one_expr_param(action_type: str, key: str, spec: dict, params: dict) -> Any:
    """Evaluate `params[key]`'s expression string and coerce it to match
    `spec['type']`. Raises `ExprError` on any failure — malformed
    expression, wrong result type, or (for the integer-only keys) a
    non-whole-number result."""
    value = params[key]
    namespace = {
        k: v for k, v in params.items()
        if k != key and isinstance(v, (int, float, bool))
    }
    try:
        result = eval_expr(value, namespace)
    except ExprError:
        raise
    except Exception as e:  # defense in depth — eval_expr itself only
        # ever raises ExprError, but never let anything else escape.
        raise ExprError(f"error resolving {action_type}.{key}: {e}") from e

    return _coerce_expr_result(action_type, key, spec.get("type"), result)


def _coerce_expr_result(action_type: str, key: str, field_type: str, result: Any) -> Any:
    # `bool` is an `int` subclass in Python — check it BEFORE the numeric
    # check so a relational/logical expression ("a==b") landing on a
    # numeric field never silently becomes qty=1/qty=0.
    if field_type == "boolean":
        if not isinstance(result, bool):
            raise ExprError(
                f"{action_type}.{key}: expression must evaluate to a "
                f"boolean, got {type(result).__name__}"
            )
        return result

    # field_type == "number"
    if isinstance(result, bool):
        raise ExprError(
            f"{action_type}.{key}: expression evaluated to a "
            f"boolean, not a number — refusing to coerce to 0/1"
        )
    if not isinstance(result, (int, float)):
        raise ExprError(
            f"{action_type}.{key}: expression must evaluate to a "
            f"number, got {type(result).__name__}"
        )
    if key in _INTEGER_ONLY_PARAM_KEYS and isinstance(result, float):
        if not result.is_integer():
            raise ExprError(
                f"{action_type}.{key}: expression must evaluate to "
                f"a whole number, got {result}"
            )
        return int(result)
    return result


async def _al_log_action_skipped(
    agent, action_type: str, params: dict, reason: str, tag: str,
    sim_mode: bool, *, level: str = "info", mode: "str | None" = None,
) -> None:
    """Shared `action_skipped` audit-log write for `execute()`'s two skip
    gates ($row resolution failure, exchange-closed gate) — kept as one
    helper so both call sites log identically and `execute()` stays
    below the radon complexity gate.

    `mode` (2026-12-05, Sprint 18, D5) — the caller's own `mode` local
    (already resolved before either skip gate runs — see `execute()`'s
    own loop), forwarded unmodified to `log_event()`.
    """
    log_fn = logger.warning if level == "warning" else logger.info
    log_fn(f"{tag}Agent [{agent.slug}]: skipping action '{action_type}' — {reason}")
    try:
        from backend.api.algo.events import log_event
        await log_event(
            agent, "action_skipped",
            f"{tag}Action {action_type} skipped: {reason}",
            {"action_type": action_type, "params": params, "skip_reason": reason,
             "agent_kind": getattr(agent, "kind", None)},
            sim_mode=sim_mode, mode=mode,
        )
    except Exception as e:
        logger.warning(f"action_skipped log_event failed: {e}")


_HALT_MEMO_KEY = "_halt_live_trading_memo"
"""Context key for a per-dispatch-event memo dict (audit-1/F7).

Installed ONLY by `agent_engine._ae_dispatch_survivor_entry`, as a
fresh empty dict, at the start of its own per-entry processing, and
removed again (in a `finally`) once that one entry's processing is
fully done — including any `execute()` fan-out calls. `resolve_halt_
once()` below reads/writes `context[_HALT_MEMO_KEY]["value"]` when a
memo is present, so `execute()` and `agent_engine._resolve_agent_mode_
bare()` share exactly ONE fresh `execution.halt_live_trading` read for
THIS ONE agent-action fire.

audit-2/G4 amendment — "exactly ONE fresh read for this one agent-
action fire" is still true for the single-execution path and for row
0 of a Sprint 16 `$row` fan-out (`agent_engine._ae_dispatch_actions`),
but NOT for row 1+ of a multi-row fan-out: `_ae_dispatch_actions`
deliberately gives each row AFTER the first its own fresh, independent
memo dict (never this shared one), so a later row's `resolve_halt_
once()` call always pays for a new DB round-trip rather than reusing a
value that may have gone stale while an EARLIER row's `execute()` call
was busy with a real, possibly slow, broker round-trip. See `_ae_
dispatch_actions`'s own fan-out loop comment for the full rationale —
this is a deliberate, narrower exception to the "one memo, one read"
rule above, not a violation of it: it exists because the batch's rich
alert (`_v2_send_rich_alert`, computed once, before this loop, over the
WHOLE entry's matches) was never "about" any one row past the first
anyway, so there is no promise left to keep for rows 1+ — only the
staleness gap to close.

Scoping the memo to one entry (not the whole `run_cycle()` tick, which
shares the SAME outer `context` dict across every agent evaluated that
tick — `_cycle_dispatch_survivors` passes the identical `context`
object to every entry in `pending_dispatches`) is deliberate and load-
bearing: a tick-wide cache would let agent B's dispatch (and its
`execute()` halt-gating decision) silently reuse agent A's earlier
read, even if the flag flipped between A's and B's fires — exactly
the kind of two-different-moments disagreement this fix exists to
close, just moved from "alert vs. dispatch of the SAME agent" to
"agent A vs. agent B". A `context` with no memo installed (a direct
unit-test call to `execute()`/`_resolve_agent_mode_bare()`, or the
preamble side-effecting-action path, `_cycle_dispatch_preamble_entry`,
which has no sibling alert-tag call for the SAME fire to agree with)
always does its own independent fresh read — exactly the pre-fix
behaviour, byte for byte, including the "no wasted DB read when there
is genuinely nothing to report" optimisation (`_v2_send_rich_alert`'s
own `RICH_ALERT_NOTHING_TO_REPORT` early return, BEFORE it ever
computes a mode tag — this helper is never even called on that path,
memo or no memo).

audit-2/P1-2 amendment — the G4 amendment above closes the staleness
gap ACROSS rows of a fan-out; it does not touch the staleness gap
WITHIN one row's own `execute()` call when that row's agent has TWO OR
MORE broker-hitting actions in its `DO` chain (e.g. `close_position(
...); place_order(...)` — a "roll" pattern). Before this amendment,
`execute()` resolved halt exactly ONCE, before its `for action in
actions` loop, and every action in the chain shared that one value —
so a chain's SECOND action dispatched against a value read before the
FIRST action (which can itself run a real, slow broker round-trip, via
`chase_order()`) even started. Fixed in `execute()` itself (not here):
action 0 of any chain still resolves via whatever memo this call was
handed (this constant's own one-memo-per-fire contract, including G4's
row-0-vs-rows-1+ distinction, is completely unchanged), but every
action AFTER the first gets an independent fresh read via `resolve_
halt_once({})` — a brand-new, memo-free dict, so the read is always
fresh and `context[_HALT_MEMO_KEY]` itself (and whatever memo object it
references, which `execute()` does not own and must never mutate — see
`execute()`'s own comment) is never touched for that extra read. The
two axes (row and action) compose independently: a fan-out row's own
memo source (G4) decides only where that row's ACTION 0 reads from;
every action after the first, in every row, always re-reads fresh,
regardless of which row it belongs to."""


async def resolve_halt_once(context: dict, *, sim_mode: bool = False,
                             replay_mode: bool = False) -> bool:
    """Resolve `execution.halt_live_trading`, reusing an in-flight
    per-dispatch-event memo (see `_HALT_MEMO_KEY`'s own docstring)
    when one is present on `context`, so `execute()` (decides the
    REAL dispatch outcome: does the action really get halted or does
    it really go live) and `agent_engine._resolve_agent_mode_bare()`
    (feeds the rich-alert mode tag) agree on the IDENTICAL value for
    one agent-action fire — never two independent `get_bool_fresh()`
    calls at two different moments that could disagree on a flag flip
    in between (audit-1/F7's confirmed finding).

    Gating mirrors `_resolve_agent_mode_bare()`'s own gate (skip
    entirely when `sim_mode`/`replay_mode` is set — the eventual mode
    is "sim"/"replay" regardless of halt either way — or on dev,
    where `_resolve_mode()` never reaches the halt check at all)
    rather than `execute()`'s own slightly looser one (unconditional
    on `is_prod_branch()`, even under sim/replay on prod): that
    difference can never cause the two sides to disagree, since
    `_resolve_mode()` checks sim_mode/replay_mode FIRST, before ever
    looking at halt.

    When no memo is present on `context` (see `_HALT_MEMO_KEY`'s own
    docstring for exactly which call sites that is), this always does
    its own fresh read — identical to the pre-fix behaviour.
    """
    if sim_mode or replay_mode:
        return False
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        return False
    memo = context.get(_HALT_MEMO_KEY)
    if memo is not None and "value" in memo:
        return memo["value"]
    from backend.shared.helpers.settings import get_bool_fresh
    value = await get_bool_fresh("execution.halt_live_trading", False)
    if memo is not None:
        memo["value"] = value
    return value


def _owe(refusals: Ledger, index: str, action_type: str, led: Ledger) -> None:
    from backend.api.algo.agent_engine_refusal import owed
    due, contracts = owed(action_type, led)
    if due:
        refusals.retry[index] = contracts


@at_action_level
async def execute(agent, actions: list, context: dict):
    """
    Execute action chain sequentially. Every broker-hitting action
    routes through `_resolve_mode` to pick sim / paper / live / halt
    (Sprint 4, D1 — prod kill switch) / shadow; the non-broker actions
    (send_summary, emit_log, set_flag, …) run as-is regardless of mode.

    Args:
        agent: Agent DB row
        actions: list of action dicts from agent.actions
        context: market data context (sim_mode flag routes to sim path;
                 df_positions used by paper-mode chase expansion)
    """
    sim_mode = bool(context.get("sim_mode"))
    # Sprint G, Task 3 — thread the firing agent's `kind` (cycle/bracket/
    # template/alert, …) into context BEFORE any handler dispatch, so a
    # non-broker handler like `emit_log` can tag its own log line/record
    # with which kind fired it (e.g. for a future LogPanel kind-filter).
    # `context` here is always a fresh per-call dict (agent_engine.py's
    # `_ae_dispatch_actions` builds `action_ctx = dict(context)` once per
    # agent/match before calling `execute()`), so mutating it in place is
    # safe and never leaks across agents or cycles. Field name is
    # `agent_kind`, deliberately distinct from any bare `kind` key that
    # might already exist in context, to avoid a silent collision.
    context["agent_kind"] = getattr(agent, "kind", None)
    # 2026-11-03: the real firing agent's identity (every alert names its agent).
    # `action_send_summary.py` threads these into `send_summary()` so a
    # DO-clause `send_summary()` call is credited to the REAL agent that
    # fired it, never a hardcoded placeholder.
    context["agent_id"] = getattr(agent, "id", None)
    context["agent_name"] = getattr(agent, "name", None)
    # Sprint 4 (D1) — read the prod kill switch, via the read-through
    # `get_bool_fresh()` so a flag flip is visible immediately rather
    # than only after THIS process's settings cache happens to reload.
    # This system requires exactly one API worker process
    # (`ramboq_api.service` runs `--workers 1`); the read-through here
    # is deliberately safe at any worker count regardless, but the
    # background-task scheduler (no leader election), `chase.py`'s
    # in-process kill-store and the per-process circuit-breaker
    # counters are NOT — multi-worker remains unsupported without
    # further work. `_resolve_mode()` stays sync and reads this context
    # key — see its own docstring. Dev is skipped entirely (no DB
    # round-trip): dev's `_resolve_mode()` returns "paper" or "shadow"
    # (Sprint 8) before the halt check is ever reached — that check sits
    # on the prod-only side of the `is_prod_branch()` split inside
    # `_resolve_mode()` — so the flag would never be consulted there
    # anyway.
    #
    # audit-1/F7 fix — the FIRST action's read delegates to the shared
    # `resolve_halt_once()` (see its own docstring, and `_HALT_MEMO_
    # KEY`'s, for the full rationale) instead of reading fresh inline.
    # When `agent_engine._ae_dispatch_survivor_entry` has installed a
    # per-entry memo on `context` AND `agent_engine.
    # _resolve_agent_mode_bare()` already ran for this SAME entry (the
    # normal live path — the alert's mode tag is computed BEFORE this
    # call), this reuses that ALREADY-resolved value rather than paying
    # for a second, independent DB round-trip that could observe a
    # different one if the flag flipped in between. Gating (`is_prod_
    # branch()`, unconditional on sim/replay) is unchanged from before
    # this fix — only the source of the value changed, never when/
    # whether this reads at all.
    #
    # audit-2/P1-2 fix — this read used to happen exactly ONCE per
    # `execute()` call, before the `for action in actions` loop, with
    # EVERY action in the chain sharing that one value. That was safe
    # for a single-action chain, but a chain with two or more broker-
    # hitting actions (e.g. `close_position(...); place_order(...)` — a
    # "roll" pattern) could run its first action's own real broker call
    # (`chase_order()` can take real wall-clock seconds-to-minutes) and
    # then dispatch its SECOND action against a halt value read before
    # the first action even started — the same staleness gap audit-2/G4
    # closed across fan-out rows, reopened here across actions within
    # ONE row's own chain. Fix: action 0 keeps the single shared read
    # above (unchanged — it still shares whatever memo this call was
    # handed, per `_HALT_MEMO_KEY`'s one-memo-per-fire contract,
    # including G4's row-0-vs-rows-1+ distinction). Every action AFTER
    # the first gets its own independent fresh read, via `resolve_halt_
    # once({})` — a brand-new, memo-free dict passed in place of
    # `context`, so the call can never read OR write `context[_HALT_
    # MEMO_KEY]`. This is deliberate: `execute()` does not own
    # `context` (callers reuse it — e.g. `_resolve_agent_mode_bare()`'s
    # memo, or a direct caller that keeps its own `context` across
    # several `execute()` calls), so writing into its memo in place
    # would leak this chain's mid-chain re-read into a LATER, unrelated
    # `execute()` call sharing the same memo object — reopening audit-
    # 1/F7's cross-agent staleness bug from the opposite direction.
    # Keyed on the loop's own action index, not on how many actions
    # actually dispatched — an action skipped by the exchange gate (or
    # by a $row/$given resolution failure) below still advances the
    # index, so the NEXT real action still gets a fresh read exactly as
    # if the skipped one had dispatched.
    from backend.shared.helpers.utils import is_prod_branch
    _prod_branch = is_prod_branch()
    if _prod_branch:
        context["halt_live_trading"] = await resolve_halt_once(context)
    refusals = Ledger(parent=current_ledger(),  # #224: this chain's position refusals
                      only=getattr(current_ledger(), "only", None))
    plan = context.get("_retry_plan")  # #224: a retry runs only what was refused
    for action_index, action in enumerate(actions):
        if plan is not None and str(action_index) not in plan:
            continue
        if action_index > 0 and _prod_branch:
            context["halt_live_trading"] = await resolve_halt_once({})
        action_type = action.get("type", "")
        params = action.get("params", {})
        mode = _resolve_mode(action_type, agent, context)
        tag  = mode_prefix(mode)

        # ── Sprint 16 — matched-row ($row) binding ──────────────────
        # Resolved FIRST, before the exchange gate (which needs the real
        # symbol/account) and before resolve_action_params()'s expression
        # evaluator. A true no-op for every pre-existing agent (no $row
        # markers in params) — see resolve_row_ref_params()'s docstring
        # for the marker shape and fail-closed contract.
        params, row_ref_error = resolve_row_ref_params(params, context)
        if row_ref_error:
            await _al_log_action_skipped(
                agent, action_type, params, row_ref_error, tag, sim_mode,
                level="warning", mode=mode,
            )
            continue

        # ── GIVEN binding ($given) reference — Part 2 ───────────────
        # Resolved right alongside $row, for the same reason: before the
        # exchange gate (which needs the real symbol/account/price) and
        # before resolve_action_params()'s expression evaluator. A true
        # no-op for every agent without an operator-based GIVEN binding
        # referenced in its DO params — see resolve_given_ref_params()'s
        # docstring for the marker shape and fail-closed contract.
        params, given_ref_error = resolve_given_ref_params(params, agent, context)
        if given_ref_error:
            await _al_log_action_skipped(
                agent, action_type, params, given_ref_error, tag, sim_mode,
                level="warning", mode=mode,
            )
            continue

        # ── Phase 23 — per-order exchange-open gate ────────────────
        # Skip broker-touching actions when the target symbol's
        # exchange segment is closed. Applies to BOTH paper and live
        # (paper is meant to mirror live; Kite would reject anyway).
        # Sim/replay bypass — they drive their own clock.
        allowed, reason = _exchange_gate_passes(action_type, params, context)
        if not allowed:
            await _al_log_action_skipped(
                agent, action_type, params, reason, tag, sim_mode, mode=mode,
            )
            continue

        if refusals.refused and action_type in ("order", "place_order"):
            if refusals.refused == refusals.foreign:  # never alone after its own close
                refusals.retry[str(action_index)] = None
            await _al_log_action_skipped(
                agent, action_type, params, "an earlier action in this chain was refused",
                tag, sim_mode, level="warning", mode=mode)
            continue

        try:
            params = resolve_action_params(action_type, params, context)
            with ledger(refusals, only=(plan or {}).get(str(action_index))) as led:
                try:
                    ok = await _al_dispatch_by_mode(agent, mode, action_type, params, context)
                finally:
                    if led.foreign:
                        _owe(refusals, str(action_index), action_type, led)
            if not ok or led.blocked:  # refused: already logged as skipped
                continue
            await _log_action_success(agent, action_type, params, tag, sim_mode, mode=mode)
        except Exception as e:
            await _al_action_failed_audit(agent, action_type, params, tag, sim_mode, e, mode=mode)
            continue
    if refusals.retry and current_ledger():
        current_ledger().retry.update(refusals.retry)


async def _write_live_order(agent, action_type: str, resolved: dict,
                            broker_order_id: str | None = None,
                            status: str = "OPEN",
                            detail_suffix: str = "", product: str | None = None, intent: str | None = None) -> int | None:
    """
    Persist one AlgoOrder(mode='live') row.  Returns the row id.

    Defined here (not in actions_live.py) so that test patches on
    ``backend.api.algo.actions._write_live_order`` intercept calls
    originating from _action_live_close_position and
    _action_live_chase_close_positions, which import this function
    lazily from this module at call time.
    """
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder

    account  = str(resolved.get("account", ""))
    symbol   = str(resolved.get("symbol", ""))
    side     = str(resolved.get("side", "SELL"))
    qty      = int(resolved.get("qty") or 0)
    price    = resolved.get("price")
    exchange = exch_or_default(resolved.get("exchange"))

    price_str = f"@₹{price:,.2f}" if price is not None else "@MARKET"
    detail = (f"{agent.slug} → {action_type}: {side} {qty} "
              f"{symbol} {price_str} · acct={account}"
              + (f" · {detail_suffix}" if detail_suffix else ""))
    logger.warning(f"[LIVE] {detail}")

    try:
        async with async_session() as s:
            row = AlgoOrder(
                account=account, symbol=symbol, exchange=exchange,
                transaction_type=side, quantity=qty,
                initial_price=(float(price) if price is not None else None),
                status=status, engine="live", mode="live",
                agent_id=getattr(agent, "id", None), **({"product": product} if product else {}), **({"intent": intent} if intent else {}),
                # P1 fix (2026-10): persist the same "agent:{slug}" origin
                # string already used transiently for alert labels
                # (actions_live.py's send_order_failure_alert(source=...)
                # calls) so OrderCard.svelte's "origin:" chip (which reads
                # AlgoOrder.source) can actually distinguish an agent-fired
                # live order from a manual one — before this fix `source`
                # was never set here, so it stayed NULL forever. Matches
                # the existing non-colliding `f"agent:{slug}"` shape (see
                # models.py's `source` column docstring for the full
                # ticket/basket/chase/... taxonomy this is additive to).
                # Truncated to the column's own String(32) width — some
                # seeded slugs (e.g. "expiry-day-commodity-itm-auto-close",
                # 35 chars) exceed 32 chars once prefixed with "agent:",
                # which would otherwise fail the INSERT outright for
                # exactly the auto-close agents that fire this path most.
                source=f"agent:{getattr(agent, 'slug', action_type)}"[:32],
                broker_order_id=broker_order_id or "",
                detail=detail,
            )
            s.add(row)
            await s.commit()
            row_id = row.id
        try:
            from backend.api.algo.order_events import write_event
            spawn_retained(write_event(
                row_id, "agent_trigger",
                f"{getattr(agent, 'slug', '?')}: {action_type}",
            ))
        except Exception:
            pass
        return row_id
    except Exception as e:
        logger.error(f"[LIVE] AlgoOrder write failed for {action_type}: {e}")
        return None


# ═══════════════════════════════════════════════════════════════════════════
#  Non-broker noop action handlers (monitor_order / deactivate_agent /
#  set_flag / emit_log / help_lookup) — RELOCATED to
#  backend/api/algo/grammar_tokens/ (Wave 1 of the DSL-token-unification
#  plan, Part A — actions). Re-imported immediately below, in the
#  existing backward-compatible re-export block, so every
#  `from backend.api.algo.actions import monitor_order` /
#  `patch("backend.api.algo.actions.emit_log", ...)` call site, and every
#  `_HandlerRef(__name__, "emit_log", True)` entry in
#  `_NOOP_ACTION_HANDLERS` above, keeps resolving unchanged. See
#  grammar_tokens/action_monitor_order.py, action_deactivate_agent.py,
#  action_set_flag.py, action_log.py (emit_log), action_help.py
#  (help_lookup).
# ═══════════════════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════════════════
#  Re-exports for backwards-compatible imports and patch() paths
#
#  Any external module doing:
#      from backend.api.algo.actions import run_preflight
#  or patching:
#      patch("backend.api.algo.actions.run_preflight", ...)
#  will resolve correctly via these re-exports.
# ═══════════════════════════════════════════════════════════════════════════

from backend.api.algo.actions_preflight import (  # noqa: E402
    run_preflight,
    diagnose_live_failure,
    _live_positions_in_scope,
    _basket_margin_validate,
    _preflight_validate_lots,
    _preflight_validate_account,
    _preflight_build_basket_orders,
    _preflight_leg_required,
    _preflight_parse_basket_margin,
    _preflight_check_segment,
    _preflight_check_qty_freeze,
    _preflight_resolve_available_margin,
    _preflight_margin_shortfall_fix_qty,
    _preflight_handle_positive_margin,
    _preflight_check_margin,
)

from backend.api.algo.actions_sim import (  # noqa: E402
    _sim_prices_for,
    _sim_positions_in_scope,
    _write_sim_order,
    _sim_paper_trade,
    _replay_paper_trade,
    _shadow_trade,
)

from backend.api.algo.actions_paper import (  # noqa: E402
    _write_paper_order,
    _paper_trade,
)

from backend.api.algo.actions_live import (  # noqa: E402
    _action_send_summary,
    _fetch_ltp,
    _action_place_order,
    _action_live_close_position,
    _action_live_modify_order,
    _action_live_cancel_order,
    _action_live_cancel_all_orders,
    _action_live_chase_close_positions,
    _action_live_expiry_auto_close,
)

# Non-broker noop action handlers — relocated to grammar_tokens/ (Wave 1,
# DSL-token-unification plan, Part A). Re-exported here so `_NOOP_ACTION_
# HANDLERS`' `_HandlerRef(__name__, "emit_log", True)`-style entries (which
# resolve via `getattr(sys.modules["backend.api.algo.actions"], ...)`) keep
# resolving unchanged, and so every existing
# `patch("backend.api.algo.actions.emit_log", ...)` / `from
# backend.api.algo.actions import help_lookup` call site in the test suite
# needs no change.
from backend.api.algo.grammar_tokens.action_monitor_order import monitor_order  # noqa: E402
from backend.api.algo.grammar_tokens.action_deactivate_agent import deactivate_agent  # noqa: E402
from backend.api.algo.grammar_tokens.action_set_flag import set_flag  # noqa: E402
from backend.api.algo.grammar_tokens.action_log import emit_log  # noqa: E402
from backend.api.algo.grammar_tokens.action_help import (  # noqa: E402
    help_lookup,
    _help_resolve_callable,
    _help_reflect,
)
