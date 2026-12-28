"""
Agent Engine — evaluates all active agents using Conditions → Alerts → Actions pipeline.

Called from background.py every refresh cycle with market data context.
Each agent's condition tree is evaluated. If triggered, alerts are dispatched
through configured channels and optional actions are executed.

The engine handles cooldown, state transitions, and WebSocket broadcasts.
"""

import asyncio
import html
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update

from backend.api.algo.events import dispatch, log_event, EvalResult
from backend.api.algo.actions import execute, _is_row_ref_marker
from backend.api.algo.agent_evaluator import (
    Context as V2Context, evaluate as v2_evaluate, windowed_rate,
    _resolve_metric_fn,
)
from backend.api.algo.expr_eval import eval_expr, ExprError
from backend.api.algo.grammar_registry import REGISTRY
from backend.api.database import async_session
from backend.api.models import Agent
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import config as app_config
import backend.shared.exchanges as _shared_exchanges

logger = get_logger(__name__)

from backend.api.algo.agent_engine_windows import (
    _EXCHANGE_TO_SEGMENT,
    _segment_for_exchange,
    _ae_cur_min_in_window,
    _in_blackout_window,
    _fire_at_window_active,
    _v2_baseline_live,
    _ae_pick_window,
    _ae_resolve_matched_window,
    _ae_special_sessions_today,
    _ae_had_session_today,
    _ae_minutes_until,
    _ae_segment_flags,
)
from backend.api.algo.agent_engine_latch import (
    _ORDERED_OPS_WORSE_DIR,
    _V2_REARM_BAND,
    _latch_key,
    _v2_recovered_past_band,
    _v2_leaf_should_fire,
    is_grammar_tree,
    _v2_build_evalresult,
    _v2_dedup_exact_matches,
)
from backend.api.algo.agent_engine_dispatch_helpers import (
    _ae_fanout_matches,
    _ae_is_aggregate_match,
    _ae_row_identity,
    _ae_actions_use_row_ref,
    _TIER_RANK,
    _ae_has_actions,
    _ae_topic_winner,
    _ae_suppressed_in_group,
    _compute_topic_suppression,
    _ae_detail_json_nan_safe,
)
from backend.api.algo.agent_engine_preamble import (
    _PREAMBLE_EVERY_CYCLE_TYPES,
    _cycle_agent_is_preamble_only,
    _cycle_preamble_has_once_entries,
    _cycle_preamble_entry_is_cooldown_gated,
    _cycle_preamble_has_cooldown_gated_entries,
    _PreambleAlertAgentView,
)
from backend.api.algo.agent_engine_cycle_gates import (
    _cycle_should_skip_schedule,
    _cycle_in_cooldown,
    _cycle_apply_debounce,
    _initial_shadow_remaining,
    _cycle_shadow_lifespan_exhausted,
    _cycle_shadow_lifespan_decrement,
    _cycle_compute_post_fire_status,
)


# ═══════════════════════════════════════════════════════════════════════════
#  Per-key re-alert latch (fixes #5, #7, #8, #9 + deploy-survival)
# ═══════════════════════════════════════════════════════════════════════════
#
# REPLACES the old per-AGENT `_V2_LAST_ALERT` latch, which mixed units
# across leaves (a ₹ day_val leaf's magnitude always dominated a %/min
# rate leaf's — fix #8), used the wrong (global, not per-agent) cooldown
# for rate agents (fix #8), had no re-arm hysteresis so a value
# oscillating around the threshold spammed repeat fires (fix #9), never
# escalated for a monotonically-worsening breach (fix #9), and unlatched
# on ANY no-match tick even when that tick's "no match" was really a
# fetch timeout/failure/empty-frame masking the true state, not a real
# recovery (fix #5).
#
# Keyed by (agent_slug, metric, scope, account) — one independent latch
# per LEAF per ACCOUNT, so a ₹ leaf and a %/min leaf on the same agent
# never influence each other's re-fire timing, and one account's
# recovery never re-arms a DIFFERENT account's still-breaching leaf.
_V2_LATCH: dict[tuple, dict] = {}   # key -> {'ts': datetime, 'val': float}
_V2_LAST_RESET_DATE = None

# Cold-start hydration guard (deploy-survival — see "Also fold in" in the
# alerts audit plan). `_V2_LATCH` is in-memory and this app redeploys on
# every push to main; without hydration, every deploy would re-fire every
# currently-latched standing breach the moment its DB-level cooldown
# status naturally elapses post-restart. Set True on the FIRST attempt
# (success or failure) so a DB hiccup never retries every tick.
_V2_LATCH_HYDRATED = False
_V2_HYDRATE_FAILS = 0   # GAP-38: failed hydration attempts; retried each cycle up to _V2_HYDRATE_MAX_TRIES
_V2_HYDRATE_MAX_TRIES = 5


def _maybe_reset_v2_state(today, *, live: bool = True):
    """Wipe v2 latch state once per new trading day.

    `live=False` (sim/replay cycles) makes this a complete no-op — a
    sim/replay run passes its OWN simulated/historical `now.date()`
    (e.g. a historical backtest date, or a scenario date far from
    today), which would otherwise compare unequal to the real
    `_V2_LAST_RESET_DATE` set by `_v2_hydrate_latch()` and wipe the
    just-hydrated LIVE latch on the very next sim/replay tick. Only a
    real live cycle may mutate `_V2_LAST_RESET_DATE` / trigger THIS
    function's wholesale `_V2_LATCH.clear()`.

    This function is only ONE of two places `_V2_LATCH` can be mutated
    — the other is the per-key recovery/escalation-gate store selection
    in `_ae_cycle_eval_and_buffer` / `_cycle_maybe_buffer_fire`, which
    has its OWN separate `sim_mode or replay_mode` guard (store
    selection, not this function's `live` flag) routing sim/replay
    reads+writes to the isolated `alert_state['_sim_latch']` instead.
    Both guards must hold for "a sim/replay tick never touches the live
    latch" to actually be true system-wide."""
    global _V2_LAST_RESET_DATE
    if not live:
        return
    if _V2_LAST_RESET_DATE != today:
        _V2_LAST_RESET_DATE = today
        _V2_LATCH.clear()











def _v2_apply_recovery(agent, observations: list, *, store: dict | None = None) -> None:
    """Clear per-key latches for rows that were OBSERVED to have
    recovered past the hysteresis re-arm band this tick (fix #9). A key
    that's simply absent from `observations` (fetch timeout/failure/
    masked-empty frame) is left untouched — never treated as recovered
    (fix #5). MUST run on every tick the agent is evaluated, regardless
    of whether it produced any matches this tick — a fully-recovered
    agent (matches == []) is exactly the case that needs its latches
    cleared, so this is called unconditionally, not gated on `matches`
    being non-empty (unlike `_v2_apply_escalation_gate` below).

    `store` defaults to the module-level `_V2_LATCH`; sim runs pass an
    isolated per-run dict instead (see `_v2_apply_escalation_gate`).

    2026-12 diagnostic fix: logs an INFO line (never `_DISPATCH_LOGGER` —
    this must never itself become alert-shaped, per this module's own
    invariant that a delivery/state trace is never alert-shaped) every
    time a latch is actually popped here, so a future re-fire on the
    same key can be diagnosed after the fact as either a genuine
    recover-then-re-breach or a latch bug, rather than being unprovable
    either way. INFO, not DEBUG, because `logging.file_log_level` /
    `logging.console_log_level` default to INFO and `log.db_min_level`
    (log_store.py, feeds `log_events`) also defaults to INFO — a DEBUG
    line here would be silently dropped by every handler on an
    unmodified prod/dev config, defeating the whole point of this fix
    (being able to diagnose a re-fire after the fact without first
    having had to lower the log level before the incident happened).
    This matches this module's own existing precedent for a routine,
    non-alert-worthy per-process state change (e.g. the latch-hydration
    line just above, `_v2_hydrate_latch`) — a latch recovery clearing is
    comparatively rare (only once a breach has already fired and then
    resolved), so this does not carry the per-tick volume concern a
    truly high-frequency trace would. Pure logging addition — no change
    to when or whether a latch actually clears."""
    if store is None:
        store = _V2_LATCH
    agent_slug = agent.slug
    for obs in observations:
        if obs.get('fired'):
            continue
        key = _latch_key(agent_slug, obs)
        if key in store and _v2_recovered_past_band(obs):
            store.pop(key, None)
            logger.info(
                "[ALERT-LATCH] recovery cleared: agent=%s metric=%s scope=%s "
                "key=%s value=%s",
                agent_slug, key[1], key[2], key[3], obs.get('value'),
            )


def _v2_apply_escalation_gate(agent, matches: list, now,
                              cooldown_min: float, *, store: dict | None = None) -> list:
    """Filter `matches` down to the subset whose per-key latch gate
    (`_v2_leaf_should_fire`) says this is a genuinely new/worse breach
    (fixes #8/#9). Keys that pass have their latch updated to
    (now, value). Call `_v2_apply_recovery` FIRST (same tick) so a key
    that just recovered doesn't wrongly inherit stale escalation state.

    `store` defaults to the module-level `_V2_LATCH` (the live-engine
    latch). Callers running a simulator tick MUST pass an isolated
    per-run dict instead — writing sim fires into the live latch would
    corrupt real re-alert timing for the rest of the trading session.

    Returns the filtered matches — empty ⇒ nothing about this tick's
    breach is new enough to fire, even though `matches` (the raw
    breaching rows) may be non-empty.
    """
    if store is None:
        store = _V2_LATCH
    agent_slug = agent.slug
    effective = []
    for m in matches:
        if _v2_leaf_should_fire(agent_slug, m, now, cooldown_min, store):
            effective.append(m)
            store[_latch_key(agent_slug, m)] = {'ts': now, 'val': m.get('value')}
    return effective


def _hydrate_latch_from_rows(rows, today) -> None:
    """Pure helper — populate `_V2_LATCH` from (slug, detail_json,
    timestamp) tuples. Rows must be pre-sorted ascending by timestamp so
    a later row naturally overwrites an earlier one for the same key.
    Rows whose IST calendar date isn't `today` are skipped — the daily
    reset (`_maybe_reset_v2_state`) wipes the latch at day-start, so a
    stale prior-day entry must never survive into hydration. Split out
    from `_v2_hydrate_latch` (the DB-querying wrapper) so this can be
    unit-tested with plain tuples — no DB session needed.

    Rows carrying `detail['replay_mode'] = True` are also skipped — replay
    ticks are logged with `sim_mode=False` (deliberately distinct from
    real sim runs), so the SQL-level `AgentEvent.sim_mode.is_(False)`
    hydration query filter alone does not exclude them; this is the
    Python-side backstop that does (see `_v2_build_evalresult` /
    `_ae_dispatch_suppressed_entry`, which stamp the marker at write time).

    Hydrates from `detail['latched_matches']`, NOT `detail['matches']`
    (2026-10 fix). `matches` is the full raw breaching list for a tick —
    it can include leaves that were still gated by
    `_v2_apply_escalation_gate` (cooldown not elapsed / not escalated
    enough) on a tick that nonetheless dispatched because some OTHER
    leaf on the same agent passed the gate. Hydrating from the raw list
    would latch a gated leaf's worse, not-yet-actioned value/timestamp
    instead of its true last-fired one, delaying or masking real
    re-alerts after a restart. `latched_matches` carries only the
    subset that actually updated `_V2_LATCH` on the live path that
    tick, so replaying it in ascending timestamp order reconstructs the
    exact same latch state the live engine would have. Falls back to
    `matches` for rows written before this fix (no `latched_matches`
    key present)."""
    import json as _json
    from zoneinfo import ZoneInfo
    _ist = ZoneInfo("Asia/Kolkata")
    for slug, detail_raw, ts in rows:
        if ts is None or not detail_raw:
            continue
        if ts.astimezone(_ist).date() != today:
            continue
        try:
            detail = _json.loads(detail_raw) if isinstance(detail_raw, str) else detail_raw
        except Exception:
            continue
        if detail.get('replay_mode'):
            continue
        latched = detail.get('latched_matches')
        if latched is None:
            latched = detail.get('matches') or []
        for m in latched:
            if m.get('value') is None:
                continue
            _V2_LATCH[_latch_key(slug, m)] = {'ts': ts, 'val': m.get('value')}


async def _v2_hydrate_latch() -> None:
    """Cold-start hydration of `_V2_LATCH` from today's `agent_events`
    rows — the deploy-survival fix ("Also fold in", alerts audit plan).

    Persistence choice: reuses the EXISTING `agent_events` table instead
    of adding a new DB column. Every fire — survivor or suppressed
    (fix #7 makes suppressed fires also record a latch) — already writes
    its full match list (metric/scope/account/value) into
    `agent_events.detail` via `events.dispatch()`/`log_event()`, so no
    schema change or migration is required. `_cycle_in_cooldown`'s DB
    `status`/`last_triggered_at` columns were considered as the reuse
    target instead, but they are agent-level-only (one timestamp per
    agent) and cannot represent this per-(metric, scope, account)
    hysteresis state, so `agent_events` — which already carries
    everything the latch needs, per-row — is the lower-duplication
    choice. Runs once per process; guarded so a DB hiccup never retries
    every tick (worst case: this process starts cold, same as before
    this fix existed). GAP-38: a failed attempt is retried on the next cycle
    (up to `_V2_HYDRATE_MAX_TRIES`), so a DB hiccup no longer leaves the latch
    cold for the whole process."""
    global _V2_LATCH_HYDRATED, _V2_HYDRATE_FAILS, _V2_LAST_RESET_DATE
    if _V2_LATCH_HYDRATED:
        return
    try:
        from backend.api.models import AgentEvent
        from backend.shared.helpers.date_time_utils import timestamp_indian
        _now_ist = timestamp_indian()
        today = _now_ist.date()
        # 2026-09-28: SQL-level date bound (was an unbounded scan of all
        # agent_events); the Python filter in _hydrate_latch_from_rows stays
        # the correctness backstop (it also excludes replay_mode rows).
        _ist_midnight = _now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
        async with async_session() as session:
            result = await session.execute(
                select(Agent.slug, AgentEvent.detail, AgentEvent.timestamp)
                .join(AgentEvent, AgentEvent.agent_id == Agent.id)
                .where(AgentEvent.event_type.in_(('triggered', 'triggered_suppressed')))
                # sim/replay fires must never hydrate the LIVE latch — a
                # sim run that happened to fire the same (agent, metric,
                # scope, account) key would otherwise poison the real
                # latch on the next live restart.
                .where(AgentEvent.sim_mode.is_(False))
                .where(AgentEvent.timestamp >= _ist_midnight)
                .order_by(AgentEvent.timestamp.asc())
            )
            rows = result.all()
        _hydrate_latch_from_rows(rows, today=today)
        # Set the reset-date tracker HERE, at the point hydration
        # completes — not left at its None default. _maybe_reset_v2_state
        # runs unconditionally on every live cycle's first agent
        # (_V2_LAST_RESET_DATE starts None), and without this line it
        # would see today != None on the very first post-hydration tick
        # and immediately wipe the _V2_LATCH we just restored, silently
        # undoing the entire deploy-survival fix. Stays correct across a
        # midnight rollover during a long-running process too — the
        # normal _maybe_reset_v2_state day-boundary check still fires
        # tomorrow off this same tracker.
        _V2_LAST_RESET_DATE = today
        _V2_LATCH_HYDRATED = True
        logger.info(f"Agent engine: v2 latch hydrated from agent_events — {len(_V2_LATCH)} keys")
    except Exception as e:
        _V2_HYDRATE_FAILS += 1
        _V2_LATCH_HYDRATED = _V2_HYDRATE_FAILS >= _V2_HYDRATE_MAX_TRIES
        logger.warning(f"Agent engine: v2 latch hydration failed (attempt {_V2_HYDRATE_FAILS}; "
                       f"{'starting cold' if _V2_LATCH_HYDRATED else 'retrying next cycle'}): {e}")

# P&L-history / theoretical-baseline helpers live in agent_engine_pnl_history
from backend.api.algo.agent_engine_pnl_history import (  # noqa: F401
    _PNL_HISTORY_CAP,
    _v2_positions_pct_raw,
    _update_pnl_history,
    _UNDERLYING_THEO_BASELINE_KEY,
    _theo_baseline_reconciles,
    _capture_opt_leg_baseline,
    _capture_leg_theo_baseline,
    _ae_sum_positions_partial_outage,
    _update_underlying_theo_baseline,
    _update_underlying_pnl_history,
    _PORTFOLIO_THEO_TOTAL_COMPOSITION_KEY,
    _portfolio_theo_total_composition,
    _update_portfolio_theo_total_history,
    _PORTFOLIO_DIVERGENCE_TOTAL_COMPOSITION_KEY,
    _update_portfolio_divergence_total_history,
    _ae_dispatch_divergence_total_history_writer,
    _LIVE_THEO_DAILY_LOSS_CACHE,
    _publish_live_theo_daily_loss,
    get_live_theoretical_daily_loss,
)


# ---------------------------------------------------------------------------
# v2 condition-tree helpers
# ---------------------------------------------------------------------------







def _symbol_exchange_open(exchange: str, ctx: dict) -> bool:
    """Phase 23 — return True if the exchange's market segment is
    currently open. `ctx` is the dict emitted by `_build_context`
    — it carries flat `nse_open` / `mcx_open` flags, NOT a nested
    `segments` list.

    Mapping:
      equity-segment exchanges (NSE/BSE/NFO/BFO/CDS/BCD) → ctx['nse_open']
      commodity-segment exchanges (MCX/NCO)              → ctx['mcx_open']
      unknown exchange → False (never wrongly allow)
      known exchange but the key is genuinely ABSENT from `ctx` → False
      *and* a CRITICAL log line, never a quiet False (missing-vs-zero
      convention — see CLAUDE.md). A caller handing this function a
      context that was never actually built via `_build_context()` (or
      its `segment_flags` mirror) means we genuinely don't know whether
      the exchange is open; failing closed is still the safe choice for
      a real-money gate, but a silent fail-closed here is exactly what
      let `_exchange_gate_passes` block a live expiry auto-close for 3
      straight cycles on 2026-11-27 while MCX was genuinely open, with
      only a routine INFO `action_skipped` line to show for it — see
      that function's own fix comment for the root cause this guards
      against recurring in some other, not-yet-found caller.

    Pure function — no DB / broker calls. Designed to be called from
    the action layer, the ticket route, and the MCP gated paths
    without any per-call setup cost.
    """
    seg_name = _segment_for_exchange(exchange)
    if not seg_name:
        return False
    if not isinstance(ctx, dict):
        return False
    if ctx.get("schedule_known") is False:
        logger.critical(
            f"[EXCHANGE-GATE-NO-SCHEDULE] exchange_schedule not loaded, so a closed "
            f"override for {exchange!r} cannot be ruled out; blocking")
        return False
    overrides = ctx.get("market_override_open") or {}
    if exchange.upper() in overrides:  # #142: rule override for this exchange
        return overrides[exchange.upper()]
    key = "nse_open" if seg_name == "equity" else "mcx_open"
    # CDS/BCD trade 09:00-17:00 (hours_group "currency"), not equity hours.
    # A ctx without `cds_open` (hand-built / pre-2026-12-16) falls back to
    # the equity flag — the previous behaviour — never to a quiet False.
    if (_shared_exchanges.hours_group_for_exchange(exchange) == "currency"
            and "cds_open" in ctx):
        key = "cds_open"
    if key not in ctx:
        logger.critical(
            f"[EXCHANGE-GATE-MISSING-KEY] _symbol_exchange_open({exchange!r}): "
            f"ctx has no {key!r} key — caller did not pass a context "
            f"built via _build_context()/segment_flags, so whether "
            f"{exchange} is open is genuinely UNKNOWN, not confirmed "
            f"closed. Failing closed rather than guessing; this must "
            f"not happen for any real caller — see this function's own "
            f"docstring for the 2026-11-27 incident this guards against."
        )
        return False
    return bool(ctx.get(key))


def _build_now_ctx() -> dict:
    """Build a fresh market-state context for the CURRENT wall-clock
    time. Used by the ticket route + MCP gated paths where we don't
    have a pre-built engine context. Reuses `_build_context` so the
    result is identical to what `run_cycle` sees on the same tick.

    `now` MUST be IST (Asia/Kolkata) — _build_context's hours_start /
    hours_end values are IST times of day, and `now.replace(hour=…)`
    keeps the original tz. Passing a UTC `now` would silently shift
    every comparison by 5h30m and erroneously report MCX (09:00–23:30
    IST) as closed for IST hours 09–14 (= UTC 03:30–08:30). The
    background engine path uses `timestamp_indian()` for exactly this
    reason; this helper now mirrors that contract.
    """
    from backend.shared.helpers.date_time_utils import timestamp_indian
    return _build_context(timestamp_indian())


# Back-compat alias used by callers that imported the old name.
_segments_now = _build_now_ctx


async def _prewarm_special_sessions_for_exchange(exchange: str) -> None:
    """Await the DB-backed special-sessions read for `exchange`'s holiday
    calendar BEFORE calling the sync `_build_now_ctx()` (2026-10-20 fix,
    closes the cold-cache gap for the call sites that use it — see
    `fetch_special_sessions_async`'s docstring in broker_apis.py).

    Callers (all `async def`, all able to `await` this): `orders_place.py`'s
    ticket market-hours gate, `orders_basket.py`'s per-leg gate, and
    `chase.py`'s chase-start gate. (The former `template_attach.py` caller
    no longer exists — that module was removed with the Bracket/
    Template/GTT removal, T3.1-T3.4, 2026-11.)

    `market_lifecycle.poll()` (item 1, 2026-10-20) does NOT call this
    helper, deliberately — it resolves `holiday_exchange` via
    `_segment_for_exchange()`, which for the synthesized `cds` segment
    entry resolves to `"NSE"`, not the raw `"CDS"` key
    `_exchange_is_open()` later looks up via `fetch_special_sessions`.
    `poll()` instead awaits `fetch_special_sessions_async(segment["exchange"])`
    directly, per segment, guaranteeing the warmed key always matches the
    key that will be read.

    Best-effort: resolves the exchange's `holiday_exchange` (e.g. "NFO"→"NSE",
    "MCX"/"NCO"→"MCX") the same way `_ae_segment_flags` does, then awaits
    `fetch_special_sessions_async` for it. Any failure (unknown exchange, bad
    config, DB error) is swallowed — this is purely a cache pre-warm; the
    caller's subsequent `_build_now_ctx()` call still runs its existing,
    already-correct fallback behaviour either way.
    """
    try:
        from backend.api.helpers import exchange_clock
        from backend.brokers.broker_apis import fetch_special_sessions_async
        from backend.shared.helpers.utils import config as _cfg

        await exchange_clock.refresh()  # #142: schedule edits reach the order gate
        seg_name = _segment_for_exchange(exchange)
        if not seg_name:
            return
        seg_cfg = (_cfg.get("market_segments", {}) or {}).get(seg_name, {}) or {}
        holiday_exchange = seg_cfg.get("holiday_exchange", "NSE")
        await fetch_special_sessions_async(holiday_exchange)
    except Exception as e:
        # warning (not debug, 2026-10-20 fix) — a persistent failure here
        # silently turns off the evening-closed-holiday gate for the
        # caller's subsequent sync _build_now_ctx() call; must be visible
        # at default log level, not opt-in debug.
        logger.warning(f"_prewarm_special_sessions_for_exchange({exchange}) failed: {e}")












# ─── v2 rich-body Telegram + email ────────────────────────────────────────
#
# For v2 agents we bypass the generic dispatch() body and use the same
# narrow-mobile Telegram format + coloured HTML email table that the legacy
# alert_utils engine already produces. Keeping the user-facing shape
# consistent across both engines makes parity testing trivial — the
# operator can spot-diff two messages and only care about the agent slug.


# rich-alert row/enrichment helpers live in agent_engine_rich_alert
from backend.api.algo.agent_engine_rich_alert import (  # noqa: F401
    _v2_format_threshold,
    _ae_holdings_pct,
    _ae_funds_pnl,
    _THEORETICAL_LOSS_METRICS,
    _v2_extract_pnl_fields,
    _v2_underlying_breakdown,
    _v2_static_rate_enrichment,
    _v2_expiry_detail_for_row,
    _v2_derive_section,
    _V2_REMINDER_METRIC_LABELS,
    _V2_EXPIRY_DAY_METRICS,
    _v2_reminder_only_line,
    _v2_expiry_account_lines,
    _v2_expiry_exchange_section,
    _v2_expiry_context_shim,
    _v2_expiry_scan_and_render,
    _v2_expiry_no_action_fallback,
    _v2_expiry_preclose_alert_section,
    _v2_expiry_morning_preview,
    _v2_derive_kind,
    _v2_enrich_position_alert,
    _v2_match_to_alertrow,
    _ae_sort_alert_rows,
    _ae_group_alert_rows,
    _ae_sim_notify_suppressed,
    _v2_rich_alert_custom_message,
    _v2_exit_tp_short_option_sibling_lines,
    _v2_exit_tp_short_option_enrichment,
    _v2_expiry_risk_alert_enrichment,
    _V2_PRECLOSE_EXCHANGE_BY_SLUG,
    _v2_reminder_line_with_expiry_breakdown,
)


RICH_ALERT_NOTHING_TO_REPORT = "nothing_to_report"
"""Sentinel return value for `_v2_send_rich_alert()` — distinct from
both `True` (a real rich alert was sent) and `False` (nothing was
sent, but the caller's own generic `dispatch()` fallback is the real
delivery path, e.g. the explicit-alert agent shape). Means: there was
genuinely nothing to report this cycle (the expiry pre-close alert's
own empty-scan case, 2026-11-30, extended the same day to the
itm-auto-close pair — see `_V2_PRECLOSE_EXCHANGE_BY_SLUG`) — the caller
(`_ae_dispatch_survivor_entry`) must skip EVERYTHING alert-shaped for
this fire: the generic `dispatch()` call (which would otherwise still
emit a log-channel `alert_event="breach"` record via
`_emit_breach_record` plus an `AgentEvent` "triggered" row via
`_log_event`) AND the `broadcast_fn('agent_alert', ...)` UI feed.
`True`'s existing "skip telegram/email/ntfy only, let log/_log_event/
broadcast still run" behavior is WRONG for this case — it would just
move the same "nothing to close" noise to the Alerts tab, the log
channel and the live UI feed instead of silencing it. DB status/
cooldown bookkeeping (which runs before any of this) is UNCHANGED
either way — see `_v2_expiry_preclose_alert_section`'s own docstring
for why that's the correct, no-new-state-machinery choice."""


async def _v2_send_rich_alert(agent, matches, now, sim_mode: bool = False,
                              context: dict | None = None, eval_result=None,
                              replay_mode: bool = False):
    """
    Render the v2 alert as the same narrow-TG + HTML-table format the legacy
    engine uses, and send through Telegram + email via alert_utils's own
    dispatcher (which already branch-tags and honours is_enabled gates).
    Returns `True` when at least one channel was attempted, `False` when
    nothing was sent but the caller's generic `dispatch()` fallback should
    still run (e.g. the explicit-alert agent shape), or
    `RICH_ALERT_NOTHING_TO_REPORT` when the caller must suppress
    EVERYTHING alert-shaped for this fire — see that sentinel's own
    docstring.

    `context` is the same dict run_cycle passed into the evaluator; we
    surface df_positions + alert_state from it so per-underlying
    breakdown and static-alert rate enrichment can light up. Backward-
    compatible — when context is None each row builds with the bare
    section/scope/kind/pnl/threshold fields and no enrichment.

    `eval_result` (the same `EvalResult` the caller also passes to
    `dispatch()`) lets this function check for an operator-configured
    ALERT `msg=` override BEFORE falling back to the generic kind/
    threshold table — see `_v2_rich_alert_custom_message`'s docstring
    for the bug this closes. `None` (the default, for any caller that
    doesn't have one — e.g. existing tests) disables the override check
    entirely, preserving the exact prior behavior.

    `replay_mode` (2026-10-31) — threaded into `_agent_execution_mode_tag`
    alongside `sim_mode` so a replay-driven alert is tagged `[REPLAY]`
    instead of looking identical to a real live breach. Does not affect
    suppression (`_ae_sim_notify_suppressed` below still keys on
    `sim_mode` only) — a replay alert still sends, now explicitly
    labeled.
    """
    # Late import avoids the agent_engine → alert_utils cycle at import time.
    from backend.shared.helpers.alert_utils import (
        _tg_alert_body, _email_alert_body,
    )
    from backend.shared.helpers.date_time_utils import timestamp_display

    df_positions = (context or {}).get("df_positions")
    alert_state  = (context or {}).get("alert_state")
    cfg          = _v2_cfg()
    rows = [
        _v2_match_to_alertrow(
            m,
            df_positions=df_positions,
            alert_state=alert_state,
            rate_window_min=cfg['rate_window_min'],
        )
        for m in matches
    ]
    if not rows:
        return False

    # Sort Holdings → Positions → Funds, per-account before TOTAL.
    _ae_sort_alert_rows(rows)

    # Group same-cycle multi-leaf fires for one (section, scope) into one
    # header — run ONCE here, before either renderer sees the data, so
    # Telegram/ntfy (which reuses the Telegram body) and email can never
    # disagree about how a breach with 2+ co-firing leaves is rendered.
    # See _ae_group_alert_rows's own docstring for why the header can't
    # just assume a shared pnl value (it often can't, empirically).
    rows = _ae_group_alert_rows(rows)

    # `simulator.notify_during_run` gate — audit trail is always written;
    # only the noisy outbound channels are suppressed in sim mode.
    if _ae_sim_notify_suppressed(agent, sim_mode):
        return True

    # Operator-configured ALERT msg= override — checked FIRST, before
    # either the "scheduled" special case or the generic kind/threshold
    # table, so an explicit custom message always wins (an operator who
    # set msg= on a scheduled info/low-tier agent still gets THEIR text,
    # not the generic "Scheduled — HH:MM IST" line). See
    # _v2_rich_alert_custom_message's docstring for the bug this fixes.
    custom_message = _v2_rich_alert_custom_message(agent, eval_result, context)
    # Scheduled, notify-only informational agents (market-open-nse) use
    # an always-true `avail_margin >= -999999999` leaf purely to drive
    # their `fire_at_time` gate — there is no real breach to report, so
    # the per-account kind/threshold table is meaningless here (and,
    # pre-fix, actively misleading). Mirrors the exact predicate
    # _cycle_maybe_buffer_fire already uses to override
    # `condition_text` to "Scheduled — HH:MM IST" for the same agents —
    # that text never reached Telegram/email (only the audit log/websocket
    # did), so it's surfaced here too, with the agent's own name, so the
    # operator can tell what the alert is actually about.
    if custom_message:
        tg_body    = custom_message
        email_html = f"<p>{html.escape(custom_message)}</p>"
    elif (getattr(agent, 'fire_at_time', None)
            and getattr(agent, 'tier', 'medium') in ('info', 'low')):
        scheduled_line = f"{agent.name} — Scheduled — {agent.fire_at_time} IST"
        tg_body    = scheduled_line
        email_html = f"<p>{html.escape(scheduled_line)}</p>"
    elif (reminder_line := _v2_reminder_only_line(agent, matches)):
        _reminder_rb = await _v2_reminder_line_with_expiry_breakdown(
            agent, reminder_line, context,
        )
        if _reminder_rb is None:
            # Nothing needs closing for this exchange right now (the
            # expiry pre-close alert's own "skip, don't send a
            # harmless nothing-to-close alert" case — 2026-11-30
            # operator redesign). Return the dedicated sentinel, NOT
            # True — True would only skip telegram/email/ntfy in the
            # caller's generic dispatch() call, while still letting it
            # emit a log-channel "breach" record, an AgentEvent
            # "triggered" row, and an `agent_alert` UI broadcast, which
            # is the same noise moved to different surfaces, not
            # eliminated. No `alert_event="rich_alert"` record is
            # logged either way.
            return RICH_ALERT_NOTHING_TO_REPORT
        tg_body, email_html = _reminder_rb
    else:
        tg_body    = _tg_alert_body(rows)
        email_html = _email_alert_body(rows)
    # `exit-tp-short-option-90` enrichment — appended, never replacing,
    # the generic kind/threshold table above (that table carries the
    # leg's real gain% value against the 90% threshold). Slug-gated,
    # mirroring the `expiry-day-preclose-alert` precedent at this same
    # call site. See `_v2_exit_tp_short_option_enrichment`'s own
    # docstring for why the deadline phrasing is conditional.
    _enrich_slug = getattr(agent, 'slug', None)
    if _enrich_slug == 'exit-tp-short-option-90':
        enrichment = _v2_exit_tp_short_option_enrichment(agent, matches, context)
    elif _enrich_slug in ('expiry-nfo-risk-alert', 'expiry-mcx-risk-alert'):
        # 2026-11-26 (operator: "too many alerts on the previous day of
        # expiry of mcx. need to reduce it. make it informative.") —
        # appended, never replacing, the generic kind/threshold table
        # above. See `_v2_expiry_risk_alert_enrichment`'s own docstring.
        enrichment = _v2_expiry_risk_alert_enrichment(agent, matches, context)
    else:
        enrichment = None
    if enrichment:
        tg_body = f"{tg_body}\n\n{enrichment}"
        email_html = email_html + "".join(
            f"<p>{html.escape(line)}</p>" for line in enrichment.split("\n")
        )
    # Single-line agent tag for the email subject (via subject_detail) —
    # format_notification_header's full output carries an embedded
    # newline (agent line + dual-tz timestamp) which must never reach an
    # email Subject header or ntfy Title HTTP header; take only its
    # first line here. The dispatch_payload layer (alert_utils.py) is
    # where the full header (both lines) lands in the message BODY.
    #
    # 2026-10 audit fix: `format_notification_header`'s first line is
    # "Agent: {name} (#{id})" — but `dispatch_payload`'s own base email
    # prefix (alert_utils.py `_MSG_TYPES['alert']`) is already
    # "RamboQuant Agent: ", and `_email_message` concatenates
    # `email_prefix_full + subject_detail` with no separator, so using
    # the full header line here produced a duplicated
    # "RamboQuant Agent: Agent: {name} (#{id})" subject. Strip the
    # leading "Agent: " from THIS call site's own result only —
    # `format_notification_header` itself is unchanged (other callers,
    # e.g. the Telegram/email BODY line, want the full "Agent: " label
    # and are unaffected).
    from backend.shared.helpers.alert_utils import format_notification_header
    _subject_header_line = format_notification_header(agent.name, agent.id).splitlines()[0]
    subject = (_subject_header_line[len("Agent: "):]
               if _subject_header_line.startswith("Agent: ")
               else _subject_header_line)
    mode_tag   = await _agent_execution_mode_tag(
        agent, sim_mode=sim_mode, replay_mode=replay_mode, context=context,
    )
    # 2026-11-06 fix (operator-approved, source/alert-agent/trigger redesign) —
    # the log CALL ITSELF now carries the firing agent's real tier as its
    # Python logging level, not a hardcoded logger.info(...), so the new
    # trailing log-level tag (event_agents.py:_agent_tag_line, 4th slot)
    # reads e.g. "#critical" for a critical-tier breach instead of always
    # "#info" — matching the approved template. `tier` -> level: critical
    # ->CRITICAL, high->ERROR, medium->WARNING, low/info->INFO (never
    # DEBUG — LogStoreHandler's own floor is INFO; a DEBUG record would
    # never reach the dispatch pipeline at all, silently dropping the
    # alert). `self_alerted=True` is REQUIRED alongside this: ERROR_AGENT
    # (event_agents.py:ERROR_AGENT) is a blanket catch-all matching any
    # tag="error"/min_level="ERROR" record, and tags_for() auto-tags a
    # CRITICAL record "error" too (see ERROR_AGENT's own docstring) — a
    # high/critical-tier rich alert would otherwise ALSO match that
    # catch-all and double-alert once this log call stops always being
    # INFO. Same `self_alerted` convention chase's max-attempts
    # exhaustion and actions_live.py's close_position failure path
    # already use (_error_agent_self_alerted).
    import logging as _logging
    _tier_to_level = {
        "critical": _logging.CRITICAL,
        "high":     _logging.ERROR,
        "medium":   _logging.WARNING,
        "low":      _logging.INFO,
        "info":     _logging.INFO,
    }
    _level = _tier_to_level.get(getattr(agent, "tier", None), _logging.INFO)
    try:
        logger.log(
            _level,
            f"Agent [{agent.slug}] alert recorded",
            extra={
                "tags": ["agent"], "alert_event": "rich_alert", "agent_slug": agent.slug,
                "agent_name": agent.name, "agent_id": agent.id,
                "ist_display": timestamp_display(), "tg_table": tg_body,
                "email_table_html": email_html, "subject_detail": subject,
                "sim_mode": bool(sim_mode), "mode_tag": mode_tag,
                "replay_mode": bool(replay_mode),
                "self_alerted": True,
                # 2026-10-16 fix — the REAL triggering agent's tier, so
                # event_agents.py's RICH_ALERT_AGENT (a generic fan-out
                # dispatcher for every agent's alerts, itself always
                # tier="medium") can resolve ntfy priority from the
                # real agent instead of a hardcoded "urgent" or its own
                # tier. See _dispatch_agent's per-channel loop.
                "tier": getattr(agent, "tier", None),
            },
        )
    except Exception as e:
        logger.error(f"Agent [{agent.slug}] rich alert record failed: {e}")
        return False
    return True


_MODE_TAG_FOR = {
    "sim": "[SIM]", "replay": "[REPLAY]", "halt": "[HALT]",
    "shadow": "[SHADOW]", "paper": "[PAPER]", "live": "", "noop": "",
}
"""Shared bracket-display mapping for `_resolve_agent_mode_bare()`'s own
bare-word vocabulary. Hoisted to module level (Sprint 18) so every call
site that already has a bare resolved mode in hand (e.g. after calling
`_resolve_agent_mode_bare()` directly) can derive its display tag with a
plain dict lookup — no second halt-freshness-safe resolution call, and
no re-parsing of the bracket text back into a bare word (lossy: "live"
and "noop" both render as the same empty bracket)."""


async def _resolve_agent_mode_bare(agent, *, sim_mode: bool = False,
                                   replay_mode: bool = False,
                                   context: dict | None = None) -> str:
    """
    Resolve the bare execution-mode word (`actions._resolve_mode()`'s
    own vocabulary: sim/replay/halt/shadow/paper/live/noop) this agent
    would fire — or did just fire — under. This is the halt-freshness-
    safe, ground-truth resolution; `_agent_execution_mode_tag()` below
    is now a thin wrapper around this function's result, and Sprint 18's
    persistence need (`AgentEvent.mode`) reads this function's return
    value directly rather than re-deriving it from the display bracket.

    Extracted from `_agent_execution_mode_tag()` (Sprint 16) verbatim —
    see that function's own docstring for the halt-freshness-fix
    rationale (the fresh `execution.halt_live_trading` DB read on prod,
    skipped entirely when sim_mode/replay_mode already decide the
    outcome) and the broker-action-type derivation. Nothing about that
    reasoning changed; only the return type did (bare word, not
    bracket).

    audit-1/F7 fix — this function used to ALWAYS do its own fresh
    `get_bool_fresh()` read here, independently of `actions.execute()`
    's own fresh read for the SAME agent-action dispatch event (the
    alert this function's result tags fires BEFORE `execute()` ever
    runs — see `_ae_dispatch_survivor_entry`'s own call order). Two
    independent reads at two different moments could disagree on a
    flag flip in between, tagging an alert `[LIVE]` for an action that
    was actually halted, or the reverse. Fix: delegate to `actions.
    resolve_halt_once()`, which reuses an in-flight per-entry memo
    (installed on `context` by `_ae_dispatch_survivor_entry`, see
    `actions._HALT_MEMO_KEY`'s own docstring) when one is present, so
    this call and `execute()`'s later call for the SAME fire share the
    IDENTICAL resolved value — whichever of the two runs first for
    this entry pays the one DB round-trip, the other reuses it. A
    caller with no memo installed (a direct unit-test call, or the
    preamble-alert dispatch path at `_cycle_dispatch_preamble_entry`,
    which has no sibling `execute()` call for the SAME fire to agree
    with) still gets its own independent fresh read — exactly the
    pre-fix behaviour, byte for byte.

    audit-2/G4 amendment — "execute()'s later call for the SAME fire"
    above is accurate for the single-execution path and for row 0 of a
    Sprint 16 `$row` fan-out, but a multi-row fan-out runs `execute()`
    once PER ROW (`agent_engine._ae_dispatch_actions`), sequentially,
    and each row AFTER the first deliberately gets its OWN fresh memo
    rather than reusing this call's resolved value — see `_ae_dispatch_
    actions`'s own fan-out loop comment for why (a later row's `execute()`
    call can run well after an earlier row's slow broker round-trip, so
    it must re-check rather than trust a value that may now be stale).
    This function's own single call always resolves once, for the
    WHOLE entry's `matches_` — it was never "about" any one row past
    the first to begin with.

    audit-2/P1-2 amendment — the same "never about any one row/action
    past the first" scoping applies one level deeper: this function's
    resolved value (and the rich-alert mode tag it feeds) describes
    action 0 of the chain only. `execute()` now re-reads halt
    independently for every action AFTER the first in the SAME DO
    chain (see that fix's own comment in `actions.py`), so a multi-
    action agent's action 1+ can legitimately dispatch under a
    DIFFERENT halt outcome than this tag reports — an accepted
    divergence, the same shape as the G4 amendment above for rows.
    """
    from backend.api.algo.actions import (
        resolve_halt_once, _resolve_mode, BROKER_ACTIONS,
    )

    ctx = dict(context or {})
    ctx['sim_mode'] = sim_mode
    ctx['replay_mode'] = replay_mode

    # `_resolve_mode()` checks sim_mode/replay_mode FIRST, before it
    # ever looks at branch or halt — so the fresh DB read below can
    # never change the outcome when either is set. Skip it entirely in
    # that case: same "only pay for a DB round trip when it could
    # actually matter" discipline `execute()` itself uses (it also
    # skips the fresh read on dev, for the identical reason — see its
    # own comment).
    if not sim_mode and not replay_mode:
        from backend.shared.helpers.utils import is_prod_branch
        if is_prod_branch():
            ctx['halt_live_trading'] = await resolve_halt_once(
                context if context is not None else ctx,
            )

    # `_resolve_mode()` only cares whether THIS action type is a
    # broker-hitting one (its `_action_type not in BROKER_ACTIONS` check
    # short-circuits straight to "noop" otherwise) — it never inspects
    # the agent's full action list itself. Picking the first broker
    # action (if any) is enough to drive that one check correctly for
    # every agent shape, including an alert-only agent with none.
    action_type = next(
        (a.get('type') or '' for a in (agent.actions or [])
         if (a.get('type') or '') in BROKER_ACTIONS),
        '',
    )
    return _resolve_mode(action_type, agent, ctx)


async def _agent_execution_mode_tag(agent, *, sim_mode: bool = False,
                                    replay_mode: bool = False,
                                    context: dict | None = None) -> str:
    """
    Report which non-live mode (if any) this alert fired under, so an
    operator on Telegram/email can tell at a glance whether it reflects
    a real breach or a backtest/paper/shadow/halted run.

    Sprint 16 rewrite — this used to re-derive its OWN precedence table
    (replay > sim > paper > live), independently of
    `actions._resolve_mode()` — the function that actually decides how
    the SAME agent's action gets dispatched. That table went stale the
    moment Sprints 6-9 rewrote `_resolve_mode()` to add `shadow`/`halt`
    and to retire `execution.paper_trading_mode`/`execution.shadow_mode`
    from the prod branch entirely: this function still unconditionally
    returned `''` for ANY dev-branch agent (so a dev PAPER fire, a dev
    SHADOW fire, and — if it were ever reachable — a dev `halt` fire all
    looked identical to a real live breach), and it still read the
    retired `execution.paper_trading_mode` flag directly on prod, which
    per `_resolve_mode()`'s own docstring (Sprint 6, D1) no longer means
    anything there at all (prod is strictly `"live"` or `"halt"` now).

    Fix: delegate to `_resolve_mode()` itself, so this tag can never
    drift from the real dispatch decision again. The one real wrinkle
    is `_resolve_mode()`'s `context["halt_live_trading"]` key — before
    `actions.execute()` ran, it was never populated by the time this
    function runs (`_v2_send_rich_alert` fires the rich alert BEFORE
    `_ae_dispatch_survivor_entry` ever reaches `_ae_dispatch_actions()`
    → `execute()` — see that function's own call order), so on prod
    `_resolve_agent_mode_bare()` used to do its OWN independent fresh
    read here, same as `execute()` does later — two separate reads at
    two separate moments that could disagree on a flag flip in
    between (audit-1/F7).

    Fixed (audit-1/F7): `_ae_dispatch_survivor_entry` now installs a
    fresh, empty per-entry memo on `context` (`actions._HALT_MEMO_KEY`
    — see that constant's own docstring) at the start of its own
    per-entry processing, and removes it again once that one entry's
    processing (including any `execute()` fan-out) is fully done.
    `_resolve_agent_mode_bare()` (which this function delegates to)
    and `execute()`'s own later read both go through `actions.
    resolve_halt_once()`, which fills that memo on whichever of the
    two runs FIRST for this entry and lets the other reuse it —
    lazily, never an eager pre-resolution, so an alert-only agent that
    turns out to have genuinely nothing to report (`_v2_send_rich_
    alert`'s own `RICH_ALERT_NOTHING_TO_REPORT` early return, BEFORE
    it ever computes a mode tag) still pays zero DB round-trips for
    halt, exactly as before this fix. Both sides of the alert-tag/
    dispatch-outcome pair now agree on the IDENTICAL resolved value,
    never two independent `get_bool_fresh()` calls — and, just as
    important, never a value borrowed from a DIFFERENT agent's fire
    in the same `run_cycle()` tick (the memo is scoped to one entry
    only, not the whole tick's shared `context` object — see `_HALT_
    MEMO_KEY`'s own docstring for why that distinction is load-
    bearing). A genuinely halted prod agent's rich alert still always
    shows `[HALT]`. A caller with no memo installed (a direct unit-
    test call, or the preamble-alert dispatch path, which has no
    sibling `execute()` call for the SAME fire to agree with) still
    gets the exact pre-fix fresh-read behaviour via `resolve_halt_
    once()`'s own fallback — see that function's docstring. This
    function stays async for exactly that reason (its one call site,
    inside `_v2_send_rich_alert`, is already async).

    audit-2/G4 amendment — "both sides... agree on the IDENTICAL
    resolved value" above holds for the single-execution path and for
    row 0 of a Sprint 16 `$row` fan-out. A multi-row fan-out calls
    `execute()` once per row, sequentially (`_ae_dispatch_actions`),
    and rows AFTER the first deliberately get their OWN fresh memo —
    this tag (computed once, before the fan-out loop even starts, over
    the WHOLE entry's matches) was never "about" any single row past
    the first in the first place, so this is a scope clarification, not
    a regression: see `_ae_dispatch_actions`'s own fan-out loop comment.

    `force_paper` (OD-2, Test Fire) needs no special handling here: when
    `_cmd_fire` builds its own `ctx["force_paper"] = True` and calls
    `run_cycle(ctx, ...)`, that same dict reaches `_v2_send_rich_alert`
    as `context` unmodified (`context=context` at the `_v2_send_rich_
    alert(...)` call site) — so it's already present in `context` by
    the time this function runs, and `_resolve_mode()` reads it as part
    of its own normal precedence (dev: force_paper wins over shadow_mode;
    prod: force_paper maps to "halt", same as the kill switch — see
    `_resolve_mode()`'s own docstring for why Test Fire never reaches a
    real broker either way).

    `sim_mode`/`replay_mode` stay explicit keyword params (not read off
    `context`) so this function keeps its pre-existing call contract —
    they are copied into the local context copy below before delegating,
    which matches `_resolve_mode()`'s own precedence (it checks
    `context["sim_mode"]`/`context["replay_mode"]` FIRST, before even
    looking at whether the agent has a broker action — so replay/sim
    still tag an alert-only agent's fire, exactly as before this
    rewrite).

    Mapping from `_resolve_mode()`'s return value:
      sim     -> '[SIM]'
      replay  -> '[REPLAY]'
      halt    -> '[HALT]'      (NEW — prod kill switch / force_paper)
      shadow  -> '[SHADOW]'    (NEW — dev execution.shadow_mode)
      paper   -> '[PAPER]'
      live    -> ''
      noop    -> ''            (non-broker / alert-only agent)

    Sprint 18 rewrite — this function's own body (the halt-freshness
    fresh-read, the broker-action-type derivation, the `_resolve_mode()`
    call) was extracted VERBATIM into `_resolve_agent_mode_bare()`; this
    function is now a one-line delegate to it plus the bracket-display
    lookup. Behaviour is byte-identical to before this rewrite — see
    `_resolve_agent_mode_bare()`'s own docstring for why Sprint 18 needed
    the bare word exposed separately (persisting `AgentEvent.mode`).
    """
    resolved = await _resolve_agent_mode_bare(
        agent, sim_mode=sim_mode, replay_mode=replay_mode, context=context,
    )
    return _MODE_TAG_FOR.get(resolved, "")




def _v2_cfg():
    """
    Read the gate/suppression parameters. Reads from the DB-backed
    Settings table first (operators can tune these from /admin/settings
    without a deploy); falls back to backend_config.yaml for the legacy
    flat keys if the row is absent.
    """
    from backend.shared.helpers.settings import get_int, get_float
    return {
        'rate_window_min':       get_int('alerts.rate_window_min', 10),
        'baseline_offset_min':   get_int('alerts.baseline_offset_min', 15),
        'cooldown_min':          get_int('alerts.cooldown_minutes', 30),
        'suppress_delta_abs':    get_int('alerts.suppress_delta_abs', 15000),
        'suppress_delta_pct':    get_float('alerts.suppress_delta_pct', 0.5),
    }


# Built-in agents seeded on first startup
from backend.api.algo.agent_engine_specs import (  # noqa: F401  re-export
    BUILTIN_AGENTS,
    _LOSS_AGENTS,
    _LOSS_AGENT_DEFAULTS,
    _LOSS_AGENT_NTFY,
    _EXPIRY_AGENTS,
    _EXPIRY_AGENT_DEFAULTS,
    _EXPIRY_RISK_AGENT_DEFAULTS,
    _EXPIRY_RISK_AGENTS,
    _EXPIRY_DAY_AWARENESS_AGENTS,
    _EXIT_TP_SHORT_OPTION_90_ACTIONS,
    _EXIT_TP_SHORT_OPTION_90_AGENT,
    _INFO_AGENT_DEFAULTS,
    _INFO_AGENTS,
    _MARKET_STATUS_AGENTS,
    MANUAL_AGENT,
)

from backend.api.algo.agent_engine_seed_sync import (  # noqa: F401  re-export
    _SEED_SHIPS_INACTIVE_PHRASE,
    _ae_seed_ships_inactive,
    _ae_guard_seed_status,
    _ae_sync_builtin_status,
    _ae_sync_require_release_fail_safe,
    _ae_sync_trade_mode_fail_safe,
    _ae_sync_events_additive,
    _ae_has_pnl_leaf,
    _ae_should_reset_conditions,
    _LOSS_POSITIONS_TOTAL_OLD_COND,
    _ae_is_stale_loss_positions_total_cond,
    _AE_CONTENT_MATCHED_COND_MIGRATIONS,
    _LOSS_POSITIONS_TOTAL_PRE_FLOOR_BUMP_COND,
    _LOSS_POSITIONS_UNDERLYING_DIVERGENCE_PRE_TOTAL_COND,
    _ae_apply_content_matched_cond_migration,
    _ae_sync_loss_positions_total_description,
    _ae_sync_loss_positions_underlying_divergence_identity,
    _ae_sync_existing_builtin,
    _ae_sync_expiry_risk_alert_cooldown,
    _ae_sync_expiry_auto_close_cooldown, retire_old_expiry_agents,
    _ae_sync_expiry_morning_preview_topic,
    _ae_sync_divergence_cooldown,
    _AE_EXPIRY_NFO_RISK_ALERT_PRE_SPLIT_NAME,
    _AE_EXPIRY_NFO_RISK_ALERT_PRE_SPLIT_TOPIC,
    _ae_sync_expiry_risk_alert_split,
    _AE_EXPIRY_RISK_ALERT_STALE_PRECLOSE_REF,
    _ae_sync_expiry_risk_alert_preclose_ref,
)
def _ae_build_agent_row(agent_def: dict) -> 'Agent':
    """Construct a new system Agent ORM instance from a BUILTIN_AGENTS entry.

    Extracted from seed_agents to isolate the construction block.

    `trade_mode` (2026-10-31 fix): this builder never read `trade_mode`
    from `agent_def` at all, so a builtin spec that explicitly wanted
    `trade_mode: "live"` (e.g. `expiry-day-itm-auto-close`, whose own
    action is supposed to reach the real hold-gate path) silently got
    the ORM column default ("paper") instead — confirmed live:
    `expiry-day-itm-auto-close` ran every real close through
    PaperTradeEngine on its first live trading day, never creating the
    HELD AlgoOrder rows its own design relies on. Only passed through
    when the spec explicitly sets it, so every other builtin (none of
    which specify `trade_mode` today) keeps the exact same default
    behaviour as before."""
    kwargs = dict(
        slug=agent_def["slug"],
        name=agent_def["name"],
        long_name=agent_def.get("long_name"),
        description=agent_def.get("description", ""),
        conditions=agent_def["conditions"],
        events=agent_def["events"],
        actions=agent_def["actions"],
        scope=agent_def.get("scope", "total"),
        schedule=agent_def.get("schedule", "market_hours"),
        cooldown_minutes=agent_def.get("cooldown_minutes", 30),
        tier=agent_def.get("tier", "medium"),
        topic=agent_def.get("topic", "general"),
        digest_window_sec=agent_def.get("digest_window_sec", 30),
        status=_ae_guard_seed_status(agent_def, default="active"),
        fire_at_time=agent_def.get("fire_at_time"),
        is_system=True,
    )
    if "trade_mode" in agent_def:
        kwargs["trade_mode"] = agent_def["trade_mode"]
    # `require_release` / `release_timeout_minutes` (Sprint 4 fix, same
    # bug class as the `trade_mode` fix above): this builder never read
    # either Sprint 3 column from `agent_def` at all, even though
    # Sprint 3 shipped both the columns (`d17a93be`) and the hold check
    # that reads them (`bd0d2a9f`). A builtin spec setting
    # `require_release: True` would have silently gotten the ORM
    # column default (`False`) instead — worse than the trade_mode
    # incident this mirrors: combined with `trade_mode: "live"`, a
    # `close_position` action would reach the real broker immediately,
    # with no staged hold and no operator review at all. Only passed
    # through when the spec explicitly sets it, so every other builtin
    # (none of which specify these today) keeps the exact same default
    # (`require_release=False`, `release_timeout_minutes=None`) as
    # before this fix.
    if "require_release" in agent_def:
        kwargs["require_release"] = agent_def["require_release"]
    if "release_timeout_minutes" in agent_def:
        kwargs["release_timeout_minutes"] = agent_def["release_timeout_minutes"]
    return Agent(**kwargs)


async def _ae_prune_retired_builtins(session, builtin_slugs: set) -> None:
    """Delete system Agent rows whose slug is no longer in BUILTIN_AGENTS.

    Leaves user-authored (is_system=False) rows untouched. Child
    agent_events rows cascade via ON DELETE CASCADE.
    Extracted from seed_agents to reduce CC there.

    kind != "template" guard (Sprint D, amended Sprint D2 — Agent/
    Bracket/Template unification phase): system Templates (`is_system=
    True` `Agent(kind='template')` rows, seeded directly by
    `seed_agent_templates()` since D2, or backfilled from the now-
    retired `agent_fragments` table by `migrate_and_retire_agent_
    fragments()`) are NOT sourced from BUILTIN_AGENTS at all — without
    this exclusion, this sweep would delete every one of them on the
    very next boot, since none of their slugs ever appear in
    builtin_slugs.

    kind != "bracket" guard (Sprint E, same phase — the exact Sprint D
    landmine recurs, caught by the council-risk review BEFORE dispatch
    this time): system Brackets (`default-bull`/`default-bear`/
    `default-long-option`/`default-short-vol`/`none`, mirrored as
    `Agent(kind='bracket', is_system=True)` rows by
    `bracket_registry.migrate_order_templates_to_bracket_agents()`) are
    likewise never in BUILTIN_AGENTS — same exclusion, same reason."""
    from sqlalchemy import delete as sa_delete
    from backend.api.models import AlgoOrder
    retired = await session.execute(
        select(Agent).where(
            Agent.is_system.is_(True),
            Agent.kind != "template",
            Agent.kind != "bracket",
        )
    )
    for row in retired.scalars().all():
        if row.slug not in builtin_slugs:
            # 2026-11-24 fix (audit finding #9): `Agent.id`'s FK is
            # `ondelete="SET NULL"` — deleting a retired agent row out
            # from under a pending hold orphans that hold's `agent_id`
            # to NULL, which the auto-release kill switch can never
            # resolve (it needs a real agent to check `status !=
            # 'inactive'`). Refuse the delete this pass when any
            # AlgoOrder still references this agent in an unresolved
            # state; retry on a later boot once they clear. Never
            # delete out from under a live hold.
            pending = await session.execute(
                select(AlgoOrder.id).where(
                    AlgoOrder.agent_id == row.id,
                    AlgoOrder.status.in_(("HELD", "OPEN", "CANCEL_FAILED")),
                ).limit(1)
            )
            if pending.scalars().first() is not None:
                logger.warning(
                    f"Agent engine: NOT pruning retired built-in "
                    f"'{row.slug}' (id={row.id}) — it has pending HELD/"
                    f"OPEN/CANCEL_FAILED order(s) referencing it; "
                    f"pruning would orphan agent_id to NULL and make "
                    f"them unreleasable. Will retry on a later boot "
                    f"once they clear."
                )
                continue
            logger.info(f"Agent engine: pruning retired built-in '{row.slug}'")
            await session.execute(sa_delete(Agent).where(Agent.id == row.id))


async def seed_agents():
    """
    Sync BUILTIN_AGENTS into the `agents` table.

    - Insert system agents that don't exist yet.
    - For existing system rows, force-sync `schedule` always. `status` is
      force-synced ONLY for the safety-critical "Ships INACTIVE" category
      (`_ae_seed_ships_inactive`) — every other builtin's operator-set
      status survives restarts untouched; the seed value is a one-time
      default applied only at first insert (2026-10 fix). User-tuned
      conditions/cooldown/events/actions are preserved.
    - Delete orphan system rows whose slug is no longer in BUILTIN_AGENTS
      (retired built-ins after the v1→v2 cutover).
    """
    builtin_slugs = {a["slug"] for a in BUILTIN_AGENTS}

    async with async_session() as session:
        for agent_def in BUILTIN_AGENTS:
            result = await session.execute(
                select(Agent).where(Agent.slug == agent_def["slug"])
            )
            existing = result.scalar_one_or_none()
            if existing:
                _ae_sync_existing_builtin(existing, agent_def)
                continue
            session.add(_ae_build_agent_row(agent_def))

        await _ae_prune_retired_builtins(session, builtin_slugs)
        await retire_old_expiry_agents(session)  # #127: single agent active -> old four inactive
        await session.commit()
    logger.info(f"Agent engine: {len(BUILTIN_AGENTS)} built-in agents verified")

    # B5: Validate ntfy configuration at startup so operators see a clear
    # log message if ntfy_topic is missing or ntfy_token is absent on a
    # protected server, rather than silent delivery failures at alert time.
    try:
        from backend.shared.helpers.utils import secrets as _ntfy_secrets
        _ntfy_topic = _ntfy_secrets.get("ntfy_topic")
        _ntfy_token = _ntfy_secrets.get("ntfy_token")
        if not _ntfy_topic:
            logger.warning(
                "Agent engine: ntfy_topic not configured in secrets — "
                "ntfy push alerts will be silently skipped."
            )
        else:
            _ntfy_url = _ntfy_secrets.get("ntfy_url", "https://ntfy.sh")
            if not _ntfy_token:
                logger.info(
                    "Agent engine: ntfy configured (url=%s) — "
                    "no auth token (open server assumed).",
                    _ntfy_url,
                )
            else:
                logger.info(
                    "Agent engine: ntfy configured (url=%s) — "
                    "Bearer token present.",
                    _ntfy_url,
                )
    except Exception as _ntfy_cfg_err:
        logger.warning("Agent engine: ntfy config check failed: %s", _ntfy_cfg_err)


async def migrate_order_action_type_rename() -> None:
    """One-time, idempotent backfill — order/place_order unification,
    Phase A (2026-10, see CLAUDE.md "order/place_order unification" and
    the plan at `~/.claude/plans/purrfect-marinating-pixel.md`).

    Rewrites every stored `Agent.actions` JSON array entry whose
    `"type" == "place_order"` to `"type": "order"` — the canonical name
    the frontend CLI compiler emits going forward. Adapted from
    `template_registry.py:migrate_and_retire_agent_fragments()`'s
    migrate-then-verify-then-report shape, but NOT reused as-is: this
    rewrites values INSIDE an existing JSON array column on every row,
    not a migrate-between-two-tables backfill.

    Backend dispatch tables (`actions.py:BROKER_ACTIONS`/
    `_LIVE_ACTION_HANDLERS`, `actions_paper.py`, `actions_sim.py`) and
    the YAML grammar catalog already accept BOTH `"order"` and
    `"place_order"` identically (added in the same change) — this
    migration is a canonicalisation pass, not a behavioural fix. Safe to
    call on every boot: a second run finds zero rows left to rewrite and
    logs a zero-count summary.

    Deliberately does NOT touch `agent_events.detail` JSON anywhere —
    that table is a frozen historical audit log, not live dispatch data,
    and must never be rewritten.

    Run AFTER `seed_agents()` so any row freshly inserted/re-synced this
    boot is covered by the same scan.
    """
    async with async_session() as session:
        result = await session.execute(select(Agent))
        rows = list(result.scalars().all())

        rows_changed = 0
        actions_changed = 0
        for row in rows:
            actions = row.actions
            if not isinstance(actions, list) or not actions:
                continue
            changed_this_row = False
            new_actions = []
            for action in actions:
                if isinstance(action, dict) and action.get("type") == "place_order":
                    new_action = dict(action)
                    new_action["type"] = "order"
                    new_actions.append(new_action)
                    changed_this_row = True
                    actions_changed += 1
                else:
                    new_actions.append(action)
            if changed_this_row:
                # Reassignment (not in-place list mutation) — this is
                # what SQLAlchemy's change-tracking actually detects on
                # a plain (non-Mutable-wrapped) JSONB column.
                row.actions = new_actions
                rows_changed += 1

        if rows_changed:
            await session.commit()

        # Verify — re-query and confirm zero rows still carry the literal
        # string "place_order" as a `type` value inside `actions`.
        verify_result = await session.execute(select(Agent))
        residual = [
            r.slug for r in verify_result.scalars().all()
            if isinstance(r.actions, list) and any(
                isinstance(a, dict) and a.get("type") == "place_order"
                for a in r.actions
            )
        ]

    if residual:
        logger.critical(
            f"order/place_order migration: {len(residual)} agent row(s) "
            f"still carry 'place_order' after backfill — manual review "
            f"needed: {residual}"
        )
    else:
        logger.info(
            f"order/place_order migration: rewrote {actions_changed} "
            f"action(s) across {rows_changed} agent row(s); 0 residual "
            f"'place_order' references"
        )














def _market_gate_keys(now, segments: dict, cds_cfg: "dict | None") -> dict:
    """Keys present only when they change an answer (#142)."""
    from backend.api.helpers import market_status_resolver as msr
    from backend.brokers.broker_apis import fetch_holidays, fetch_special_sessions
    out: dict = {}
    cfgs = {**(segments or {}), **({"currency": cds_cfg} if cds_cfg else {})}
    overrides = msr.open_overrides(now, cfgs, fetch_holidays, fetch_special_sessions)
    if overrides:
        out["market_override_open"] = overrides
    if msr.schedule_unknown():
        out["schedule_known"] = False
    return out


def _build_context(now, sim_overrides: dict | None = None) -> dict:
    """
    Build the base context dict consumed by the schedule/market-open check
    in run_cycle. The v2 grammar engine reads the market DataFrames directly
    via V2Context, so this function's main job is emitting the per-segment
    open/close flags used to short-circuit `market_hours` agents — but
    since 2026-10-22 the full dict is ALSO threaded into `run_cycle`'s
    `context["segment_flags"]` and handed to V2Context, making it the live
    source for the `is_mcx_open`/`is_nse_open`/`minutes_since_*_open`/
    `minutes_until_*_open`/`minutes_until_*_close` grammar tokens
    (`grammar.py`'s market-cycle-event resolvers).

    `sim_overrides` (optional) is the simulator's way to pretend the clock
    is somewhere it isn't. When non-None, keys in the override dict win
    over the computed values — so a scenario can declare "NSE is open, 30
    minutes before close, today is an expiry day" regardless of wall-clock
    time. Expected keys:

        nse_open / nse_closed / nse_holiday / mcx_open / mcx_closed / mcx_holiday (bool)
        minutes_since_nse_open / minutes_since_nse_close
        minutes_since_mcx_open / minutes_since_mcx_close   (int)
        minutes_until_nse_open / minutes_until_nse_close
        minutes_until_mcx_open / minutes_until_mcx_close   (int | None)
        is_expiry_day       (bool, reserved — expiry agents read it directly)

    The real path passes None and we fall through to the live computation.
    """
    from backend.shared.helpers.utils import config as app_config

    ctx: dict = {"now": now}

    segments = app_config.get("market_segments", {})
    for seg_name, seg_cfg in segments.items():
        ctx.update(_ae_segment_flags(seg_name, seg_cfg, now))

    # Currency-derivatives (CDS/BCD) order-hours group, 09:00-17:00 IST —
    # separate from `market_segments` (see backend_config.yaml
    # `currency_hours`). Adds cds_open/cds_closed/... keys only.
    cds_cfg = app_config.get("currency_hours", None)
    if cds_cfg:
        try:
            ctx.update(_ae_segment_flags("currency", cds_cfg, now, prefix="cds"))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"_build_context: cds flags failed ({e}); CDS gate falls back to equity hours")

    # Sim-mode overrides — a scenario's `market_state` block wins over the
    # computed values above. Only keys present in the override dict are
    # replaced, so a partial override (e.g. just `is_expiry_day`) is safe.
    if sim_overrides:
        ctx.update(sim_overrides)
    else:  # #142: per-exchange overrides and schedule state for the order gate
        ctx.update(_market_gate_keys(now, segments, cds_cfg))

    return ctx


# ─── run_cycle gate helpers ────────────────────────────────────────────────
# Pure-boolean helpers extracted from run_cycle to reduce its cyclomatic
# complexity. Each returns True when the agent SHOULD be skipped on the
# current tick. No mutation of agent state; no DB calls.





def _cycle_outside_fire_at(agent, now, *, bypass_schedule: bool) -> bool:
    """True when fire_at_time is set and the current time is outside its window."""
    if bypass_schedule or not getattr(agent, "fire_at_time", None):
        return False
    from backend.shared.helpers.settings import get_int
    from backend.api.algo.agent_fire_at import open_plan, effective_window_sec
    trades, fire_at = open_plan(agent, now)
    window_sec = effective_window_sec(agent, int(get_int('alerts.fire_at_window_sec', 360)))
    return not (trades and _fire_at_window_active(fire_at, now, window_sec=window_sec))


def _cycle_in_blackout(agent, now, *, bypass_schedule: bool) -> bool:
    """True when the current time falls inside a configured blackout window."""
    if bypass_schedule:
        return False
    blackouts = getattr(agent, "blackout_windows", None) or []
    return bool(blackouts and _in_blackout_window(now, blackouts))


async def _cycle_maybe_expire_lifespan(agent, now, *, bypass_schedule: bool,
                                       broadcast_fn) -> bool:
    """Auto-complete until_date agents whose expiry has passed.

    Returns True when the agent was completed (caller should `continue`).
    Skipped entirely in sim runs (bypass_schedule=True) so the simulator
    never mutates real DB state.
    """
    if bypass_schedule:
        return False
    if (getattr(agent, "lifespan_type", "persistent") != "until_date"
            or not agent.lifespan_expires_at
            or now < agent.lifespan_expires_at):
        return False
    async with async_session() as session:
        await session.execute(
            update(Agent).where(Agent.id == agent.id).values(status="completed")
        )
        await session.commit()
    if broadcast_fn:
        broadcast_fn("agent_state", {"slug": agent.slug, "status": "completed"})
    return True


async def _cycle_persist_untriggered_state(
    agent,
    *,
    debounce_first_true_changed: bool,
    debounce_new_first_true_at,
    broadcast_fn,
) -> None:
    """Persist non-triggered state transitions to the DB.

    Two cases:
      1. Agent was in cooldown but didn't fire → transition back to active.
      2. Debounce latch changed (armed or cleared) without a fire → write the
         new condition_first_true_at so a process restart doesn't reset it.
    """
    if agent.status == "cooldown":
        async with async_session() as session:
            await session.execute(
                update(Agent).where(Agent.id == agent.id).values(status="active")
            )
            await session.commit()
        if broadcast_fn:
            broadcast_fn("agent_state", {"slug": agent.slug, "status": "active"})
    elif debounce_first_true_changed:
        async with async_session() as session:
            await session.execute(
                update(Agent).where(Agent.id == agent.id).values(
                    condition_first_true_at=debounce_new_first_true_at
                )
            )
            await session.commit()


async def _cycle_load_agents(only_agent_ids: list[int] | None) -> list:
    """Load the agent rows to evaluate this tick.

    Three semantics for only_agent_ids:
      None       → every active / cooldown agent (live path)
      [id1, id2] → only those agents, regardless of DB status (simulator)
      []         → no agents (market-scenario explorer)
    """
    async with async_session() as session:
        if only_agent_ids is not None:
            if not only_agent_ids:
                return []
            result = await session.execute(
                select(Agent).where(Agent.id.in_(only_agent_ids), Agent.kind == "cycle")
            )
            return list(result.scalars().all())
        result = await session.execute(
            select(Agent).where(Agent.status.in_(["active", "cooldown"]), Agent.kind == "cycle")
        )
        return list(result.scalars().all())


async def _cycle_resolve_log_records_by_agent(context: dict, agents: list) -> dict:
    """Build this tick's `log_records_by_agent` map.

    Sprint 10 — a sim/replay tick must never drain the live log-feed
    cursor (log_feed.py keeps exactly ONE module/Redis high-water mark,
    shared across every caller of `records_since_last_cycle()`). A
    sim/replay run can fire `run_cycle()` many times per second; if it
    consumed from the same cursor, a log record produced by something
    else WHILE the run is in progress would be silently eaten before
    any live log-driven agent's next real cycle ever saw it. Extracted
    out of `run_cycle()` itself (rather than inlined there) so the
    sim/replay branch doesn't add to that function's own cyclomatic
    complexity grade.
    """
    if context.get("sim_mode") or context.get("replay_mode"):
        return {}
    from backend.api.algo import log_feed
    new_log_rows = await log_feed.records_since_last_cycle()
    return {a.id: new_log_rows for a in agents}


# ═══════════════════════════════════════════════════════════════════════════
#  GIVEN server-evaluated bindings (RamboQL Part 2, 2026-10)
# ═══════════════════════════════════════════════════════════════════════════
#
# `agent.given` (a list of `{"name": str, "expr": str}` dicts, in
# declaration order) is a NEW, backend-defensive-read-only key the
# frontend CLI compiler produces for an OPERATOR-BASED GIVEN binding
# (anything involving `+`/`-`/`*`/`/`/`%`/`**`, or referencing an earlier
# GIVEN binding by name). A PURE-ALIAS binding (bare `metric@scope`, no
# operator, no reference to another binding) never reaches this path —
# it still compiles to today's client-side AST substitution inside
# WHEN's own condition tree, unchanged.
#
# `agent.given` does not exist as a column on the `Agent` ORM model yet
# (that frontend compiler change is separate, parallel work) — read
# defensively via `getattr(agent, 'given', None) or []` so this whole
# step is a true no-op until that lands and for every agent that never
# uses GIVEN at all.
from backend.api.algo.agent_engine_given import (  # noqa: F401  re-export
    _GIVEN_BARE_METRIC_SCOPE_RE,
    _GivenUnresolvedSentinel,
    _GIVEN_UNRESOLVED,
    _given_binding_bare_metric_scope,
    _given_resolve_bare_metric_scope,
    _GivenCaseInsensitiveNamespace,
    _given_format_part_value,
    _given_resolve_parts,
    _cycle_evaluate_given_bindings,
)










def _preamble_utcnow() -> "datetime":
    """Patchable wall-clock read, isolated so tests can simulate elapsed
    cooldown windows (t0 -> t0+5m -> t0+31m) without a real sleep."""
    return datetime.now(timezone.utc)


async def _cycle_preamble_alert_cooldown_ready(
    agent, *, alert_state: dict, sim_mode: bool, replay_mode: bool,
    bypass_schedule: bool, bypass_suppression: bool,
) -> bool:
    """Windowed (repeating) cooldown gate for preamble `alert`/non-debug
    `log` entries (Design item 2) — deliberately a SEPARATE mechanism
    from `_cycle_claim_preamble_activation`'s ONE-TIME marker, not a
    reuse of it: that marker means "fired once, never again" (order/
    close_position/etc.); this gate means "fired, then eligible again
    after `cooldown_minutes`" — a genuinely different shape. Sharing one
    column between them would corrupt one or the other (see
    `Agent.preamble_alert_last_fired_at`'s own model-column comment).
    It is also NOT a reuse of `_cycle_in_cooldown` (the ordered-
    condition cooldown gate): that gate returns False outright unless
    `agent.status == "cooldown"`, which a preamble-only agent (see
    `_cycle_agent_is_preamble_only`) never reaches — its own condition-
    fire lifecycle is structurally skipped. Writing to the SHARED
    `last_triggered_at`/`status` fields from here would also wrongly
    silence a MIXED agent's real DO-level breach cooldown with an
    unrelated preamble alert's timing.

    `bypass_suppression` (isolated single-agent "Run in Simulator")
    always returns True — the operator wants every click to fire, same
    exemption `_v2_apply_escalation_gate` already grants.

    sim/replay/bypass_schedule track the window on an ISOLATED
    `alert_state` dict, never the real DB column — same isolation
    pattern `_cycle_claim_preamble_activation` already uses. (Replay
    never actually reaches this function — `_cycle_run_preamble`'s own
    top-of-function early return skips the whole preamble when
    `replay_mode` is set — included here only for defense in depth.)
    """
    if bypass_suppression:
        return True
    window_min = getattr(agent, "cooldown_minutes", None) or 30
    now_ = _preamble_utcnow()
    if sim_mode or replay_mode or bypass_schedule:
        store = alert_state.setdefault('_sim_preamble_alert_cooldown', {})
        last = store.get(agent.id)
        if last is not None and (now_ - last).total_seconds() / 60 < window_min:
            return False
        store[agent.id] = now_
        return True
    # Pre-check against the freshly loaded row first — skips the DB
    # write entirely on a tick that's clearly still inside the window,
    # same perf-minded pattern as a plain cooldown check elsewhere in
    # this module.
    last_fired = getattr(agent, "preamble_alert_last_fired_at", None)
    if last_fired is not None and (now_ - last_fired).total_seconds() / 60 < window_min:
        return False
    cutoff = now_ - timedelta(minutes=window_min)
    async with async_session() as session:
        result = await session.execute(
            update(Agent)
            .where(
                Agent.id == agent.id,
                or_(Agent.preamble_alert_last_fired_at.is_(None),
                    Agent.preamble_alert_last_fired_at <= cutoff),
            )
            .values(preamble_alert_last_fired_at=now_)
        )
        await session.commit()
    claimed = (result.rowcount or 0) > 0
    if claimed:
        agent.preamble_alert_last_fired_at = now_
    return claimed




async def _cycle_claim_preamble_activation(
    agent, *, alert_state: dict, sim_mode: bool, replay_mode: bool,
    bypass_schedule: bool, now,
) -> bool:
    """Atomically claim this agent's once-per-activation preamble slot.

    Returns True iff THIS call is the one that gets to run the
    once-per-activation side-effecting preamble entries (order/
    close_position/cancel_order/bracket/…) for this activation. Returns
    False when they already fired since the last real activation (or,
    in sim/replay/bypass_schedule, already fired this isolated run).

    Claim-then-fire, not fire-then-claim: `execute()` swallows per-action
    exceptions and the exchange-open gate can silently skip a broker
    call, so "did it actually fire" can't be reliably observed after the
    fact from this caller. Claiming FIRST means a DB-write failure (or a
    process crash between claim and fire) fails safe — no fire this
    cycle, retried next cycle — rather than firing an order and then
    failing to record that it fired, which would re-fire indefinitely
    (the exact P1 this item exists to close). The accepted tradeoff: an
    order whose own broker call is itself skipped by a gate still
    consumes the one-shot — the operator re-activates the agent to
    retry, same outcome as any other once-per-activation entry. The
    conditional `WHERE preamble_fired_at IS NULL` UPDATE also makes two
    concurrent run_cycle ticks for the same agent race-safe: at most one
    can see `rowcount > 0`.

    sim/bypass_schedule (the simulator + isolated manual-fire/dry-run
    paths) never touch the real `preamble_fired_at` DB column — a
    simulator run must not consume a live agent's real one-shot.
    Tracked instead on an ISOLATED per-run set on `alert_state`,
    mirroring the existing `_sim_latch` isolation pattern used elsewhere
    in this module. `replay_mode` is checked here too, for defense in
    depth, but `_cycle_run_preamble`'s own top-of-function early return
    already skips the ENTIRE preamble (not just this claim) whenever
    `replay_mode` is set — this function's caller never actually reaches
    here with `replay_mode=True` on the live path; see that function's
    docstring for why (the replay driver rebuilds `alert_state` fresh
    every historical tick, so there is no "once per activation" to
    anchor to, and `actions_sim.py:_replay_paper_trade` has no
    action-type filter at all).
    """
    if sim_mode or replay_mode or bypass_schedule:
        fired = alert_state.setdefault('_sim_preamble_fired', set())
        if agent.id in fired:
            return False
        fired.add(agent.id)
        return True
    # Always the real wall-clock UTC instant, never the caller's `now` —
    # `now` can be a naive IST scenario timestamp (simulator/replay
    # ticks), which would corrupt a TIMESTAMPTZ column. This mirrors
    # `_ae_dispatch_survivor_entry`'s own `last_triggered_at=datetime.
    # now(timezone.utc)` write, not `now` either.
    fired_ts = datetime.now(timezone.utc)
    async with async_session() as session:
        result = await session.execute(
            update(Agent)
            .where(Agent.id == agent.id, Agent.preamble_fired_at.is_(None))
            .values(preamble_fired_at=fired_ts)
        )
        await session.commit()
    claimed = (result.rowcount or 0) > 0
    if claimed:
        # Keep the in-memory row consistent with the DB for the rest of
        # this tick (e.g. a later re-read of `agent.preamble_fired_at`
        # within the same process shouldn't see the stale None).
        agent.preamble_fired_at = fired_ts
    return claimed


async def _cycle_dispatch_preamble_entry(
    agent, entry: dict, etype: str, *, action_ctx: dict, sim_mode: bool,
    context: dict, broadcast_fn, can_fire_once: bool, alert_log_ready: bool,
    replay_mode: bool = False,
) -> None:
    """Dispatch ONE preamble entry — extracted from `_cycle_run_preamble`
    to keep that function's own cyclomatic complexity under this
    project's radon gate. The caller already computed `can_fire_once`
    (once-per-activation claim) and `alert_log_ready` (windowed alert/
    log cooldown claim) ONCE for the whole preamble; this function only
    reads those two flags, it never claims anything itself."""
    if etype == "alert":
        # replay_mode is already handled by _cycle_run_preamble's own
        # top-of-function early return (the whole preamble is skipped
        # in replay) — this function's `replay_mode` param is always
        # False in practice by construction. Threaded through to
        # dispatch() anyway (2026-12-05, Sprint 9) as defense-in-depth,
        # mirroring this file's own established convention elsewhere in
        # this function (see the `skip_channels` comment just below) of
        # not relying SOLELY on an upstream guard for a notification-
        # shaped call.
        if not alert_log_ready:
            return
        events_list = entry.get("events") or []
        if not events_list:
            return
        shim = _PreambleAlertAgentView(agent, events_list)
        eval_result = EvalResult(
            triggered=True,
            condition_text=f"{getattr(agent, 'name', agent.slug)} — preamble alert",
            detail={},
        )
        # Defense-in-depth, mirroring `_v2_send_rich_alert`'s own
        # belt-and-suspenders double-gate (see
        # `_ae_dispatch_survivor_entry`'s identical comment for the full
        # reasoning): telegram/email/ntfy are `_RECORDED_CHANNELS`
        # (events.py) — `dispatch_rows()`'s own independent sim-notify
        # gate (keyed off `_emit_breach_record`'s `sim_mode` field)
        # already correctly suppresses a sim-mode breach record
        # downstream, regardless of `skip_channels` here. This is not a
        # fix for a confirmed leak; it mirrors an existing pattern.
        skip = (
            frozenset({'telegram', 'email', 'ntfy'})
            if _ae_sim_notify_suppressed(agent, sim_mode) else frozenset()
        )
        # Sprint 17 — resolved from the REAL `agent`, never `shim`:
        # `_PreambleAlertAgentView` forces `shim.actions = []`, which
        # would make `_resolve_agent_mode_bare()`'s own `BROKER_ACTIONS`
        # scan always find nothing and resolve to "noop" -> '' regardless
        # of the agent's real trade_mode/branch/halt state. `agent`,
        # `sim_mode`, `replay_mode` and `context` are all already in
        # scope at this call site (see the function signature above).
        #
        # Sprint 18 — calls `_resolve_agent_mode_bare()` directly (not
        # `_agent_execution_mode_tag()`) so this one halt-freshness-safe
        # resolution yields BOTH the display `mode_tag` (via the shared
        # `_MODE_TAG_FOR` lookup) and the bare `resolved_mode` dispatch()
        # needs to persist into the new `AgentEvent.mode` column — a
        # second call to `_agent_execution_mode_tag()` here would have
        # paid for a second fresh `get_bool_fresh()` DB round-trip on
        # prod for the exact same fire.
        resolved_mode = await _resolve_agent_mode_bare(
            agent, sim_mode=sim_mode, replay_mode=replay_mode, context=context,
        )
        mode_tag = _MODE_TAG_FOR.get(resolved_mode, "")
        await dispatch(
            shim, eval_result, broadcast_fn, sim_mode=sim_mode,
            skip_channels=skip, context=context, replay_mode=replay_mode,
            mode_tag=mode_tag, resolved_mode=resolved_mode,
        )
        return
    if etype in _PREAMBLE_EVERY_CYCLE_TYPES:
        # log/help — `log` is cooldown-gated unless it's the debug(x)
        # sugar form (level="debug"); `help` is never gated (see
        # `_cycle_preamble_entry_is_cooldown_gated`'s own docstring).
        if etype == "log" and _cycle_preamble_entry_is_cooldown_gated(entry) \
                and not alert_log_ready:
            return
        params = entry.get("params") or {}
        await execute(agent, [{"type": etype, "params": params}], dict(action_ctx))
        return
    # Once-per-activation bucket — order/place_order/close_position/
    # cancel_order, bracket, and any other action type. Fail-safe
    # default: anything not explicitly log/help/alert is treated as
    # side-effecting and gated on `can_fire_once`.
    if not can_fire_once:
        return
    if etype == "bracket":
        logger.warning(
            f"Agent [{agent.slug}]: preamble 'bracket' entry "
            "has no registered action-dispatch handler "
            "(programmatic bracket creation/attach from a "
            "preamble call is not implemented) — skipped."
        )
        return
    params = entry.get("params") or {}
    await execute(agent, [{"type": etype, "params": params}], dict(action_ctx))


async def _cycle_run_preamble(
    agent, context: dict, now, *, sim_mode: bool, replay_mode: bool = False,
    bypass_schedule: bool = False, bypass_suppression: bool = False,
    alert_state: dict, broadcast_fn=None,
) -> None:
    """Execute a saved cycle agent's `preamble` list (grammar-
    unification plan, Design item 0).

    Split by statement type:
      - `help`, and `debug(x)`'s `log(level="debug")` sugar form — run
        on EVERY call (every poll cycle this agent is evaluated),
        dispatched via the EXACT SAME `execute()` path `agent.actions`/
        DO entries already use (mode resolution, the exchange-open
        gate, $row/$given resolution, audit logging — all for free,
        identical to a DO-gated call).
      - `alert`, and a hand-typed `log(...)` whose level is NOT `debug`
        — ALSO a notification-shaped call, not a broker action, so no
        real-money risk from repetition — but respects this agent's own
        `cooldown_minutes` (Design item 2), the SAME value ordered-
        condition agents already use, via a dedicated windowed claim
        (`_cycle_preamble_alert_cooldown_ready`) — fires, then
        suppressed until the window elapses, then eligible again. Not
        uncapped: see that function's own docstring for why this is a
        SEPARATE mechanism from both `_cycle_in_cooldown` and the once-
        per-activation claim below, not a reuse of either. `alert` is
        routed through `events.dispatch()` via `_PreambleAlertAgentView`
        so it is the IDENTICAL channel-dispatch function a matched
        agent's own `events` field uses, not a reimplementation.
      - Everything else (`order`/`place_order`/`close_position`/
        `cancel_order`, and any other action type) fires AT MOST ONCE
        per agent activation — gated by
        `_cycle_claim_preamble_activation()`. This is the direct fix for
        the audit's confirmed P1 finding (a side-effecting preamble call
        must never place a real broker order on every poll cycle).
      - `bracket` specifically: there is no registered action-dispatch
        handler anywhere (`_LIVE_ACTION_HANDLERS`/`_NOOP_ACTION_HANDLERS`
        in actions.py) for programmatic bracket creation/attach from an
        embedded call — confirmed by grep, not assumed. Rather than let
        it fall through to `execute()` (whose sim-mode branch can return
        a silent "success" for an unregistered type — see
        `actions_sim.py:_sim_paper_trade`'s non-order fallthrough — which
        would violate "never silently do nothing without a trace"), it
        is special-cased here: an explicit WARNING log, once per
        activation (not spammed every poll cycle), and otherwise a
        no-op. Building a real bracket-creation action handler is out of
        scope for this item — flagged as a follow-up (no CLAUDE.md entry
        exists for this yet; the doc-sync pass that lands after this
        item ships owns adding one).

    Never raises — mirrors `_cycle_evaluate_given_bindings`'s "no
    exception may abort run_cycle for other agents" contract; every
    per-entry failure is caught, logged, and the loop continues.
    """
    preamble = getattr(agent, "preamble", None)
    # Type-checked, not just falsy-checked — a bare `or []` fallback
    # isn't enough: a non-list truthy value (e.g. a raw/hand-edited DB
    # row where `preamble` was written as a scalar instead of a JSON
    # array) would reach `_cycle_preamble_has_once_entries(preamble)` or
    # `for entry in preamble:` below and raise, outside the per-entry
    # try/except this function otherwise guarantees — unlike every
    # per-entry failure here, that would abort run_cycle's entire
    # per-agent loop for every agent still queued this tick. See
    # `_cycle_agent_is_preamble_only`'s docstring for the same guard's
    # other real-world trigger (an unconfigured MagicMock test double).
    if not isinstance(preamble, list) or not preamble:
        return
    if replay_mode:
        # Replay rebuilds `alert_state` fresh every historical tick (the
        # backtest driver's own architecture, not this function's
        # concern) — there is no "once per activation" (or cooldown
        # window) to anchor to, and `actions_sim.py:_replay_paper_trade`
        # has NO action-type filter at all: it writes a `mode='replay'`
        # AlgoOrder row for ANY action type, including a diagnostic
        # `log`/`help` call (`symbol = f"{agent.slug}-{action_type}"`
        # fallback confirms it was never meant to special-case non-
        # broker types). Without this guard, every every-cycle preamble
        # entry would pollute backtest results with a spurious
        # informational order row on EVERY tick, and the once-per-
        # activation entries would do the same (their claim resets
        # every tick along with alert_state). Skip the entire preamble
        # during replay — informational/backtest-only, must never be a
        # vector for spurious writes or real notification sends.
        return

    action_ctx = dict(context)
    action_ctx["account"] = "TOTAL"
    action_ctx["sim_mode"] = sim_mode

    can_fire_once = False
    if _cycle_preamble_has_once_entries(preamble):
        try:
            can_fire_once = await _cycle_claim_preamble_activation(
                agent, alert_state=alert_state, sim_mode=sim_mode,
                replay_mode=replay_mode, bypass_schedule=bypass_schedule, now=now,
            )
        except Exception as e:
            # Fail safe, not fail loud — run_cycle's per-agent loop has
            # no surrounding try/except (same contract
            # _cycle_evaluate_given_bindings documents), so letting this
            # escape would abort evaluation for every agent still queued
            # this tick. A DB blip here means the once-per-activation
            # entries simply don't fire THIS cycle (retried next cycle,
            # since `preamble_fired_at` was never actually written) —
            # every-cycle entries are unaffected either way.
            logger.warning(
                f"Agent [{agent.slug}]: preamble activation claim failed "
                f"— once-per-activation entries skipped this cycle: {e}"
            )
            can_fire_once = False

    alert_log_ready = False
    if _cycle_preamble_has_cooldown_gated_entries(preamble):
        try:
            alert_log_ready = await _cycle_preamble_alert_cooldown_ready(
                agent, alert_state=alert_state, sim_mode=sim_mode,
                replay_mode=replay_mode, bypass_schedule=bypass_schedule,
                bypass_suppression=bypass_suppression,
            )
        except Exception as e:
            # Same fail-safe contract as the once-per-activation claim
            # above — a DB blip here means alert/log entries just don't
            # fire this cycle, never an escaped exception.
            logger.warning(
                f"Agent [{agent.slug}]: preamble alert cooldown claim "
                f"failed — alert/log entries skipped this cycle: {e}"
            )
            alert_log_ready = False

    for entry in preamble:
        if not isinstance(entry, dict):
            continue
        etype = entry.get("type")
        try:
            await _cycle_dispatch_preamble_entry(
                agent, entry, etype, action_ctx=action_ctx, sim_mode=sim_mode,
                context=context, broadcast_fn=broadcast_fn,
                can_fire_once=can_fire_once, alert_log_ready=alert_log_ready,
                replay_mode=replay_mode,
            )
        except Exception as e:
            logger.error(f"Agent [{agent.slug}]: preamble entry {etype!r} failed — {e}")


def _cycle_evaluate_agent(agent, context: dict, cfg: dict, now, alert_state: dict,
                          *, bypass_schedule: bool = False) -> tuple[list, list]:
    """Build a V2Context for the agent and run the condition tree evaluator.

    alert_state must be the same dict object held by run_cycle so that any
    mutations made by the evaluator (e.g. pnl_history updates) remain visible
    to subsequent per-agent gates on the same tick.

    Fix #6a — `baseline_live` is computed HERE (once per agent per tick,
    cheap) and passed onto the Context so every rate leaf (`rate_abs`/
    `rate_pct`) self-gates during the post-open baseline window, instead
    of the old whole-agent gate that only worked for agents whose
    conditions were ENTIRELY rate leaves (both real loss-rate agents mix
    a `day_val`/`pnl` leaf in, so the old gate never actually applied to
    them). `bypass_schedule` (sim mode) always treats the baseline as
    live — sim ticks aren't tied to wall-clock market hours.

    Returns (matches, observations) — see `agent_evaluator.Context.observations`
    for what an observation carries. Both empty on evaluator error.
    """
    baseline_live = bypass_schedule or _v2_baseline_live(
        alert_state, now, cfg['baseline_offset_min']
    )
    v2_ctx = V2Context(
        sum_holdings=context.get("sum_holdings"),
        sum_positions=context.get("sum_positions"),
        df_margins=context.get("df_margins"),
        watchlist_rows=context.get("watchlist_rows") or [],
        position_rows=context.get("position_rows") or [],
        orders_rows=context.get("orders_rows") or [],
        quote_rows=context.get("quote_rows") or [],
        symbols_rows=context.get("symbols_rows") or [],
        spot_prices=context.get("spot_prices") or {},
        log_records=(context.get("log_records_by_agent") or {}).get(agent.id, []),
        alert_state=alert_state,
        now=now,
        segments=context.get("segments", []),
        segment_flags=context.get("segment_flags") or {},
        rate_window_min=cfg['rate_window_min'],
        agent=agent,
        baseline_live=baseline_live,
    )
    # Part 2 (RamboQL GIVEN upgrade) — evaluate this agent's `given`
    # bindings (if any) BEFORE the condition tree runs, using the same
    # V2Context just built. Never raises (see the function's own
    # docstring) and is a true no-op for every agent without `given`.
    _cycle_evaluate_given_bindings(agent, v2_ctx, context)
    # Thread THIS agent's own resolved bindings onto the SAME Context the
    # tree walk is about to use — `context["given"]` is keyed per-agent-id
    # (shared dict, every agent evaluated this tick), but `v2_ctx` is
    # per-agent already (built fresh above), so this is the one place a
    # WHEN leaf referencing a bound label (`{"$given": "<name>"}` — see
    # `agent_evaluator._eval_leaf`) gets access to it. `.get(agent.id) or
    # {}` degrades to an empty dict for an agent with no bindings at all
    # (the common case) — a referencing leaf then simply fails to match,
    # never a crash.
    v2_ctx.given_bindings = (context.get("given") or {}).get(agent.id) or {}
    try:
        matches = _v2_dedup_exact_matches(v2_evaluate(agent.conditions, v2_ctx))
        return matches, v2_ctx.observations
    except Exception as e:
        logger.error(f"Agent [{agent.slug}] v2 evaluate failed: {e}")
        return [], []




def _cycle_maybe_buffer_fire(
    agent,
    matches: list,
    *,
    now,
    bypass_suppression: bool,
    bypass_schedule: bool,
    sim_mode: bool,
    alert_state: dict,
    cfg: dict,
    broadcast_fn,
    debounce_min: int,
    pending_dispatches: list,
    replay_mode: bool = False,
) -> bool:
    """Evaluate the per-key re-alert escalation gate and, when the agent
    fires, buffer a dispatch entry.

    Returns True when the agent fired (triggered), False otherwise.
    Mutates pending_dispatches in place on fire.

    Caller MUST have already run `_v2_apply_recovery` for this tick
    (unconditionally, even when `matches` is empty) — recovery clearing
    and the escalation gate both read/write the same per-key latch, and
    a key that just recovered must not carry stale escalation state into
    this function.

    `bypass_suppression` means "fire on every match, ignore the latch
    entirely" (isolated single-agent sim runs). Otherwise the escalation
    gate always applies — sim AND replay runs use an ISOLATED
    per-simulation store (`alert_state['_sim_latch']`) rather than the
    live module-level `_V2_LATCH`, so neither a sim run nor a replay/
    backtest tick ever corrupts real re-alert timing. Replay passes
    `sim_mode=False` (deliberately distinct — see `_cycle_process_agent`)
    but must still route through the isolated store, hence the separate
    `replay_mode` flag rather than folding it into `sim_mode` itself.
    """
    if not matches:
        return False
    if bypass_suppression:
        effective = matches
        fire_matches = matches
    else:
        cooldown_min = getattr(agent, 'cooldown_minutes', None) or cfg['cooldown_min']
        store = alert_state.setdefault('_sim_latch', {}) if (sim_mode or replay_mode) else None
        effective = _v2_apply_escalation_gate(
            agent, matches, now, cooldown_min, store=store,
        )
        # Sprint 16 fan-out support — `effective` (below, unchanged,
        # still feeds `latched_matches`/hydration) is gated at per-KEY
        # granularity: `_latch_key` is (agent_slug, metric, scope,
        # account) — NO symbol component. For a per-row scope like
        # `positions.expiring_today` where the SAME account can
        # legitimately produce 2+ matches with DIFFERENT symbols in one
        # tick, `_v2_apply_escalation_gate`'s loop re-arms the latch
        # after the FIRST row of a key passes, so every subsequent row
        # sharing that same key fails its own cooldown check a moment
        # later in the same loop and is silently dropped from
        # `effective` — even though the key as a whole genuinely fired
        # this tick. `fire_matches` re-expands back to every RAW match
        # row whose key is among the keys that passed, so action fan-out
        # (which needs one execution per real row) doesn't silently skip
        # rows the escalation gate only ever intended to gate at the key
        # level. `latched_matches`/hydration are untouched — they keep
        # reading `effective` exactly as before this fix.
        effective_keys = {_latch_key(agent.slug, m) for m in effective}
        fire_matches = [m for m in matches if _latch_key(agent.slug, m) in effective_keys]
    if not effective:
        return False

    result = _v2_build_evalresult(
        matches, agent.name, replay_mode=replay_mode, latched_matches=effective,
    )
    # Only cosmetic-/notify-only tiers get the "Scheduled — HH:MM IST" label.
    # Critical/high/medium fire_at_time agents (e.g. expiry-day auto-close) emit
    # their real condition text so operators know what condition actually fired.
    if (getattr(agent, 'fire_at_time', None)
            and getattr(agent, 'tier', 'medium') in ('info', 'low')):
        result.condition_text = f"Scheduled — {agent.fire_at_time} IST"
    elif (reminder_line := _v2_reminder_only_line(agent, matches)):
        # Pre-close/expiry-day calendar tokens (see _v2_reminder_only_line)
        # get the same clear label here as the Telegram/email body does —
        # the raw auto-generated condition text ("funds.total: is_mcx_
        # expiry_today == 1.0") is just as meaningless in the audit log/
        # websocket view as the generic alert table was in the outbound
        # message. Deliberately NOT gated on tier — expiry-day-mcx-v2 is
        # tier="high" (so it's excluded from the "Scheduled" branch above
        # by design, per that branch's own comment), but these specific
        # tokens carry no real breach value worth preserving either way.
        result.condition_text = reminder_line
    if sim_mode:
        _cycle_shadow_lifespan_decrement(agent, alert_state)
    if broadcast_fn:
        broadcast_fn("agent_state", {"slug": agent.slug, "status": "triggered"})
    new_status, _ = _cycle_compute_post_fire_status(agent, bypass_schedule=bypass_schedule)
    pending_dispatches.append({
        'agent':           agent,
        'matches':         matches,
        'latched_matches': effective,
        # Sprint 16 fan-out — see the comment above `fire_matches`'
        # derivation. Deliberately NOT touched by
        # `_cycle_dispatch_survivors`' topic-suppression merge (same
        # reasoning as `latched_matches`: a merged sibling agent's rows
        # must never be fired through THIS agent's actions).
        'fire_matches':    fire_matches,
        'result':          result,
        'sim_mode':        sim_mode,
        'replay_mode':     replay_mode,
        'alert_state':     alert_state,
        'bypass_schedule': bypass_schedule,
        'new_status':      new_status,
        'debounce_min':    debounce_min,
    })
    return True










def _ae_cycle_pre_gates_pass(agent, now, *, any_market_open: bool,
                             bypass_schedule: bool) -> bool:
    """Return True when the agent clears all pre-EVALUATION timing gates.

    Checks schedule, fire_at_time, and blackout windows — gates that mean
    "don't even evaluate this tick". Deliberately does NOT include agent-
    level cooldown (`_cycle_in_cooldown`): cooldown must block RE-FIRING
    only, not the recovery pass, which needs to run every tick regardless
    (see `_ae_cycle_eval_and_buffer`'s `in_cooldown` handling) — a
    recovered latch must clear immediately, not sit stuck until the
    cooldown window itself elapses. Extracted from _cycle_process_agent
    to reduce CC there."""
    if _cycle_should_skip_schedule(agent, any_market_open=any_market_open,
                                   bypass_schedule=bypass_schedule):
        return False
    if _cycle_outside_fire_at(agent, now, bypass_schedule=bypass_schedule):
        return False
    if _cycle_in_blackout(agent, now, bypass_schedule=bypass_schedule):
        return False
    return True


async def _ae_cycle_eval_and_buffer(
    agent, context: dict, cfg: dict, now,
    *, alert_state: dict, sim_mode: bool,
    bypass_schedule: bool, bypass_suppression: bool,
    broadcast_fn, pending_dispatches: list,
    in_cooldown: bool = False,
    replay_mode: bool = False,
) -> None:
    """Evaluate condition tree, apply debounce/lifespan gates, buffer fires.

    Also persists non-triggered state changes. Extracted from
    _cycle_process_agent to reduce CC there."""
    matches, observations = _cycle_evaluate_agent(
        agent, context, cfg, now, alert_state, bypass_schedule=bypass_schedule,
    )
    # Grammar-unification plan, Design item 0 — preamble execution runs
    # right after condition evaluation, UNCONDITIONALLY (before the
    # in_cooldown check below, and regardless of `matches`) — same
    # "every poll cycle this agent is evaluated" spirit as the recovery
    # pass immediately below, and the natural place in this function's
    # control flow given `_cycle_evaluate_agent` itself is a sync `def`
    # (many existing tests call it directly and expect a sync tuple
    # return, so it was not converted to async — see
    # `_cycle_run_preamble`'s own docstring for the per-entry split).
    await _cycle_run_preamble(
        agent, context, now, sim_mode=sim_mode, replay_mode=replay_mode,
        bypass_schedule=bypass_schedule, bypass_suppression=bypass_suppression,
        alert_state=alert_state, broadcast_fn=broadcast_fn,
    )
    if _cycle_agent_is_preamble_only(agent):
        # A preamble-only statement's `conditions` is the always-true
        # sentinel leaf, not a real breach condition — it must never
        # drive the normal match/recovery/debounce/buffer-fire/cooldown
        # machinery (see `_cycle_agent_is_preamble_only`'s own docstring
        # for the confirmed spurious-rich-alert failure mode this
        # guards against). The preamble itself already ran above; there
        # is nothing else for this agent to do this tick.
        return
    # Recovery pass runs UNCONDITIONALLY, on the RAW evaluator result —
    # before debounce filtering (which can suppress `matches` to [] for
    # reasons unrelated to the underlying condition, e.g. "not sustained
    # long enough yet") and regardless of whether `matches` is empty this
    # tick (fix #5/#9: a fully-recovered tick, matches == [], is exactly
    # the case whose latches need clearing). Skipped entirely in sim mode
    # bypass_suppression runs (isolated single-agent "run in simulator"),
    # which don't use the latch at all.
    #
    # Runs even when the agent is in agent-level cooldown (`in_cooldown`)
    # — cooldown must block RE-FIRING only. Pre-fix, `_cycle_in_cooldown`
    # sat inside `_ae_cycle_pre_gates_pass` and returned early BEFORE this
    # function (and therefore this recovery pass) ever ran, so a agent
    # stuck in cooldown never cleared a recovered latch until the
    # cooldown window itself elapsed.
    if not bypass_suppression:
        # sim OR replay routes through the isolated store — replay
        # passes sim_mode=False (deliberately distinct, see
        # _cycle_process_agent), so sim_mode alone under-selects here;
        # without replay_mode a replay tick would run recovery against
        # the LIVE _V2_LATCH using historical values, clearing a real
        # breach's latch (next live tick re-fires as a duplicate) or
        # wrongly suppressing one.
        store = alert_state.setdefault('_sim_latch', {}) if (sim_mode or replay_mode) else None
        _v2_apply_recovery(agent, observations, store=store)

    if in_cooldown:
        # Re-fire/escalation stays gated — only the recovery pass above
        # is exempt from agent-level cooldown.
        return

    matches, debounce_new_first_true_at, debounce_first_true_changed = (
        _cycle_apply_debounce(agent, matches, now, sim_mode=sim_mode)
    )
    debounce_min = int(getattr(agent, "debounce_minutes", 0) or 0)

    if matches and sim_mode and _cycle_shadow_lifespan_exhausted(agent, alert_state):
        return

    triggered = _cycle_maybe_buffer_fire(
        agent, matches,
        now=now,
        bypass_suppression=bypass_suppression,
        bypass_schedule=bypass_schedule,
        sim_mode=sim_mode,
        alert_state=alert_state,
        cfg=cfg,
        broadcast_fn=broadcast_fn,
        debounce_min=debounce_min,
        pending_dispatches=pending_dispatches,
        replay_mode=replay_mode,
    )

    if not bypass_schedule and not triggered:
        await _cycle_persist_untriggered_state(
            agent,
            debounce_first_true_changed=debounce_first_true_changed,
            debounce_new_first_true_at=debounce_new_first_true_at,
            broadcast_fn=broadcast_fn,
        )


async def _cycle_process_agent(
    agent, *, agents, context: dict, cfg: dict,
    now, any_market_open: bool,
    bypass_schedule: bool, bypass_suppression: bool,
    broadcast_fn, pending_dispatches: list,
) -> None:
    """Evaluate a single agent within a run_cycle tick.

    Encapsulates the gate chain, debounce, shadow-lifespan check, suppression
    buffering and non-triggered persist so run_cycle's top-level body stays
    below the D-grade threshold.
    """
    if await _cycle_maybe_expire_lifespan(
        agent, now, bypass_schedule=bypass_schedule, broadcast_fn=broadcast_fn
    ):
        return

    if not _ae_cycle_pre_gates_pass(agent, now, any_market_open=any_market_open,
                                    bypass_schedule=bypass_schedule):
        return

    alert_state = context.get("alert_state") or {}
    sim_mode = bool(alert_state.get("sim_mode") or context.get("sim_mode"))
    # replay driver sets alert_state={"replay_mode": True} + context
    # sim_mode=False (deliberately distinct from sim_mode) — a replay
    # cycle's `now` is a historical/scenario timestamp, so it must be
    # excluded from the live-only day-rollover reset the same way
    # sim_mode is (see _maybe_reset_v2_state docstring).
    replay_mode = bool(alert_state.get("replay_mode") or context.get("replay_mode"))
    _maybe_reset_v2_state(
        now.date() if hasattr(now, 'date') else None,
        live=not (sim_mode or replay_mode),
    )

    # Agent-level cooldown (Agent.status=="cooldown" + last_triggered_at +
    # cooldown_minutes) is evaluated HERE, separately from
    # _ae_cycle_pre_gates_pass — it must not prevent evaluation, only
    # gate re-firing, so it's threaded into _ae_cycle_eval_and_buffer as
    # a flag rather than blocking the call entirely.
    in_cooldown = _cycle_in_cooldown(agent, bypass_schedule=bypass_schedule)

    # Fix #6a — the whole-agent "pure rate metric" baseline gate is gone;
    # _cycle_evaluate_agent now computes `baseline_live` once per agent
    # and threads it onto the Context so each rate LEAF self-gates
    # (agent_evaluator.Context.rate_abs/rate_pct), letting a mixed
    # agent's non-rate leaves keep evaluating during the opening window.
    await _ae_cycle_eval_and_buffer(
        agent, context, cfg, now,
        alert_state=alert_state, sim_mode=sim_mode,
        bypass_schedule=bypass_schedule, bypass_suppression=bypass_suppression,
        broadcast_fn=broadcast_fn, pending_dispatches=pending_dispatches,
        in_cooldown=in_cooldown,
        replay_mode=replay_mode,
    )


async def run_cycle(context: dict, broadcast_fn=None,
                    only_agent_ids: list[int] | None = None,
                    bypass_schedule: bool = False,
                    bypass_suppression: bool = False):
    """
    Main agent evaluation cycle. Called from background.py every refresh.

    Args:
        context: dict with sum_holdings, sum_positions, df_margins, now, seg_state
        broadcast_fn: WebSocket broadcast function
        only_agent_ids: when non-empty, restrict evaluation to these agent
                        IDs and include them regardless of `status` — lets the
                        simulator dry-run an inactive agent without flipping
                        it on globally.
        bypass_schedule: when True, ignore the market_hours gate, the DB
                        cooldown status, and the rate-metric baseline offset.
                        The simulator uses this because sim ticks aren't
                        tied to wall-clock market hours.
        bypass_suppression: when True, ALSO skip the per-agent suppression
                        latch. Reserved for isolated single-agent "Run in
                        Simulator" runs where the operator wants every click
                        to fire; general sim runs keep suppression on so a
                        prolonged breach fires once, not every tick.
    """
    now = context.get("now")
    if not now:
        return

    # Deploy-survival latch hydration (fixes #7/#8/#9's "Also fold in") —
    # no-op after the first successful/attempted call this process.
    await _v2_hydrate_latch()

    # Tier-suppression buffer — fires accumulate here during the per-agent
    # loop, then a single post-loop pass computes topic-scoped suppression
    # and dispatches the survivors. State mutations (cooldown latch,
    # lifespan shadow) still happen inline so cross-tick semantics are
    # unchanged; only the push notification + action execution defer.
    # Each entry: {agent, matches, result, sim_mode, alert_state}.
    pending_dispatches: list[dict] = []

    agents = await _cycle_load_agents(only_agent_ids)
    if not agents:
        return

    context["log_records_by_agent"] = await _cycle_resolve_log_records_by_agent(context, agents)

    # Build base context BEFORE _update_pnl_history (fix #6b — the
    # segment-open flags computed here drive whether/how this tick's P&L
    # snapshot gets recorded; the old ordering called _update_pnl_history
    # first, so it never had this information). When the simulator passes
    # a `market_state` override dict on the context, forward it so the
    # per-segment open flags reflect the simulated clock (e.g.
    # "pre_close" preset) instead of real wall-clock time.
    # _build_context can do a blocking HTTP GET to nseindia.com when
    # the holidays cache is cold (once per day per exchange). Offload
    # to a thread so the agent tick doesn't stall the event loop.
    base_ctx = await asyncio.to_thread(
        _build_context, now, sim_overrides=context.get("market_state")
    )

    # Determine whether NSE/MCX are currently open (for schedule filtering)
    nse_open_flag = bool(base_ctx.get("nse_open"))
    mcx_open_flag = bool(base_ctx.get("mcx_open"))
    any_market_open = nse_open_flag or mcx_open_flag

    # Market-cycle event tokens (2026-10-22) — thread `base_ctx`'s
    # per-segment flags into `context` under a key distinct from
    # `market_state` (the sim-override INPUT above) so `_cycle_evaluate_
    # agent` can hand it to V2Context as `segment_flags` — the first live
    # reader of this dict (see `Context.segment_flags`'s own docstring,
    # agent_evaluator.py, for why it isn't folded into `market_state`).
    context["segment_flags"] = dict(base_ctx)

    # Append the current P&L snapshot to alert_state.pnl_history so the
    # rate evaluator has samples to compute ΔP&L/min against. The
    # background performance task and the simulator both pass the same
    # long-lived `alert_state` dict, so each run_cycle call grows the
    # history one entry per (section, scope) bucket.
    #
    # Fix #6b — under bypass_schedule (sim), always record unconditionally
    # (market_state=None) — sim ticks aren't tied to wall-clock market
    # hours, so "is a segment open" isn't a meaningful gate for a
    # scenario the operator is explicitly driving. On the live path, pass
    # base_ctx so the segment-anchored baseline + closed-market skip apply.
    _alert_state = context.get("alert_state")
    if _alert_state is not None:
        _update_pnl_history(
            _alert_state, now,
            context.get("sum_positions"),
            context.get("sum_holdings"),
            market_state=None if bypass_schedule else base_ctx,
        )
        # Underlying-divergence feature — sibling writers, same call site,
        # same tick, run immediately after _update_pnl_history so they can
        # read the session_date that call just set/reconciled. See
        # grammar.py's module comment above `_scope_positions_any_
        # underlying` for the full design.
        _position_rows = context.get("position_rows") or []
        _sum_positions = context.get("sum_positions")
        _update_underlying_theo_baseline(
            _alert_state, now, _position_rows, context.get("spot_prices") or {},
            sum_positions=_sum_positions,
        )
        _update_underlying_pnl_history(
            _alert_state, now, _position_rows, sum_positions=_sum_positions,
            market_state=None if bypass_schedule else base_ctx,
        )
        # Portfolio-wide theoretical-total-loss history (2026-11-28
        # `loss-positions-total` redesign) — same call site, same tick,
        # feeds leaf 2's (theo_total_rate_abs/pct) rate window. Wrapped
        # defensively (belt-and-suspenders on top of this writer's own
        # internal safe-qty guards) — this call sits upstream of EVERY
        # agent's evaluation this tick; an uncaught exception here must
        # never abort the whole cycle for every other agent too.
        try:
            _update_portfolio_theo_total_history(
                _alert_state, now, _position_rows, context.get("spot_prices") or {},
                context.get("df_margins"), sum_positions=_sum_positions,
                market_state=None if bypass_schedule else base_ctx,
            )
        except Exception as _theo_hist_exc:
            logger.warning(
                f"[AGENT-ENGINE] portfolio theo-total history writer failed "
                f"(non-fatal, skipping this tick's sample): {_theo_hist_exc}"
            )

        # Portfolio-wide underlying-divergence rate history (2026-12
        # `loss-positions-underlying-divergence` total-portfolio
        # redesign) — same call site, same tick, feeds the divergence
        # agent's own rate leaf (divergence_total_rate_abs/pct). The
        # try/except is extracted to `_ae_dispatch_divergence_total_
        # history_writer` (not inlined here) so this call site costs
        # `run_cycle` a single extra line, keeping it under the radon
        # complexity gate — the theo-total writer's own INLINE try/
        # except immediately above already pushes this function close
        # to the threshold on its own.
        _ae_dispatch_divergence_total_history_writer(
            _alert_state, now, _position_rows, context, _sum_positions,
            bypass_schedule=bypass_schedule, base_ctx=base_ctx,
        )

        # NavStrip "Adjusted Market Change" live-read cache — same call
        # site, same tick, same inputs already assembled above. `sim_mode`/
        # `replay_mode` derived the SAME way `_cycle_process_agent` does at
        # its own corresponding lines, never independently re-derived, so a
        # sim/replay run can never leak a fabricated value onto the live
        # NavStrip. Wrapped defensively for the same reason the call above
        # is: this sits upstream of every agent's evaluation this tick.
        try:
            _sim_mode_tick = bool(_alert_state.get("sim_mode") or context.get("sim_mode"))
            _replay_mode_tick = bool(_alert_state.get("replay_mode") or context.get("replay_mode"))
            _publish_live_theo_daily_loss(
                alert_state=_alert_state, now=now, position_rows=_position_rows,
                spot_prices=context.get("spot_prices") or {}, sum_positions=_sum_positions,
                sim_mode=_sim_mode_tick, replay_mode=_replay_mode_tick,
            )
        except Exception as _theo_daily_pub_exc:
            logger.warning(
                f"[AGENT-ENGINE] live theo-daily-loss publish failed "
                f"(non-fatal, keeping last cached value): {_theo_daily_pub_exc}"
            )

    # Hoist _v2_cfg() outside the per-agent loop — it reads global Settings
    # rows and has no per-agent dependency. Avoids 15 redundant dict lookups
    # per run_cycle tick.
    cfg = _v2_cfg()

    for agent in agents:
        await _cycle_process_agent(
            agent, agents=agents, context=context, cfg=cfg,
            now=now, any_market_open=any_market_open,
            bypass_schedule=bypass_schedule, bypass_suppression=bypass_suppression,
            broadcast_fn=broadcast_fn, pending_dispatches=pending_dispatches,
        )

    # ── Post-loop: topic-scoped tier suppression + dispatch survivors ────
    if pending_dispatches:
        await _cycle_dispatch_survivors(pending_dispatches, now, context, broadcast_fn)


# Audit finding #5 (2026-11-24): a same-cycle topic tie-break could
# silence the loser for its FULL standing cooldown (e.g. 1320 min for
# the expiry agents sharing topic='expiry_warning') with no near-term
# retry. 5 minutes, not immediate — avoids hammering the same tie
# every engine tick while still recovering far faster than the full
# cooldown.
_TOPIC_LOSS_RETRY_MINUTES = 5.0


def _ae_shrink_topic_loser_cooldown(agent, entry: dict, now) -> None:
    """Rewind this agent's own just-written per-leaf latch timestamps
    (`_V2_LATCH`, written moments ago by `_v2_apply_escalation_gate`
    during THIS SAME tick's evaluation, before topic suppression was
    even computed) so its effective remaining cooldown becomes
    `_TOPIC_LOSS_RETRY_MINUTES` instead of the agent's full
    `cooldown_minutes` — the loser gets a near-term retry rather than
    going silent for the rest of the day.

    Live-only: sim/replay ticks use an isolated per-run latch store
    (`alert_state['_sim_latch']`, not reachable here) and are
    deliberately skipped — never touch the shared `_V2_LATCH` from a
    sim/replay tick.

    Only rewinds a key whose `ts` is still THIS tick's `now` (the
    defensive check `prev['ts'] == now`) — i.e. genuinely just written
    by this same evaluation, never an older, unrelated latch entry
    that happens to share a key by coincidence.
    """
    if entry.get('sim_mode') or entry.get('replay_mode'):
        return
    cooldown_min = getattr(agent, 'cooldown_minutes', None) or 30
    if cooldown_min <= _TOPIC_LOSS_RETRY_MINUTES:
        return  # already shorter than the retry floor — nothing to shrink
    rewound_ts = now - timedelta(minutes=(cooldown_min - _TOPIC_LOSS_RETRY_MINUTES))
    latched = entry.get('latched_matches')
    if latched is None:
        latched = entry.get('matches') or []
    for m in latched:
        key = _latch_key(agent.slug, m)
        prev = _V2_LATCH.get(key)
        if prev is not None and prev.get('ts') == now:
            prev['ts'] = rewound_ts


async def _ae_dispatch_suppressed_entry(entry: dict, suppressed_ids: dict,
                                       broadcast_fn, now=None) -> None:
    """Emit an audit-log event for a suppressed fire and broadcast state.

    No push notification or action execution. Extracted from
    _cycle_dispatch_survivors to reduce CC there."""
    agent        = entry['agent']
    result       = entry['result']
    sim_mode_p   = entry['sim_mode']
    replay_mode_p = entry.get('replay_mode', False)
    matches_     = entry.get('matches') or []
    if now is not None:
        _ae_shrink_topic_loser_cooldown(agent, entry, now)
    # Fix (2026-10): hydration must latch only the escalation-gated subset,
    # not every raw breaching match — see _v2_build_evalresult's docstring.
    # Falls back to matches_ when the caller (e.g. a test building this
    # entry directly) didn't thread 'latched_matches' through.
    latched_     = entry.get('latched_matches')
    if latched_ is None:
        latched_ = matches_
    supp_by      = suppressed_ids[agent.id]
    topic        = getattr(agent, 'topic', 'general')
    detail_text = (
        f"Suppressed by higher-tier agent '{supp_by}' in topic '{topic}'."
    )
    # Audit finding #5 (2026-11-24): cheap, always-on visibility — the
    # loser's loss used to be observable only via the audit-log
    # 'triggered_suppressed' event below, with no plain-text trace. A
    # same-topic tie is otherwise easy to miss entirely.
    logger.info(
        "Agent engine: topic tie-break — '%s' suppressed by '%s' in "
        "topic '%s' (retry in ~%.0f min instead of the full cooldown)",
        agent.slug, supp_by, topic, _TOPIC_LOSS_RETRY_MINUTES,
    )
    detail: dict = {'matches': matches_,
                    'latched_matches': latched_,
                    'suppressed_by': supp_by,
                    'topic': topic,
                    'tier':  getattr(agent, 'tier', 'medium')}
    if replay_mode_p:
        # Same marker _v2_build_evalresult stamps for the survivor path
        # — _hydrate_latch_from_rows checks this to skip replay-authored
        # rows on restart (replay passes sim_mode=False, so the SQL-level
        # AgentEvent.sim_mode.is_(False) filter alone does not exclude them).
        detail['replay_mode'] = True
    try:
        await log_event(
            agent, 'triggered_suppressed',
            f"{result.condition_text} — {detail_text}",
            # 'latched_matches' is required here for the SAME reason the
            # 'triggered' path (_v2_build_evalresult) writes it:
            # _hydrate_latch_from_rows reads detail['latched_matches'] to
            # reconstruct _V2_LATCH on process restart. Without it every
            # suppressed fire hydrates as an empty latch — a standing
            # breach that was suppressed (not silenced by recovery) would
            # incorrectly appear "never fired" after a deploy.
            detail=detail,
            sim_mode=sim_mode_p,
            # Sprint 18 (D5) — threaded so `_log_event()`'s own mode
            # fallback (sim/replay/None, when no resolved `mode` is
            # passed) can tell a suppressed REPLAY fire apart from a
            # suppressed live one. No action/alert is dispatched for a
            # suppressed entry, so there is no resolved bare mode to
            # pass here — only the fallback applies, same as every
            # other pre-Sprint-18 `log_event()` caller.
            replay_mode=replay_mode_p,
        )
    except Exception as _le:
        logger.debug(f"suppressed-event log failed: {_le}")
    if broadcast_fn:
        broadcast_fn('agent_state', {
            'slug': agent.slug,
            'status': 'suppressed',
            'suppressed_by': supp_by,
        })










async def _ae_dispatch_survivor_entry(entry: dict, now, context: dict,
                                      broadcast_fn) -> None:
    """Commit all side-effects for a surviving (non-suppressed) fire.

    Writes DB state, broadcasts WS status, sends rich alert / dispatch,
    and executes actions. Extracted from _cycle_dispatch_survivors."""
    agent       = entry['agent']
    matches_    = entry['matches']
    result      = entry['result']
    sim_mode_p  = entry['sim_mode']
    # 2026-10-31 fix — entry already carries 'replay_mode' (set by the
    # buffer-time code alongside 'sim_mode'), but this function never
    # read it, so a replay-driven alert reached _v2_send_rich_alert
    # below with no way to tag itself [REPLAY] — it read identically to
    # a real live breach. See _agent_execution_mode_tag's docstring.
    replay_mode_p = entry.get('replay_mode', False)

    # audit-1/F7 fix — install a fresh, empty per-ENTRY memo on the
    # shared `context` dict for the duration of this one agent-action
    # fire only (see `actions._HALT_MEMO_KEY`'s own docstring for why
    # this must be scoped to one entry, never the whole `run_cycle()`
    # tick: `context` is the SAME object shared across every agent
    # evaluated this tick, so a tick-wide cache would let a LATER
    # agent's dispatch silently reuse an EARLIER agent's halt read,
    # even if the flag flipped in between — the identical class of bug
    # this fix exists to close, just moved from "alert vs. dispatch of
    # the SAME agent" to "agent A vs. agent B"). `actions.
    # resolve_halt_once()` — called from both `_v2_send_rich_alert`'s
    # own `_agent_execution_mode_tag()` → `_resolve_agent_mode_bare()`
    # below AND `execute()` later in this function via `_ae_dispatch_
    # actions` — fills this memo on whichever of the two runs FIRST
    # for this entry and lets the other reuse it; this is lazy, not an
    # eager pre-resolution, so an alert-only agent with genuinely
    # nothing to report still pays zero DB round-trips for halt (see
    # the `RICH_ALERT_NOTHING_TO_REPORT` branch below). The `finally`
    # removes the memo unconditionally, so a raised exception anywhere
    # in this entry's processing can never leak it into the next
    # entry's turn.
    from backend.api.algo.actions import _HALT_MEMO_KEY
    context[_HALT_MEMO_KEY] = {}
    try:
        await _ae_dispatch_survivor_entry_body(
            entry, now, context, broadcast_fn, agent=agent,
            matches_=matches_, result=result, sim_mode_p=sim_mode_p,
            replay_mode_p=replay_mode_p,
        )
    finally:
        context.pop(_HALT_MEMO_KEY, None)


async def _ae_dispatch_survivor_entry_body(
    entry: dict, now, context: dict, broadcast_fn, *, agent, matches_,
    result, sim_mode_p: bool, replay_mode_p: bool,
) -> None:
    """The real body of `_ae_dispatch_survivor_entry`, extracted so the
    per-entry halt-memo install/cleanup (`try`/`finally` in the caller)
    wraps the WHOLE entry — including any `execute()` fan-out inside
    `_ae_dispatch_actions` below — without this function itself having
    to re-derive `agent`/`matches_`/`result`/`sim_mode_p`/`replay_mode_p`
    from `entry` a second time."""
    # Sprint 11 — replay's result-capture hook. `context["on_fire"]` is
    # only ever set by `ReplayDriver._async_run_cycle()`
    # (backend/api/algo/replay/driver.py); every other caller (live
    # run_cycle, the simulator) leaves it unset, making this a no-op
    # everywhere except a real replay tick. Placed before the DB
    # status write / rich-alert dispatch below, and wrapped in its own
    # try/except, so a broken callback or a downstream alert exception
    # can never suppress an already-observed replay result.
    on_fire_cb = context.get("on_fire")
    if on_fire_cb is not None:
        try:
            await on_fire_cb(agent, "triggered", result.detail)
        except Exception as e:
            logger.warning(
                f"[REPLAY] on_fire callback failed for {agent.slug}: {e}"
            )

    # Fix #7 — the per-key latch is already updated at buffer-time
    # (`_cycle_maybe_buffer_fire` → `_v2_reconcile_latch`), BEFORE
    # topic-tier suppression runs, so a suppressed fire's latch is
    # recorded exactly like a survivor's — no separate write needed here.
    if not entry.get('bypass_schedule', False):
        new_status_p   = entry['new_status']
        debounce_min_p = entry.get('debounce_min', 0)
        async with async_session() as session:
            db_values: dict = dict(
                status=new_status_p,
                last_triggered_at=datetime.now(timezone.utc),
                trigger_count=Agent.trigger_count + 1,
            )
            # Phase 21 — clear the debounce latch after a fire.
            if debounce_min_p > 0:
                db_values["condition_first_true_at"] = None
            await session.execute(
                update(Agent).where(Agent.id == agent.id).values(**db_values)
            )
            await session.commit()
        if broadcast_fn:
            broadcast_fn("agent_state", {"slug": agent.slug, "status": new_status_p})

    # Design item 0.C (grammar-unification plan) — a cycle agent whose
    # compiled DO clause produced a genuine `alert(...)` call
    # (`has_explicit_alert=True`, set ONLY by the frontend compiler when
    # `doResult.events.length > 0`) owns its own alert config: skip the
    # automatic kind/threshold rich-alert table and let the normal
    # events.dispatch() call below (which already reads `agent.events`)
    # deliver it instead. `is True` (not a bare truthy check) and the
    # `agent.events` non-empty requirement are both deliberate: a bare
    # `getattr(..., False)` truthy check mis-fires on an unconfigured
    # MagicMock test double (auto-vivifies to a truthy child Mock); the
    # `agent.events` check guards against a stale True flag with an
    # emptied-out events list sending nothing at all — fall back to the
    # rich alert in that case instead. Every currently-saved agent has
    # `has_explicit_alert=False` (server_default='false', backfilled on
    # every pre-existing row), so this is a pure backward-compatible
    # opt-in. See `backend/tests/test_agent_preamble_execution.py`
    # section 7 for the `_LOSS_AGENT_DEFAULTS` evidence of why a bare
    # `bool(agent.events)` check was rejected as the discriminator — a
    # CLAUDE.md entry covering this lands with this item's doc-sync pass.
    use_explicit_alert = (
        getattr(agent, "has_explicit_alert", False) is True
        and bool(agent.events)
    )
    if use_explicit_alert:
        rich_result = False
    else:
        rich_result = await _v2_send_rich_alert(
            agent, matches_, now, sim_mode=sim_mode_p, context=context,
            eval_result=result, replay_mode=replay_mode_p,
        )
    # 2026-11-30 fix — `RICH_ALERT_NOTHING_TO_REPORT` (the expiry
    # pre-close alert's own empty-scan case) means there is genuinely
    # nothing to report this cycle. Skip dispatch() AND the
    # `agent_alert` broadcast entirely — treating this like `True`
    # below would only skip telegram/email/ntfy, while dispatch()'s
    # "log" channel (every pre-close agent's `events` includes it)
    # would still emit a log-channel `alert_event="breach"` record via
    # `_emit_breach_record`, `_log_event()` would still write an
    # `AgentEvent` "triggered" row (visible on the Alerts tab), and the
    # broadcast below would still push an `agent_alert` live-feed event
    # — moving the exact noise this fix exists to eliminate onto three
    # different surfaces instead of removing it. DB status/cooldown
    # bookkeeping above is UNCHANGED either way, preserving today's
    # re-check cadence (see `_v2_expiry_preclose_alert_section`'s own
    # docstring). audit-1/F7: this early-exit path never touches the
    # per-entry halt memo installed by the caller — `_resolve_agent_
    # mode_bare()` is never reached here, so `resolve_halt_once()` is
    # never called, so there is still zero DB round-trip cost on this
    # path, exactly as before this fix.
    if rich_result != RICH_ALERT_NOTHING_TO_REPORT:
        rich_sent = bool(rich_result)
        # Rich alert (telegram+email+ntfy table) runs first via alert_utils._dispatch
        # -> _alert_route, which already routes telegram/email/ntfy per
        # alert_routing.agent_alert in backend_config.yaml. If it succeeded, skip
        # all three of those channels in dispatch() below — sending them again
        # there would duplicate every rich-alert fire (confirmed live incident:
        # 4 duplicate ntfy pushes for one MCX pre-close event). log / websocket /
        # inapp always run via dispatch() regardless — they have no rich-path
        # equivalent. The explicit-alert path normally skips nothing here —
        # there is no rich alert to duplicate against, so every channel in
        # `agent.events` (including telegram/email/ntfy) fires through the
        # one normal path.
        #
        # Defense-in-depth, not a confirmed leak: telegram/email/ntfy are
        # `_RECORDED_CHANNELS` (events.py) — they never reach dispatch()'s
        # own direct-send branch regardless of `skip_channels`; they're
        # queued via `_emit_breach_record` into event_agents.py's log-tag
        # pipeline, which has ITS OWN independent sim-notify gate
        # (`dispatch_rows()`'s `extra["sim_mode"]`/`_sim_notify_allowed()`
        # check, keyed off `_emit_breach_record`'s own `sim_mode` field —
        # already correctly suppresses a sim-mode breach record there). This
        # mirrors `_v2_send_rich_alert`'s own belt-and-suspenders double-gate
        # (it ALSO checks `_ae_sim_notify_suppressed` even though the same
        # downstream gate exists) rather than inventing a new pattern — same
        # reasoning as the preamble `alert` entry's identical skip_channels
        # computation in `_cycle_dispatch_preamble_entry`.
        sim_notify_suppressed = use_explicit_alert and _ae_sim_notify_suppressed(agent, sim_mode_p)
        skip = (
            frozenset({'telegram', 'email', 'ntfy'})
            if (rich_sent or sim_notify_suppressed) else frozenset()
        )
        # Sprint 17 — resolved here, not on the RICH_ALERT_NOTHING_TO_
        # REPORT early-exit path above (no wasted halt-flag resolution
        # when there's genuinely nothing to dispatch). On the rich path
        # this is a second `_resolve_agent_mode_bare()` CALL for this
        # same fire (`_v2_send_rich_alert` already resolved its own
        # copy above, for the rich-alert table) — but, as of audit-1/F7
        # (the per-entry halt memo the caller installs; see `actions.
        # _HALT_MEMO_KEY`'s own docstring), it no longer costs a second
        # DB round-trip: both this call and the one inside `_v2_send_
        # rich_alert` go through `resolve_halt_once()`, which fills the
        # memo on the FIRST of the two calls and lets the second reuse
        # it. Only the function CALL itself (the action-type scan, the
        # `_resolve_mode()` precedence check) is repeated, which is
        # cheap.
        #
        # Sprint 18 — calls `_resolve_agent_mode_bare()` directly (not
        # `_agent_execution_mode_tag()`), so THIS call yields both
        # `mode_tag` (via the shared `_MODE_TAG_FOR` lookup) and the
        # bare `resolved_mode` `dispatch()` persists into the new
        # `AgentEvent.mode` column — from the one value the shared
        # per-entry halt memo already fixed for this whole dispatch
        # event.
        resolved_mode = await _resolve_agent_mode_bare(
            agent, sim_mode=sim_mode_p, replay_mode=replay_mode_p, context=context,
        )
        mode_tag = _MODE_TAG_FOR.get(resolved_mode, "")
        await dispatch(agent, result, broadcast_fn, sim_mode=sim_mode_p, skip_channels=skip,
                       context=context, replay_mode=replay_mode_p, mode_tag=mode_tag,
                       resolved_mode=resolved_mode)
        # The explicit-alert path still needs the UI "agent fired" websocket
        # broadcast — dispatch() above only broadcasts a websocket/inapp
        # event when `agent.events` itself names that channel; this is a
        # SEPARATE, always-expected live-feed signal the rich-alert path
        # already provided, which must not go dark just because the operator
        # chose explicit alert config over the automatic table.
        if (rich_sent or use_explicit_alert) and broadcast_fn:
            broadcast_fn('agent_alert', {
                'slug': agent.slug,
                'message': result.condition_text,
                'timestamp': now.isoformat(),
                'sim_mode': sim_mode_p,
            })
    if agent.actions:
        # audit-1/F7 — `execute()` (reached inside `_ae_dispatch_
        # actions`, possibly multiple times for a Sprint 16 row-ref
        # fan-out) shares the SAME per-entry halt memo the caller
        # installed on `context`, via `resolve_halt_once()`. Whichever
        # of this call or the `_resolve_agent_mode_bare()` call above
        # ran first for this entry already paid the one DB round-trip;
        # this reuses it — for the single-execution path, and for row 0
        # of a multi-row fan-out. audit-2/G4 — `_ae_dispatch_actions`'s
        # own fan-out loop gives every row AFTER the first its own
        # fresh, independent memo instead, so a flag flip mid-fan-out
        # (while an earlier row's `execute()` is still mid-broker-call)
        # is always re-checked, never silently reused from a stale
        # earlier read. See that function's own loop comment for why.
        await _ae_dispatch_actions(entry, agent, context, sim_mode_p)


async def _ae_dispatch_actions(entry: dict, agent, context: dict, sim_mode_p: bool) -> None:
    """Run `agent.actions` for one survivor entry — single-execution path
    (today's unconditional behavior, byte-identical) or Sprint 16 fan-out,
    chosen by `_ae_actions_use_row_ref`. Extracted from
    `_ae_dispatch_survivor_entry` to keep it below the complexity gate."""
    if not _ae_actions_use_row_ref(agent.actions):
        # No action in this agent's chain references matched-row data
        # ($row) — fire EXACTLY as before this sprint: once, with
        # account="TOTAL". This is the backward-compatibility guarantee,
        # true BY CONSTRUCTION for every agent that predates Sprint 16
        # (none can contain $row) — see _ae_actions_use_row_ref's
        # docstring for why fan-out is gated on $row usage rather than on
        # condition scope alone (whole-scope "sweep" actions like
        # chase_close_positions / expiry_auto_close must never be
        # re-invoked once per row).
        action_ctx = dict(context)
        action_ctx["account"] = "TOTAL"
        action_ctx["sim_mode"] = sim_mode_p
        await execute(agent, agent.actions, action_ctx)
        return

    # Sprint 16 fan-out — fire agent.actions once PER MATCHED ROW in
    # entry['fire_matches'] (the raw per-row matches whose key passed
    # the escalation gate this tick — see _cycle_maybe_buffer_fire's
    # derivation comment; deliberately NOT entry['matches'], which
    # _cycle_dispatch_survivors' topic merge can extend with a SIBLING
    # agent's rows). Falls back to 'latched_matches'/'matches' only for
    # an entry built by a caller that predates 'fire_matches' (none exist
    # on the real dispatch path today — defensive compatibility guard
    # only).
    fire_matches = entry.get('fire_matches')
    if fire_matches is None:
        fire_matches = entry.get('latched_matches') or entry.get('matches') or []
    fanout = _ae_fanout_matches(fire_matches)
    if not fanout:
        # Defensive only — _cycle_maybe_buffer_fire never buffers an
        # entry with empty latched_matches (`if not effective: return
        # False`), so this is unreachable on the real dispatch path.
        # Guarantees the agent still fires once — today's unconditional
        # behavior — rather than silently firing zero times if some
        # future caller ever violates that invariant.
        fanout = [{}]
    # audit-2/G4 fix — `action_ctx = dict(context)` below is a SHALLOW
    # copy: every row's `action_ctx[_HALT_MEMO_KEY]` is a reference to
    # the SAME memo dict object `_ae_dispatch_survivor_entry` installed
    # on the shared `context` for this whole entry (see that constant's
    # own docstring). For a single-row fan-out that's fine — it's the
    # same one-memo-per-entry contract the single-execution path above
    # already relies on. But for a MULTI-row fan-out, `execute()` can
    # run real broker calls (e.g. `chase_order()`) that take real
    # wall-clock seconds-to-minutes per row, and rows are awaited
    # sequentially in this loop — so row 2's `resolve_halt_once()` call
    # was silently reusing row 1's now-possibly-stale cached value
    # instead of re-checking the DB, even if an operator flipped
    # `execution.halt_live_trading` on while row 1 was still running.
    # Confirmed failure mode: LOCK is off when row 1 reads it; the
    # operator flips LOCK on; rows 2..N still dispatch LIVE, frozen from
    # before the operator's action — directly undermining the prod kill
    # switch's core guarantee in exactly the scenario it exists for.
    #
    # Fix (per advisor review): row 0 keeps sharing the entry-level
    # memo — its gap from the alert's own earlier read is the SAME gap
    # the single-execution path above already accepts under audit-1/F7,
    # and `_v2_send_rich_alert`'s mode tag is computed BEFORE this loop
    # ever runs, so it's only ever meaningful for a single-row fan-out
    # anyway (its own `matches_` param is the WHOLE entry's matches,
    # not any one row — for a genuine multi-row fan-out there is no
    # single row the alert's tag is "about"). Every row AFTER the
    # first gets its OWN fresh, independent memo dict, so its
    # `resolve_halt_once()` call inside `execute()` always pays for a
    # new DB round-trip rather than reusing a value that may now be
    # stale — closing the staleness gap for every row an operator could
    # plausibly intervene between. `execute()` itself reads `resolve_
    # halt_once()` exactly once PER ACTION in the row's own chain
    # (audit-2/P1-2 narrowed this from "exactly once per call" to
    # "once per action" — see that fix's own comment in `actions.py`
    # for the within-chain staleness gap it closes), but still only
    # ONE call into the memo this loop hands it — giving row N its own
    # fresh memo here cannot introduce a SECOND disagreeing read for
    # THAT row's own first action; every action after the first in
    # that row's chain re-reads independently of this row-level memo
    # entirely (P1-2 never reads or writes `_HALT_MEMO_KEY` for those).
    from backend.api.algo.actions import _HALT_MEMO_KEY
    for i, match_entry in enumerate(fanout):
        action_ctx = dict(context)
        if i > 0:
            action_ctx[_HALT_MEMO_KEY] = {}
        acct = match_entry.get('account')
        # Classified by scope SHAPE (`_ae_is_aggregate_match`), not by
        # whether `account` happens to be None — see that function's
        # docstring. A genuine per-row match whose scope carries no
        # account dimension at all (e.g. `quote.tracked` — market data
        # belongs to no account) still displays "TOTAL" here (no
        # per-account identity to show) but DOES bind its row below.
        is_aggregate = _ae_is_aggregate_match(match_entry)
        action_ctx["account"] = acct if (not is_aggregate and acct) else "TOTAL"
        action_ctx["sim_mode"] = sim_mode_p
        # Matched-row binding for bare-NAME ($row) action params — see
        # actions.py:resolve_row_ref_params for the marker shape and
        # fail-closed resolution contract. An AGGREGATE match (scope
        # ends in `.total`, or the `not` composite's synthetic entry)
        # never binds a row, even though the underlying TOTAL summary
        # row technically has an 'account' column — a $row reference
        # under an aggregate scope must fail closed (skip + log), never
        # silently resolve to the literal "TOTAL" string.
        action_ctx["_matched_row"] = None if is_aggregate else match_entry.get('row')
        action_ctx["_matched_row_scope"] = None if is_aggregate else match_entry.get('scope')
        await execute(agent, agent.actions, action_ctx)


async def _cycle_dispatch_survivors(
    pending_dispatches: list[dict],
    now,
    context: dict,
    broadcast_fn,
) -> None:
    """Post-loop: apply topic-tier suppression, then dispatch survivors.

    Suppressed agents get an audit-log entry only; no push notification and
    no action execution. Survivor agents commit all side-effects (DB state,
    WS broadcast, rich alert / dispatch, actions).
    """
    suppressed_ids, merge_map = _compute_topic_suppression(pending_dispatches)
    for entry in pending_dispatches:
        agent = entry['agent']
        if agent.id in suppressed_ids:
            await _ae_dispatch_suppressed_entry(entry, suppressed_ids, broadcast_fn, now=now)
            continue
        extra = merge_map.get(agent.id)
        if extra:
            # Fix #7 — fold suppressed same-topic siblings' rows into the
            # winner's alert body so extending dedup to equal-tier agents
            # never silently drops a row the operator would otherwise see.
            entry = dict(entry)
            entry['matches'] = list(entry['matches']) + extra
            # 2026-10 fix: stamp ONLY the winner's own escalation-gated
            # subset as latched_matches, not the merged (display-only)
            # list. The merged `extra` rows belong to DIFFERENT agents
            # (different latch slugs) — their own latches were already
            # written correctly at their own _cycle_maybe_buffer_fire
            # call. Re-latching them here under the WINNER's slug would
            # corrupt a sibling agent's re-alert timing on hydration.
            entry['result'] = _v2_build_evalresult(
                entry['matches'], agent.name,
                replay_mode=entry.get('replay_mode', False),
                latched_matches=entry.get('latched_matches'),
            )
        await _ae_dispatch_survivor_entry(entry, now, context, broadcast_fn)












# ---------------------------------------------------------------------------
# Agent-id lookup cache + chase terminal event writer
# ---------------------------------------------------------------------------

# Module-level cache: slug → DB id. Avoids a round-trip on every request.
_agent_id_cache: dict[str, int] = {}


async def get_agent_id_by_slug(slug: str) -> int | None:
    """Return the DB id for an agent slug, caching the result.

    Returns None when the slug isn't in the DB yet (e.g. on a fresh deploy
    before seed_agents() has run) so callers can skip the write gracefully.
    """
    if slug in _agent_id_cache:
        return _agent_id_cache[slug]
    try:
        async with async_session() as session:
            row = (await session.execute(
                select(Agent).where(Agent.slug == slug)
            )).scalar_one_or_none()
            if row:
                _agent_id_cache[slug] = row.id
                return row.id
    except Exception as e:
        logger.warning(f"get_agent_id_by_slug({slug!r}): DB lookup failed: {e}")
    return None


async def _get_manual_agent_id() -> int | None:
    """Back-compat shim — delegates to get_agent_id_by_slug('manual')."""
    return await get_agent_id_by_slug("manual")




async def record_manual_event(
    *,
    outcome: str,           # 'action_success' | 'action_failure'
    source: str,            # 'ticket' | 'chain' | 'command' | 'place'
    account: str,
    symbol: str,
    exchange: str,
    side: str,
    qty: int,
    mode: str,              # 'live' | 'paper' | 'draft' | 'shadow'
    order_id: str | None = None,
    error: str | None = None,
) -> None:
    """Write an agent_events row attributed to the 'manual' agent.

    Fire-and-forget: any DB error is logged + swallowed so it cannot
    break the order placement flow.
    """
    from backend.api.models import AgentEvent

    agent_id = await _get_manual_agent_id()
    if agent_id is None:
        logger.warning(
            "record_manual_event: 'manual' agent not in DB yet "
            f"(will seed on next deploy) — skipping event for {source}/{symbol}"
        )
        return

    detail: dict = {
        "source": source,
        "account": account,
        "symbol": symbol,
        "exchange": exchange,
        "side": side,
        "qty": qty,
        "mode": mode,
    }
    if order_id is not None:
        detail["order_id"] = order_id
    if error is not None:
        detail["error"] = error

    try:
        async with async_session() as session:
            session.add(AgentEvent(
                agent_id=agent_id,
                event_type=outcome,
                trigger_condition=f"manual via {source}",
                detail=_ae_detail_json_nan_safe(detail),
                sim_mode=False,
            ))
            await session.commit()
    except Exception as e:
        logger.warning(f"record_manual_event: DB write failed: {e}")


async def record_chase_terminal(
    *,
    agent_id: int | None,
    outcome: str,           # chase_fill | chase_unfilled | chase_failed | chase_cancelled
    symbol: str,
    side: str,
    qty: int,
    final_price: float | None = None,
    attempts: int = 0,
    slippage: float | None = None,
    error: str | None = None,
) -> None:
    """Write an AgentEvent row for a terminal chase lifecycle outcome.

    Attributed to the agent that originated the order (via agent_id from
    the AlgoOrder row).  When agent_id is None the write is skipped
    silently — the per-order AlgoOrderEvent timeline still captures the
    outcome via order_events.write_event(), so no information is lost.

    Fire-and-forget: any DB error is logged + swallowed.
    """
    if agent_id is None:
        return

    from backend.api.models import AgentEvent

    detail: dict = {
        "symbol": symbol,
        "side": side,
        "qty": qty,
        "attempts": attempts,
        "outcome": outcome,
    }
    if final_price is not None:
        detail["final_price"] = final_price
    if slippage is not None:
        detail["slippage"] = slippage
    if error is not None:
        detail["error"] = error

    try:
        async with async_session() as session:
            session.add(AgentEvent(
                agent_id=agent_id,
                event_type=outcome,
                trigger_condition=f"chase terminal: {symbol} {side} {qty}",
                detail=_ae_detail_json_nan_safe(detail),
                sim_mode=False,
            ))
            await session.commit()
    except Exception as e:
        logger.warning(f"record_chase_terminal: DB write failed: {e}")
