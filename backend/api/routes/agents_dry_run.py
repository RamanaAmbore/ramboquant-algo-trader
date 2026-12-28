"""Dry-run context build + gate evaluation for POST /api/agents/{slug}/dry-run.

Extracted verbatim from backend/api/routes/agents.py (no behaviour change);
agents.py re-exports every name below.
"""

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.agents")


async def _dry_run_context(now) -> dict:
    """Phase 22 — build the live context for an agent dry-run.

    Calls the same broker-aggregate helpers _task_performance uses,
    in a thread-pool. Each broker fetch wrapped in try/except so a
    single-broker outage (Groww disconnected, Kite rate-limited)
    doesn't 500 the whole dry-run — the agent just sees whatever
    DataFrames came back successfully (possibly empty).

    No new caching layer — a dry-run is a manual operator action,
    not a hot path. If it fires 2 broker calls per click, that's fine.

    Special-sessions prewarm (2026-10-20, item 1 of the 4-site residual
    sweep): `_build_context(now)` below is called inline, not via
    `asyncio.to_thread` — this coroutine IS the main loop at that point.
    It fans out over every configured `market_segments` entry via
    `_ae_segment_flags()`, which calls the sync `fetch_special_sessions()`
    per segment's `holiday_exchange`. A dry-run doesn't know in advance
    which single exchange it needs (it builds context for every segment
    at once), so the full-dataset `warm_special_sessions_cache()` fits
    better here than the per-exchange `_prewarm_special_sessions_for_
    exchange()` helper the order paths use — one await covers every
    segment's `holiday_exchange` plus NSE, matching exactly what
    `_build_context`'s per-segment loop below will need.
    """
    import asyncio
    from backend.api.background import _fetch_holdings_direct, _fetch_positions_direct
    from backend.brokers import broker_apis
    from backend.shared.helpers.summarise import (
        summarise_holdings as _summarise_holdings,
        summarise_positions as _summarise_positions,
    )
    from backend.api.algo.agent_engine import _build_context
    import pandas as pd
    loop = asyncio.get_running_loop()

    try:
        await broker_apis.warm_special_sessions_cache()
    except Exception as e:
        logger.warning(f"dry-run: warm_special_sessions_cache failed: {e}")

    async def _safe_fetch(fn, label, default):
        try:
            return await loop.run_in_executor(None, fn)
        except Exception as e:
            logger.warning(f"dry-run: {label} fetch failed (using empty): {e}")
            return default

    df_holdings, sum_h = await _safe_fetch(
        _fetch_holdings_direct, "holdings",
        (pd.DataFrame(), pd.DataFrame()),
    )
    df_positions, _ = await _safe_fetch(
        _fetch_positions_direct, "positions",
        (pd.DataFrame(), pd.DataFrame()),
    )
    df_margins = await _safe_fetch(
        lambda: pd.concat(broker_apis.fetch_margins(), ignore_index=True),
        "margins", pd.DataFrame(),
    )

    try:
        sum_holdings = _summarise_holdings(df_holdings, sum_h, None)
    except Exception as e:
        logger.warning(f"dry-run: summarise_holdings failed: {e}")
        sum_holdings = pd.DataFrame()
    try:
        sum_positions = _summarise_positions(df_positions)
    except Exception as e:
        logger.warning(f"dry-run: summarise_positions failed: {e}")
        sum_positions = pd.DataFrame()

    base = _build_context(now)
    # `_build_context` emits flat `nse_open`/`mcx_open` keys, never a
    # `segments` list — the old `any(s.get("open") for s in
    # base.get("segments", []))` always iterated an empty default and
    # was always False, so every `schedule="market_hours"` agent showed
    # as blocked in the dry-run preview regardless of real market state
    # (2026-10-20 fix, found during an audit; production run_cycle was
    # never affected — it derives this the way below already).
    base.update(
        sum_holdings=sum_holdings,
        sum_positions=sum_positions,
        df_margins=df_margins,
        watchlist_rows=[],
        any_market_open=any(base.get(k) for k in ("nse_open", "mcx_open", "cds_open", "nfo_open")),
    )
    return base


def _check_dry_run_gates(agent, ctx: dict, now) -> "str | None":
    """Evaluate schedule/cooldown/fire_at_time/blackout gates in engine order.

    Returns the name of the first blocking gate, or None when all pass.
    Mirrors the gate ordering in agent_engine.run_cycle so dry-run results
    are consistent with production behaviour.
    """
    from backend.api.algo.agent_engine import _fire_at_window_active, _in_blackout_window
    if agent.schedule == "market_hours" and not ctx.get("any_market_open"):
        return "schedule"
    if agent.status == "cooldown":
        return "cooldown"
    if getattr(agent, "fire_at_time", None) and not _fire_at_window_active(agent.fire_at_time, now):
        return "fire_at_time"
    bw = getattr(agent, "blackout_windows", None) or []
    if bw and _in_blackout_window(now, bw):
        return "blackout"
    return None


def _check_debounce_gate(agent, blocked_by: "str | None", matches: list, now) -> "tuple[str | None, bool]":
    """Apply the debounce gate after condition evaluation.

    Returns (blocked_by, would_fire) — blocked_by is updated to 'debounce'
    when the latch hasn't been held long enough; would_fire tracks whether
    the agent would actually trigger right now.
    """
    would_fire = bool(matches) and blocked_by is None
    debounce_min = int(getattr(agent, "debounce_minutes", 0) or 0)
    if not (matches and blocked_by is None and debounce_min > 0):
        return blocked_by, would_fire
    first_true = getattr(agent, "condition_first_true_at", None)
    if first_true is None:
        return "debounce", False
    elapsed_min = (now - first_true).total_seconds() / 60.0
    if elapsed_min < debounce_min:
        return "debounce", False
    return blocked_by, would_fire


def _flatten_dry_run_matches(matches: list) -> list[dict]:
    """Convert match objects to JSON-safe dicts (capped at 20)."""
    return [
        {
            "metric":    getattr(m, "metric", None),
            "scope":     getattr(m, "scope", None),
            "op":        getattr(m, "op", None),
            "threshold": getattr(m, "threshold", None),
            "value":     getattr(m, "value", None),
            "account":   getattr(m, "account", None),
            "symbol":    getattr(m, "symbol", None),
        }
        for m in (matches or [])[:20]
    ]


def _dry_run_bound_label_values(agent, bindings: dict) -> dict:
    """Per-declared-label view of this agent's own bound-label values for
    THIS dry-run tick — `name -> resolved value`, or `name -> None` when
    that one binding's own evaluation failed or was skipped this tick
    (see `agent_engine._cycle_evaluate_given_bindings`'s fail-closed
    contract — it already logs the specific reason; this view only
    needs to show resolved-vs-not, so an operator can see what a label
    actually resolved to BEFORE saving a leaf that references it by
    name — the dry-run visibility addressed by this function).

    `agent.given` is `list[{"name": str, "expr"|"parts": ...}]` in
    declaration order (see `models.py:Agent.given`). Reports under the
    label's own ORIGINAL typed case (not lowercased) — matching how the
    operator actually wrote it — while looking the value up under
    `name.lower()`, the key every binding is actually stored under
    (same convention `resolve_given_ref_params` and `_given_resolve_parts`
    already use for every OTHER reference to a bound label)."""
    declared = getattr(agent, "given", None) or []
    out: dict = {}
    for b in declared:
        if not isinstance(b, dict):
            continue
        name = b.get("name")
        if not isinstance(name, str) or not name:
            continue
        out[name] = (bindings or {}).get(name.lower())
    return out


def _build_dry_run_response(agent, slug, ctx, now) -> dict:
    """Phase 22 — pure gate/eval/response builder. Module-level so the
    route handler can wrap it in a single try/except that logs the
    actual traceback rather than relying on Litestar's silent default."""
    from backend.api.algo.agent_evaluator import evaluate as v2_evaluate, Context
    from backend.api.algo.agent_engine import _cycle_evaluate_given_bindings

    blocked_by = _check_dry_run_gates(agent, ctx, now)

    v2_ctx = Context(
        sum_holdings=ctx.get("sum_holdings"),
        sum_positions=ctx.get("sum_positions"),
        df_margins=ctx.get("df_margins"),
        watchlist_rows=ctx.get("watchlist_rows") or [],
        # Expiry-agent inputs (Phase 25) — dry-run leaves them empty so
        # is_itm / is_ntm leaves skip silently rather than 500. Operator
        # validates expiry agents on real ticks once activated.
        position_rows=ctx.get("position_rows") or [],
        spot_prices=ctx.get("spot_prices") or {},
        alert_state={},   # empty — dry-run doesn't carry state
        now=now,
        segments=ctx.get("segments", []),
        # `ctx` IS `_dry_run_context`'s `base` dict (`_build_context(now)`
        # plus `.update(...)`), so it already carries the flat
        # nse_open/mcx_open/minutes_since_*/minutes_until_* keys
        # `_ae_segment_flags` emits — same dict `run_cycle` threads into
        # `context["segment_flags"]` on the live path (2026-10-22,
        # market-cycle event tokens).
        segment_flags=ctx,
        rate_window_min=10,
        agent=agent,
    )

    # A dry-run builds its own fresh `v2_ctx`/`ctx` per call — it never
    # goes through `agent_engine._cycle_evaluate_agent` (the real per-
    # tick entry point `run_cycle` uses) — so it must call the SAME
    # bindings step directly here, before the tree walk, or a WHEN leaf
    # referencing a bound label (`{"$given": "<name>"}`) would always
    # see an empty `v2_ctx.given_bindings` and fail closed regardless of
    # whether the binding genuinely resolves on a real tick. Never
    # raises (see that function's own docstring); a true no-op for any
    # agent with no bound labels at all.
    _cycle_evaluate_given_bindings(agent, v2_ctx, ctx)
    resolved_bindings = (ctx.get("given") or {}).get(agent.id) or {}
    v2_ctx.given_bindings = resolved_bindings
    bound_label_values = _dry_run_bound_label_values(agent, resolved_bindings)

    matches = []
    try:
        if agent.conditions:
            matches = v2_evaluate(agent.conditions, v2_ctx) or []
    except Exception as e:
        return {
            "agent_slug":  slug,
            "matches":     [],
            "match_count": 0,
            "would_fire":  False,
            "blocked_by":  "eval_error",
            "eval_error":  str(e),
            "bindings":    bound_label_values,
            "evaluated_at": now.isoformat(),
        }

    blocked_by, would_fire = _check_debounce_gate(agent, blocked_by, matches, now)

    return {
        "agent_slug":   slug,
        "matches":      _flatten_dry_run_matches(matches),
        "match_count":  len(matches),
        "would_fire":   would_fire,
        "blocked_by":   blocked_by,
        "bindings":     bound_label_values,
        "evaluated_at": now.isoformat(),
    }
