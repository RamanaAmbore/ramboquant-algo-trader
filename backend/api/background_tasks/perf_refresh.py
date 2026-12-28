"""perf_refresh: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
from collections import deque
from datetime import date
import pandas as pd
from backend.api.helpers.segment_cfg import currency_open
from backend.api.database import async_session
from backend.shared.helpers.date_time_utils import timestamp_indian, timestamp_display
from backend.shared.helpers.utils import config, get_nearest_time
import re as _re_module
from backend.api.background_tasks.broker_fetch import (
    _apply_positions_margin_pct,
    _fetch_holdings_direct,
    _fetch_margins_direct,
    _fetch_positions_direct,
    _rebuild_holdings_summary,
    _rebuild_positions_summary,
    _resolve_spot_prices,
)
from backend.api.background_tasks.market_status import (
    _default_seg_state,
    _get_segments,
    _yaml_segment_for_gate,
)
from backend.api.background_tasks._common import _run, logger
from backend.api.background_tasks.warm_tasks import _snapshot_book_symbols


# ---------------------------------------------------------------------------
# Intraday equity-curve buffer
# ---------------------------------------------------------------------------
# (ist_timestamp_iso, day_pnl_inr, cum_pnl_inr) — one point per performance
# tick (~5 min during market hours). maxlen=200 covers a full 6.5-hour
# Indian trading day at 5-min cadence (~78 points) plus generous headroom.
# Wiped on IST date rollover so the buffer always reflects the current day.
# Each point is (ts, day_pnl, cum_pnl, h_pnl, h_day, p_pnl, p_day) where
# the trailing 4 numbers break down the aggregates the chart used to show:
#   H  = holdings lifetime P&L          (h_pnl)
#   ΔH = holdings today's change        (h_day)
#   P  = positions lifetime P&L         (p_pnl)
#   ΔP = positions today's change       (p_day)  — derived from positions'
#                                                  day_change_val; equals P for
#                                                  pure-intraday (MIS) books,
#                                                  differs for NRML carry-forward
_intraday_equity: deque[tuple[str, float, float, float, float, float, float]] = deque(maxlen=200)


_intraday_equity_date: date | None = None


_PERF_KICK_EVENT: asyncio.Event | None = None


def kick_performance() -> bool:
    """Wake `_task_performance` immediately instead of waiting for its
    next 5-min cycle. Called by the sim driver when an iteration
    auto-stops so the live engine resumes within one broker round-trip
    instead of leaving a 5-min agent gap. No-op if the event hasn't
    been initialized (pre-startup, or _task_performance not running)."""
    if _PERF_KICK_EVENT is None:
        return False
    _PERF_KICK_EVENT.set()
    return True


async def _perf_probe_open_segments(
    segments: list[dict],
    holiday_cache: dict,
    now,
) -> list[dict]:
    """Fan out open-segment probes for every segment in parallel.
    Returns the subset whose exchange is currently open (calendar +
    live-quote probe). Each probe runs in `asyncio.to_thread` so the
    blocking Kite check doesn't stall the event loop.

    2026-10-20 fix (Defect 2 unification) — the legacy direct
    `is_market_open()` call here never passed `evening_open_on_holidays=`
    (sourced from the real YAML block via `_yaml_segment_for_gate()`), so
    an MCX evening session on an equity holiday always read closed.
    Deliberately does NOT pass the sessions kwarg — unlike the YAML-config-shaped
    call sites (market.py/quote.py/watchlist.py), `seg` here is a
    *gate*-shaped dict from `_get_segments()` (`seg['hours_start']` /
    `seg['hours_end']`), which already carries the gate's own, per-date
    `exchange_schedule`-sourced window (today just the recurring
    08:00-23:30 default, but a future DST-adjusted or Muhurat override
    row is read from the SAME source) — overriding with the YAML's
    static `sessions` list would silently discard that per-date accuracy.
    """
    from backend.shared.helpers.date_time_utils import is_market_open
    from backend.api.helpers.market_status_resolver import connectivity_verdict
    def _probe_open(seg):
        exch = seg['holiday_exchange']
        if (hit := connectivity_verdict(seg.get('exchanges') or [exch], now,
                                        (seg['hours_start'], seg['hours_end']))) is not None:  # #142
            return hit
        try:
            from backend.brokers.broker_apis import fetch_special_sessions
            special = fetch_special_sessions(exch)
        except Exception:
            special = []
        return is_market_open(
            now, holiday_cache.get(exch, set()),
            seg['hours_start'], seg['hours_end'],
            exchange=exch,
            evening_open_on_holidays=bool(
                _yaml_segment_for_gate(exch).get("evening_open_on_holidays", False)
            ),
            special_sessions=special,
        )
    open_results = await asyncio.gather(*(
        asyncio.to_thread(_probe_open, seg) for seg in segments
    ))
    return [seg for seg, ok in zip(segments, open_results) if ok]


async def _perf_fetch_all_broker_data() -> tuple:
    """Serial broker fetches: (df_holdings, sum_holdings, df_positions,
    sum_positions, df_margins). Serial by design — parallel calls raced
    the daily Kite token-refresh (each call kicks its own login + 2FA
    at 23h). Each op capped at 45s so a wedged cycle doesn't wedge the
    poller forever."""
    try:
        (df_holdings, sum_holdings) = await asyncio.wait_for(
            _run(_fetch_holdings_direct), timeout=45
        )
        try:
            from backend.api.routes.holdings import (
                _override_stale_close_for_holdings, _pin_pending_open_holdings,
            )
            from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
            await _override_stale_close_for_holdings(df_holdings)
            # Item 1 (2026-10-22) — this path feeds sum_holdings into the
            # loss-* agent engine AND the NavStrip P badge via
            # `_perf_run_agent_engine`/intraday-equity below; it must get
            # the same pending-open pin the live `/api/holdings` route
            # gets, or the live incident's phantom Day P&L move survives
            # here even after the route itself is fixed.
            if not df_holdings.empty and 'exchange' in df_holdings.columns:
                await prewarm_pending_open_segments(
                    {str(e).upper() for e in df_holdings['exchange'].dropna().unique()}
                )
                _pin_pending_open_holdings(df_holdings)
            sum_holdings = _rebuild_holdings_summary(df_holdings)
        except Exception as _oe:
            logger.warning(f"[PERF] holdings close-override failed (summary unchanged): {_oe}")
    except asyncio.TimeoutError:
        logger.warning("[BROKER-TIMEOUT] account=all op=holdings timeout=45s")
        df_holdings, sum_holdings = pd.DataFrame(), pd.DataFrame()

    try:
        (df_positions, sum_positions) = await asyncio.wait_for(
            _run(_fetch_positions_direct), timeout=45
        )
        try:
            from backend.api.routes.positions import (
                _override_stale_close_from_snapshot, _resolve_pending_open_exchanges,
                _pin_pending_open_rows,
            )
            from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
            await _override_stale_close_from_snapshot(df_positions)
            # Item 1 (2026-10-22) — same rationale as the holdings branch
            # above. `_fetch_positions_direct` already ran
            # `apply_day_change_backstop` INSIDE itself (before this
            # function's own override call), so there is no later
            # backstop call here to re-derive day_change_val from this
            # pin's (now-zeroed) value — safe to pin immediately before
            # rebuilding the summary.
            if not df_positions.empty and 'exchange' in df_positions.columns:
                await prewarm_pending_open_segments(
                    {str(e).upper() for e in df_positions['exchange'].dropna().unique()}
                )
                _pending_exch = _resolve_pending_open_exchanges(df_positions)
                _pin_pending_open_rows(df_positions, _pending_exch)
            sum_positions = _rebuild_positions_summary(df_positions)
        except Exception as _oe:
            logger.warning(f"[PERF] positions close-override failed (summary unchanged): {_oe}")
    except asyncio.TimeoutError:
        logger.warning("[BROKER-TIMEOUT] account=all op=positions timeout=45s")
        df_positions, sum_positions = pd.DataFrame(), pd.DataFrame()

    try:
        df_margins = await asyncio.wait_for(
            _run(_fetch_margins_direct), timeout=45
        )
    except asyncio.TimeoutError:
        logger.warning("[BROKER-TIMEOUT] account=all op=margins timeout=45s")
        df_margins = pd.DataFrame()

    # Fix #10 — margin (not notional) denominator for positions day_pct /
    # pnl_rate_pct. Must run here (margins fetched serially AFTER
    # positions, by design — see this function's docstring) rather than
    # inside `_fetch_positions_direct`/`_rebuild_positions_summary`
    # themselves, which run before df_margins exists.
    try:
        sum_positions = _apply_positions_margin_pct(sum_positions, df_margins)
    except Exception as _mpe:
        logger.warning(f"[PERF] positions margin-pct denominator failed: {_mpe}")

    return df_holdings, sum_holdings, df_positions, sum_positions, df_margins


def _bg_total_field(frame: "pd.DataFrame", col: str, default: float = 0.0) -> float:
    """Safe float accessor for a named column in a TOTAL-row frame."""
    if frame.empty or col not in frame.columns:
        return default
    val = frame[col].iloc[0]
    return float(val) if pd.notna(val) else default


def _perf_extract_total_pnl_fields(
    all_sum_h: pd.DataFrame,
    all_sum_p: pd.DataFrame,
) -> tuple[float, float, float, float]:
    """Pull (h_day, h_pnl, p_pnl, p_day) from the TOTAL row of the
    per-account summary frames. p_day falls back to p_pnl for pure-MIS
    books where the lifetime and today's deltas are the same number."""
    h_total = all_sum_h.loc[all_sum_h['account'] == 'TOTAL']
    p_total = all_sum_p.loc[all_sum_p['account'] == 'TOTAL']

    h_day = _bg_total_field(h_total, 'day_change_val')
    h_pnl = _bg_total_field(h_total, 'pnl')
    p_pnl = _bg_total_field(p_total, 'pnl')
    # p_day falls back to p_pnl for pure-MIS books
    p_day = _bg_total_field(p_total, 'day_change_val', default=p_pnl)
    return h_day, h_pnl, p_pnl, p_day


def _perf_append_intraday_equity(
    all_sum_h: pd.DataFrame,
    all_sum_p: pd.DataFrame,
    now,
    today,
) -> None:
    """Append one point to the intraday equity-curve buffer. Wipes on IST
    date rollover so the chart always reflects the current day only.
    Mutates the module-level `_intraday_equity` deque and
    `_intraday_equity_date` marker.

    Skips the append entirely (freezes at the last good point) when
    `all_sum_p` carries a `.attrs['partial_outage']` flag (2026-09
    partial-outage guard) — this deque feeds `auth._compute_firm_nav`'s
    `firm_day_pnl`/`firm_cum_pnl` preference path, so recording an
    understated TOTAL here would show a wrong Day P&L on NavCard via
    that indirect route, same class of bug the grammar/pnl_history
    guards close for the agent-engine side."""
    global _intraday_equity, _intraday_equity_date
    try:
        if _intraday_equity_date != today:
            _intraday_equity.clear()
            _intraday_equity_date = today

        if (getattr(all_sum_p, 'attrs', {}) or {}).get('partial_outage'):
            logger.warning(
                "[PARTIAL-OUTAGE] intraday-equity append skipped this tick — "
                f"accounts={all_sum_p.attrs.get('partial_outage')}"
            )
            return

        h_day, h_pnl, p_pnl, p_day = _perf_extract_total_pnl_fields(
            all_sum_h, all_sum_p,
        )
        day_pnl = h_day + p_day
        cum_pnl = h_pnl + p_pnl
        _intraday_equity.append((
            now.isoformat(), day_pnl, cum_pnl,
            h_pnl, h_day, p_pnl, p_day,
        ))
        logger.info(
            f"Equity-curve point: day=₹{day_pnl:.0f} "
            f"cum=₹{cum_pnl:.0f} (H=₹{h_pnl:.0f} ΔH=₹{h_day:.0f} "
            f"P=₹{p_pnl:.0f} ΔP=₹{p_day:.0f}, n={len(_intraday_equity)})"
        )
    except Exception as _eq_err:
        logger.warning(f"Background: equity-curve append skipped: {_eq_err}")


async def _perf_send_open_summaries(
    open_segments: list[dict],
    seg_state: dict,
    now,
    today,
    open_offset: int,
    all_sum_h: pd.DataFrame,
    all_sum_p: pd.DataFrame,
    ist_display: str,
    df_margins: pd.DataFrame,
    df_positions: pd.DataFrame,
) -> None:
    """Permanently disabled (2026-10-28 operator instruction: "market open
    summary is not required as alert. market close is enough").

    Deliberately neutered at the top, unconditionally, rather than only
    removed from its call site in `_task_performance` — this way the open
    summary can never fire again even if a future caller is added, without
    anyone having to remember this decision. The full signature + the
    `_task_performance` call site are both left in place on purpose (zero
    behaviour-adjacent diff elsewhere in that loop); every parameter below
    is now unused. Do NOT remove this early return to "re-enable" the open
    summary without an explicit new operator instruction — the close
    summary (`_run_close_once`) is the one daily report that stays.
    """
    return


# ─────────────────────────────────────────────────────────────────────────
# Sprint 21 — orders.* scope family + pre-tracked quote.* market-data scope.
#
# Both helpers are deliberately standalone (not inlined into
# `_perf_run_agent_engine`, which is already the one function `_task_
# performance` calls for agent-engine wiring) — keeps each easy to
# unit-test in isolation and keeps `_perf_run_agent_engine` itself from
# growing past the CC gate. Each swallows its own exceptions and returns
# `[]` on any failure so a DB hiccup or a broker outage degrades the new
# scopes to "no rows this tick" rather than taking down the whole
# performance-refresh cycle (same resilience contract `position_rows` /
# `spot_prices` already have above).
# ─────────────────────────────────────────────────────────────────────────

async def _perf_fetch_orders_rows() -> list[dict]:
    """Query currently OPEN/active `AlgoOrder` rows for the `orders.*`
    scope family (`agent_evaluator.Context.orders_rows`).

    "Open" = `mode == 'live'` (sim/paper/replay/shadow orders never reach
    a real broker and are not part of the operator's real order book —
    see CLAUDE.md "Template attach mode gate") AND `status` not in
    `ALGO_ORDER_TERMINAL_STATUSES` (FILLED/CANCELLED/REJECTED/UNFILLED/
    CANCEL_FAILED) — this also keeps the default `"OPEN"` status AND the
    legitimate non-terminal `"HELD"` status (order_hold.py) as "open".
    No `created_at` bound — a long-resting stuck order is a MORE urgent
    signal for an alert agent, not a less relevant one.

    A cheap, indexed, single-table query — same cost profile as the
    positions/holdings/funds fetch above, NOT a live broker call.
    """
    from backend.api.models import AlgoOrder, ALGO_ORDER_TERMINAL_STATUSES
    from sqlalchemy import select as _sa_select

    try:
        async with async_session() as session:
            stmt = _sa_select(AlgoOrder).where(
                AlgoOrder.mode == 'live',
                AlgoOrder.status.notin_(ALGO_ORDER_TERMINAL_STATUSES),
            )
            result = await session.execute(stmt)
            rows = result.scalars().all()
    except Exception as e:
        logger.warning(f"Background: orders_rows fetch failed: {e}")
        return []

    out: list[dict] = []
    for r in rows:
        try:
            _limit = float(r.current_limit) if r.current_limit is not None else None
            _init  = float(r.initial_price) if r.initial_price is not None else None
            price  = _limit if _limit is not None else _init
            out.append({
                "account":      r.account,
                "tradingsymbol": r.symbol,
                "exchange":     r.exchange,
                "side":         r.transaction_type,
                "quantity":     int(r.quantity or 0),
                "price":        price,
                "status":       r.status,
                "order_id":     r.broker_order_id,
            })
        except Exception as e:
            logger.debug(f"Background: skipped malformed orders_row id={getattr(r, 'id', '?')}: {e}")
    return out


def _collect_quote_symbols_from_conditions(conditions: list) -> "set[tuple[str, str | None]]":
    """Pure walk — given a list of agent `conditions` trees, return the
    set of `(symbol, exchange_or_None)` pairs referenced via a `quote.*`
    leaf's `scope_filter.symbol` (+ optional `scope_filter.exchange`)
    qualifier.

    Mirrors `agent_evaluator.validate()`'s generic `$ref`/`all`/`any`/
    `not` walk (same recursion shape, cycle-guarded) so a `quote.*` leaf
    nested inside a condition fragment is discovered too. No DB/agent-
    loading I/O here — callers resolve agents separately (see
    `_perf_build_quote_rows` below) — so this is directly unit-testable
    against a synthetic condition dict.
    """
    out: set[tuple[str, str | None]] = set()

    def walk(node, visited: frozenset = frozenset()) -> None:
        if not isinstance(node, dict):
            return
        if '$ref' in node:
            ref = node.get('$ref')
            if not isinstance(ref, str) or not ref or ref in visited:
                return
            try:
                from backend.api.algo.template_registry import REGISTRY as _FRAG
                body = _FRAG.get('condition', ref)
            except Exception:
                return
            if isinstance(body, dict):
                walk(body, visited | {ref})
            return
        if 'all' in node or 'any' in node:
            key = 'all' if 'all' in node else 'any'
            for child in (node.get(key) or []):
                walk(child, visited)
            return
        if 'not' in node:
            walk(node.get('not'), visited)
            return
        if 'log' in node:
            return
        scope_tok = node.get('scope')
        if isinstance(scope_tok, str) and scope_tok.startswith('quote.'):
            sf = node.get('scope_filter') or {}
            sym = sf.get('symbol') if isinstance(sf, dict) else None
            if sym and sym != '*':
                exch = sf.get('exchange')
                exch = str(exch).upper() if (exch and exch != '*') else None
                out.add((str(sym).upper(), exch))

    for cond in conditions or []:
        try:
            walk(cond)
        except Exception:
            continue
    return out


async def _perf_build_quote_rows() -> list[dict]:
    """Pre-track ad-hoc market data for every symbol referenced by at
    least one active agent's `quote.*` condition leaf
    (`agent_evaluator.Context.quote_rows`).

    Sprint 21 architecture decision (b) — pre-track into a dataframe the
    same way `watchlist.*` already works, rather than live-fetching per
    condition evaluation, so every scope's read cost stays uniform
    (cheap, in-memory) at the price of the same staleness profile every
    other scope already has. Reuses `routes/quote.py`'s existing
    `resolve_market_data_keys` (virtual MCX/CDS root resolution) +
    `_fetch_ltp` directly — no new quote-fetching code.

    Missing-vs-zero: `_fetch_ltp` returns `ltp=0.0` (not an exception) on
    a total broker failure — a row with `last_price=0.0` is dropped
    entirely rather than exposed as a confirmed zero price, so a
    `quote.tracked.ltp < X` leaf can never false-fire off a fetch outage.

    Exchange resolution (fix — every non-NSE `quote.tracked` symbol used
    to silently never fire, because this function blindly defaulted every
    symbol to NSE regardless of its real exchange): a leaf's own
    `scope_filter.exchange` (already extracted by
    `_collect_quote_symbols_from_conditions`) wins when present. Absent,
    `symbol_resolver.resolve_exchange_for_symbol` consults the live
    instruments cache instead of guessing NSE — see that function's
    docstring for the full resolution policy, including the deliberate
    "skip rather than guess wrong" outcome for a symbol genuinely
    cross-listed on 2+ non-NSE exchanges with no qualifier given.
    """
    from backend.api.algo.agent_engine import _cycle_load_agents
    from backend.api.algo.symbol_resolver import resolve_exchange_for_symbol, resolve_market_data_keys
    from backend.api.routes.quote import _fetch_ltp

    try:
        agents = await _cycle_load_agents(None)
    except Exception as e:
        logger.warning(f"Background: quote_rows — active agent load failed: {e}")
        return []

    symbols = _collect_quote_symbols_from_conditions(
        [a.conditions for a in agents if getattr(a, 'conditions', None)]
    )
    if not symbols:
        return []

    keys: list[str] = []
    key_to_pair: dict[str, tuple[str, str]] = {}
    for sym, exch in symbols:
        if exch:
            exch_u = exch.upper()
        else:
            try:
                exch_u = await resolve_exchange_for_symbol(sym)
            except Exception as e:
                logger.debug(f"Background: quote_rows exchange resolution failed for '{sym}': {e}")
                exch_u = None
            if not exch_u:
                logger.debug(
                    f"Background: quote_rows — skipping '{sym}' (no explicit exchange "
                    f"qualifier and symbol is ambiguous across non-NSE exchanges)"
                )
                continue
        k = f"{exch_u}:{sym}"
        if k in key_to_pair:
            # Dedupe — two different leaves referencing the SAME symbol
            # (one with an explicit exchange qualifier, one without, both
            # resolving to the same broker key) must not double-fetch or
            # produce two identical quote rows.
            continue
        keys.append(k)
        key_to_pair[k] = (sym, exch_u)

    try:
        key_map = await resolve_market_data_keys(keys)
    except Exception as e:
        logger.warning(f"Background: quote_rows symbol resolution failed: {e}")
        return []

    rows: list[dict] = []
    for k in keys:
        sym, exch = key_to_pair[k]
        broker_key = key_map.input_to_broker.get(k, k)
        b_exch, b_sym = broker_key.split(":", 1) if ":" in broker_key else (exch, sym)
        try:
            q = await _run(_fetch_ltp, b_exch, b_sym, exch, sym)
        except Exception as e:
            logger.debug(f"Background: quote_rows fetch failed for {k}: {e}")
            continue
        if not q.ltp or q.ltp <= 0:
            # Missing-vs-zero — a failed/empty fetch never masquerades as
            # a confirmed LTP of 0 (see docstring above).
            continue
        rows.append({
            "tradingsymbol": sym,
            "exchange":      exch,
            "last_price":    q.ltp,
            "bid":           q.bid,
            "ask":           q.ask,
            "volume":        q.volume,
        })
    return rows


def _conditions_reference_watchlist_scope(conditions: list) -> bool:
    """Pure walk — True when at least one leaf across `conditions` (one
    entry per active agent's `agent.conditions` tree) uses a
    `watchlist.*` scope token. Same recursion shape as
    `_collect_quote_symbols_from_conditions` (short-circuits on first
    hit) — a boolean gate rather than a symbol collector, since
    `watchlist.*` scopes carry no per-leaf qualifier to extract.
    """
    def walk(node, visited: frozenset = frozenset()) -> bool:
        if not isinstance(node, dict):
            return False
        if '$ref' in node:
            ref = node.get('$ref')
            if not isinstance(ref, str) or not ref or ref in visited:
                return False
            try:
                from backend.api.algo.template_registry import REGISTRY as _FRAG
                body = _FRAG.get('condition', ref)
            except Exception:
                return False
            return walk(body, visited | {ref}) if isinstance(body, dict) else False
        if 'all' in node or 'any' in node:
            key = 'all' if 'all' in node else 'any'
            return any(walk(child, visited) for child in (node.get(key) or []))
        if 'not' in node:
            return walk(node.get('not'), visited)
        if 'log' in node:
            return False
        scope_tok = node.get('scope')
        return isinstance(scope_tok, str) and scope_tok.startswith('watchlist.')

    for cond in conditions or []:
        try:
            if walk(cond):
                return True
        except Exception:
            continue
    return False


async def _fetch_watchlist_rows_raw() -> list[dict]:
    """Ungated raw fetch for the `watchlist.*` row shape — extracted from
    `_perf_fetch_watchlist_rows` (Sprint G) so a SECOND gate
    (`_perf_build_symbols_rows`'s `symbols.*` kinds — 'watchlist'/'pinned')
    can reuse the exact same fetch without also requiring a bare
    `watchlist.*` scope to be referenced somewhere. Carries no gate of its
    own — callers decide when it's worth paying for.

    User scope: `Agent` rows carry no owner/user_id column (this is a
    single-operator trading app, not multi-tenant per-user alerting —
    see `User.role`'s own comment: designated/admin/trader/risk/
    partner tiers), so this reuses every watchlist owned by a
    designated/admin-role user, UNIONED with the global (`is_global`)
    Pinned list — the same visibility rule `routes/watchlist.py`'s own
    list endpoint grants a designated/admin caller. Deduped on
    (list name, exchange, tradingsymbol) across owners in case more
    than one designated/admin user exists, so two operators owning a
    same-named 'Default' list can never double-fire an agent off the
    same symbol.

    Reuses `sim/driver.py`'s `_sd_build_watchlist_row` row-builder
    directly so `Context.watchlist_rows`' row SHAPE is byte-identical
    between the sim and live paths — any future `watchlist.*` scope/
    metric resolver change only has to special-case the row shape
    once.
    """
    from backend.api.algo.sim.driver import _sd_build_watchlist_row
    from backend.api.models import User, Watchlist, WatchlistItem
    from backend.api.routes.watchlist import _fetch_quotes
    from sqlalchemy import select as _sa_select, or_ as _sa_or

    try:
        async with async_session() as session:
            wl_result = await session.execute(
                _sa_select(Watchlist.id, Watchlist.name).where(
                    _sa_or(
                        Watchlist.is_global == True,  # noqa: E712
                        Watchlist.user_id.in_(
                            _sa_select(User.id).where(User.role.in_(("designated", "admin")))
                        ),
                    )
                )
            )
            wls = list(wl_result.all())
            if not wls:
                return []
            wl_map = {wid: wname for (wid, wname) in wls}
            items_result = await session.execute(
                _sa_select(WatchlistItem)
                .where(WatchlistItem.watchlist_id.in_(list(wl_map.keys())))
                .order_by(WatchlistItem.watchlist_id, WatchlistItem.sort_order)
            )
            items = list(items_result.scalars().all())
    except Exception as e:
        logger.warning(f"Background: watchlist_rows DB fetch failed: {e}")
        return []

    if not items:
        return []

    try:
        quotes = await _fetch_quotes(items)
    except Exception as e:
        logger.warning(f"Background: watchlist_rows quote fetch failed: {e}")
        return []

    qmap = {q.item_id: q for q in quotes}
    rows = [_sd_build_watchlist_row(it, qmap.get(it.id), wl_map) for it in items]

    # Missing-vs-zero (same contract as _perf_build_quote_rows): a row
    # whose quote fetch failed/was empty carries last_price=0.0 from
    # `_sd_build_watchlist_row`'s own `_sd_qf` default — drop it rather
    # than expose it as a confirmed zero LTP, so `watchlist.*.ltp < X`
    # can never false-fire off a fetch outage.
    seen: set[tuple] = set()
    out: list[dict] = []
    for r in rows:
        if not r.get("last_price") or r["last_price"] <= 0:
            continue
        dedupe_key = (r.get("account"), r.get("exchange"), r.get("tradingsymbol"))
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        out.append(r)
    return out


async def _perf_fetch_watchlist_rows() -> list[dict]:
    """Live-path population for the `watchlist.*` scope family
    (`agent_evaluator.Context.watchlist_rows`) — this is the live
    mirror of `SimDriver._watchlist_rows` (see
    `backend/api/algo/sim/driver.py:_fetch_user_watchlist_rows` /
    `_sd_build_watchlist_row`), which was the ONLY path populating this
    field before this fix; the live `_perf_run_agent_engine` path left
    it permanently empty, so `watchlist.*` agents never fired in
    production (see `Context.watchlist_rows`'s own field comment,
    predates this fix).

    Gated like `_perf_build_quote_rows` — only queries the DB + fetches
    quotes when at least one active agent's condition actually
    references a `watchlist.*` scope (`_conditions_reference_watchlist_
    scope`), so an install with no watchlist-scoped agents pays zero
    extra cost per cycle. The raw fetch itself now lives in
    `_fetch_watchlist_rows_raw` (Sprint G — shared with the `symbols.*`
    'watchlist'/'pinned' kinds, which need the SAME data under a
    DIFFERENT gate).
    """
    from backend.api.algo.agent_engine import _cycle_load_agents

    try:
        agents = await _cycle_load_agents(None)
    except Exception as e:
        logger.warning(f"Background: watchlist_rows — active agent load failed: {e}")
        return []

    if not _conditions_reference_watchlist_scope(
        [a.conditions for a in agents if getattr(a, 'conditions', None)]
    ):
        return []

    return await _fetch_watchlist_rows_raw()


# ═══════════════════════════════════════════════════════════════════════════
#  Symbols scope family (Sprint G) — watchlist/pinned/gainers/losers union
# ═══════════════════════════════════════════════════════════════════════════
#
# `agent_evaluator.Context.symbols_rows` — populated once per
# `_task_performance` cycle, gated like every other opt-in scope family
# above (quote.*/orders.*/watchlist.*): zero extra cost when no active
# agent's condition actually references `symbols.*`.
#
# The GLOBAL "Pinned" watchlist (`Watchlist.is_global == True`, always
# named "Pinned" — see `routes/watchlist.py:_sgp_find_or_create_global` /
# `DEMO_WATCHLIST_NAME`) is the real backing store for `kind='pinned'`;
# every OTHER watchlist `_fetch_watchlist_rows_raw` returns is `kind=
# 'watchlist'`. Both kinds reuse that one raw fetch — no second DB query.
#
# `kind='gainers'`/`'losers'` reuse `routes/watchlist._get_movers_rows`
# (the SAME computation `GET /watchlist/movers` serves — Sprint G
# extracted it to a plain function precisely so this background path
# could call it) — never a second winners/losers implementation. Split
# by the sign of `change_pct`, the identical classification
# `_combine_movers` already uses internally (positive -> winners/
# gainers, negative -> losers) — not reinvented here.

_SYMBOLS_PINNED_WATCHLIST_NAME = "Pinned"


def _collect_symbols_kinds_from_conditions(conditions: list) -> "set[str]":
    """Pure walk — given a list of agent `conditions` trees, return the
    set of `kind` qualifier values ('watchlist'/'pinned'/'gainers'/
    'losers') referenced by at least one `symbols.*` leaf's
    `scope_filter.kind`. Same recursion shape as
    `_collect_quote_symbols_from_conditions` (short-circuit-free, cycle-
    guarded via the `$ref` visited set) — no DB/agent-loading I/O here.
    """
    out: set[str] = set()

    def walk(node, visited: frozenset = frozenset()) -> None:
        if not isinstance(node, dict):
            return
        if '$ref' in node:
            ref = node.get('$ref')
            if not isinstance(ref, str) or not ref or ref in visited:
                return
            try:
                from backend.api.algo.template_registry import REGISTRY as _FRAG
                body = _FRAG.get('condition', ref)
            except Exception:
                return
            if isinstance(body, dict):
                walk(body, visited | {ref})
            return
        if 'all' in node or 'any' in node:
            key = 'all' if 'all' in node else 'any'
            for child in (node.get(key) or []):
                walk(child, visited)
            return
        if 'not' in node:
            walk(node.get('not'), visited)
            return
        if 'log' in node:
            return
        scope_tok = node.get('scope')
        if isinstance(scope_tok, str) and scope_tok.startswith('symbols.'):
            sf = node.get('scope_filter') or {}
            kind = sf.get('kind') if isinstance(sf, dict) else None
            if kind and kind != '*':
                out.add(str(kind).lower())

    for cond in conditions or []:
        try:
            walk(cond)
        except Exception:
            continue
    return out


def _symbols_rows_from_watchlist_raw(raw_rows: list[dict]) -> list[dict]:
    """Shape `_fetch_watchlist_rows_raw`'s rows into the `symbols_rows`
    convention: `tradingsymbol`/`exchange`/`last_price`/`day_change`/
    `day_change_percentage` (normalised to a true PERCENT, matching
    `routes/watchlist.py`'s movers `change_pct` — the raw watchlist row's
    own `day_change_percentage` is a FRACTION, see `grammar.py`'s
    `_WATCHLIST_COLUMNS` collision-guard note) plus `kind` — 'pinned' for
    the global Pinned list, 'watchlist' for every other list."""
    out: list[dict] = []
    for r in raw_rows:
        kind = 'pinned' if str(r.get('account', '')) == _SYMBOLS_PINNED_WATCHLIST_NAME else 'watchlist'
        frac = r.get('day_change_percentage')
        out.append({
            "tradingsymbol": r.get("tradingsymbol"),
            "exchange":      r.get("exchange"),
            "last_price":    r.get("last_price"),
            "day_change":    r.get("day_change"),
            "day_change_percentage": (frac * 100.0) if frac is not None else None,
            "kind":          kind,
        })
    return out


async def _symbols_rows_from_movers(kinds: "set[str]") -> list[dict]:
    """Fetch the real winners/losers computation
    (`routes/watchlist._get_movers_rows`) and split into 'gainers'/
    'losers' `symbols_rows`, returning only the kind(s) actually
    requested. `change_pct` from `MoverRow` is already a true percent —
    no normalisation needed (unlike the watchlist-sourced kinds above)."""
    from backend.api.routes.watchlist import _get_movers_rows

    try:
        resp = await _get_movers_rows(is_demo=False)
    except Exception as e:
        logger.warning(f"Background: symbols_rows movers fetch failed: {e}")
        return []

    out: list[dict] = []
    for m in resp.movers:
        kind = 'gainers' if m.change_pct > 0 else ('losers' if m.change_pct < 0 else None)
        if kind is None or kind not in kinds:
            continue
        out.append({
            "tradingsymbol": m.tradingsymbol,
            "exchange":      m.exchange,
            "last_price":    m.last_price,
            "day_change":    (m.last_price - m.previous_close) if m.previous_close else None,
            "day_change_percentage": m.change_pct,
            "kind":          kind,
        })
    return out


async def _perf_build_symbols_rows() -> list[dict]:
    """Live-path population for the unified `symbols.*` scope family
    (`agent_evaluator.Context.symbols_rows`). Gated on whether at least
    one active agent's condition references `symbols.*` at all
    (cheap pre-check); when it does, builds ONLY the kind(s) actually
    referenced (`_collect_symbols_kinds_from_conditions`) — an install
    with agents referencing only `kind:gainers` never pays for the
    watchlist DB fetch, and vice versa.
    """
    from backend.api.algo.agent_engine import _cycle_load_agents

    try:
        agents = await _cycle_load_agents(None)
    except Exception as e:
        logger.warning(f"Background: symbols_rows — active agent load failed: {e}")
        return []

    kinds = _collect_symbols_kinds_from_conditions(
        [a.conditions for a in agents if getattr(a, 'conditions', None)]
    )
    if not kinds:
        return []

    out: list[dict] = []
    if kinds & {'watchlist', 'pinned'}:
        try:
            raw = await _fetch_watchlist_rows_raw()
        except Exception as e:
            logger.warning(f"Background: symbols_rows watchlist fetch failed: {e}")
            raw = []
        out.extend(r for r in _symbols_rows_from_watchlist_raw(raw) if r['kind'] in kinds)
    if kinds & {'gainers', 'losers'}:
        out.extend(await _symbols_rows_from_movers(kinds))
    return out


def _broadcast_mcx_ce_pe_group_columns(position_rows: list) -> None:
    """DSL dataframe-access gaps, item 1 — group-derived columns.

    `is_unhedged`/`net_qty` are computed ONCE per MCX (root, expiry)
    CE/PE group — reusing `compute_mcx_ce_pe_net_groups` verbatim (the
    SAME helper `positions.expiring_today.mcx_unhedged`'s own scope
    resolver uses, lifted not duplicated — see that module's docstring
    for the parity guarantee this gives `positions.expiring_today
    (exchange == "MCX" & is_unhedged == 1)`) — and broadcast onto every
    row in the group, the same shape as pandas'
    `.groupby(key)[col].transform(...)`. Every row defaults to `None`
    (never a coerced 0/False) first; only rows that land in a real MCX
    CE/PE group get a real value. Computed over EVERY MCX row
    regardless of expiry — the group key already includes expiry, so
    this changes no group's membership or net_qty versus restricting
    to "expiring today" first, it just ALSO computes (harmless,
    informational) values for groups expiring on other days.

    Mutates `position_rows` in place. Never raises — a failure degrades
    every row to `is_unhedged=None`/`net_qty=None` (already the
    default), logged at debug, so a bug here can never abort the
    caller's own agent-engine cycle."""
    for _r in position_rows:
        _r["is_unhedged"] = None
        _r["net_qty"] = None
    try:
        mcx_rows = [
            _r for _r in position_rows
            if (_r.get("exchange") or "").upper() == "MCX"
        ]
        if not mcx_rows:
            return
        from backend.api.algo.grammar_tokens.scope_positions_expiring_today_mcx_unhedged import (
            compute_mcx_ce_pe_net_groups,
        )
        for g in compute_mcx_ce_pe_net_groups(mcx_rows).values():
            net = g["net_qty"]
            is_unhedged = None if net is None else (1.0 if net != 0 else 0.0)
            for gr in g["rows"]:
                gr["is_unhedged"] = is_unhedged
                gr["net_qty"] = net
    except Exception as ge:
        logger.debug(f"Background: position_rows is_unhedged/net_qty derivation failed: {ge}")


async def _perf_run_agent_engine(
    sim_active: bool,
    df_holdings: pd.DataFrame,
    df_positions: pd.DataFrame,
    df_margins: pd.DataFrame,
    sum_holdings: pd.DataFrame,
    sum_positions: pd.DataFrame,
    ist_display: str,
    now,
    seg_state: dict,
    alert_state: dict,
    segments: list[dict],
) -> None:
    """Run the v2 agent engine cycle with the just-refreshed portfolio
    context. Skipped while the simulator is active (sim owns run_cycle);
    also skipped on non-prod branches (main-only per CLAUDE.md). Alert
    state dict is threaded through so the grammar evaluator can read
    rate history and write suppression entries."""
    from backend.shared.helpers.utils import is_prod_branch
    if sim_active:
        logger.info("Background: simulator active — skipping real run_cycle (performance cache still fresh)")
        return
    if not is_prod_branch():
        # Mode 1 (dev) — the live agent engine only runs on main.
        # Dev's agent testing happens through the simulator, which
        # owns its own run_cycle invocation. Keeping the live
        # engine off dev avoids cross-process Kite contention with
        # prod AND makes "paper trade without fill simulation"
        # impossible by construction.
        return
    try:
        from backend.api.algo.agent_engine import run_cycle
        from backend.api.routes.algo import _broadcast_event
        # Phase 25 — expiry-aware agents need per-symbol position
        # rows + underlying spots. One broker.ltp covers every
        # distinct underlying; helpers fall back to {} on
        # broker failure so the expiry leaves skip silently
        # rather than 500. Both populate from the same
        # df_positions fetch above, so no extra Kite hit on
        # the position side.
        position_rows = (
            df_positions.to_dict("records")
            if (df_positions is not None and not df_positions.empty)
            else []
        )
        # Sprint G, Task 2 — real `underlying` field on every position row,
        # derived via the SAME symbol-decomposition logic the MCX collar
        # detector already uses (`grammar._parsed_or_none` ->
        # `parsed['root']`), generalized into `grammar.underlying_of_symbol`
        # so this is the one place that logic runs, not a second
        # implementation. None for cash-equity/unparseable symbols — wires
        # the new `underlying:` qualifier (grammar.py's `_POSITION_ROW_
        # COLUMNS`) onto every positions.* scope sharing this row shape.
        if position_rows:
            try:
                from backend.api.algo.grammar import underlying_of_symbol
                for _r in position_rows:
                    _r["underlying"] = underlying_of_symbol(_r.get("tradingsymbol"))
            except Exception as ue:
                logger.debug(f"Background: position_rows underlying derivation failed: {ue}")
            # DSL dataframe-access gaps, item 1 — group-derived columns.
            # Extracted to a module-level helper (not inlined here) to
            # keep this function under the radon complexity gate.
            _broadcast_mcx_ce_pe_group_columns(position_rows)
            # Sprint 3 (auto-close-short-option plan) — stamp price_source
            # onto position_rows BEFORE they reach run_cycle, closing the
            # gap where metric_gain_from_entry_pct / metric_short_option_
            # gain_from_entry_pct's own degraded-price_source guard could
            # never fire in production (ctx.position_rows previously had
            # no price_source column at all — see tag_position_rows_
            # price_source's own docstring for exact scope/limitations).
            try:
                from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
                from backend.api.routes.positions import (
                    _resolve_pending_open_exchanges, tag_position_rows_price_source,
                )
                if 'exchange' in df_positions.columns:
                    await prewarm_pending_open_segments(
                        {str(e).upper() for e in df_positions['exchange'].dropna().unique()}
                    )
                _pending_exch_tag = _resolve_pending_open_exchanges(df_positions)
                tag_position_rows_price_source(position_rows, df_positions, _pending_exch_tag)
            except Exception as pte:
                logger.debug(f"Background: position_rows price_source tagging failed: {pte}")
        spot_prices = await _run(_resolve_spot_prices, df_positions)
        if not spot_prices:
            logger.warning(
                "agent_engine: spot_prices empty — expiry ITM agents will be skipped this tick"
            )
        # Sprint 21 — orders.* scope family + pre-tracked quote.* market
        # data. Each helper already swallows its own exceptions and
        # returns [] on failure; the extra try/except HERE is defense in
        # depth so an unforeseen bug in either one degrades to "no rows
        # this tick" rather than ever preventing run_cycle (and every
        # OTHER agent's unrelated condition) from running below.
        try:
            orders_rows = await _perf_fetch_orders_rows()
        except Exception as oe:
            logger.warning(f"Background: orders_rows unavailable this tick: {oe}")
            orders_rows = []
        try:
            quote_rows = await _perf_build_quote_rows()
        except Exception as qe:
            logger.warning(f"Background: quote_rows unavailable this tick: {qe}")
            quote_rows = []
        try:
            watchlist_rows = await _perf_fetch_watchlist_rows()
        except Exception as we:
            logger.warning(f"Background: watchlist_rows unavailable this tick: {we}")
            watchlist_rows = []
        try:
            symbols_rows = await _perf_build_symbols_rows()
        except Exception as se:
            logger.warning(f"Background: symbols_rows unavailable this tick: {se}")
            symbols_rows = []
        agent_context = {
            "sum_holdings": sum_holdings,
            "sum_positions": sum_positions,
            "df_margins": df_margins,
            "df_holdings": df_holdings,
            "df_positions": df_positions,
            "position_rows": position_rows,
            "spot_prices":   spot_prices,
            "orders_rows":   orders_rows,
            "quote_rows":    quote_rows,
            "watchlist_rows": watchlist_rows,
            "symbols_rows":  symbols_rows,
            "ist_display": ist_display,
            "now": now,
            "seg_state": seg_state,
            # alert_state is the long-lived dict owned here (pnl_history,
            # session_start, last_alert buckets, funds_*). Passed so the
            # v2 grammar evaluator in run_cycle can read rate history
            # and write its own suppression entries without needing a
            # parallel state store.
            "alert_state": alert_state,
            "segments":    segments,
        }
        await run_cycle(agent_context, broadcast_fn=_broadcast_event)
    except Exception as ae:
        logger.error(f"Background: agent engine failed: {ae}")


def _perf_collect_book_pairs(
    df_holdings: pd.DataFrame,
    df_positions: pd.DataFrame,
) -> tuple[list[tuple[str, str]], set[tuple[str, str]]]:
    """Walk both holdings + positions DataFrames and return unique
    (tradingsymbol, exchange) pairs found on either book, plus the seen
    set. Used to seed the KiteTicker subscription universe."""
    book_pairs: list[tuple[str, str]] = []
    book_seen: set[tuple[str, str]] = set()
    for _df, _default_exch in (
        (df_holdings, "NSE"),
        (df_positions, "NFO"),
    ):
        if _df is not None and not _df.empty:
            for _row in _df.itertuples(index=False):
                _sym  = str(getattr(_row, "tradingsymbol", None) or "").strip().upper()
                _exch = str(getattr(_row, "exchange", None) or _default_exch).strip().upper()
                if _sym:
                    _k = (_sym, _exch)
                    if _k not in book_seen:
                        book_seen.add(_k)
                        book_pairs.append(_k)
    return book_pairs, book_seen


async def _bg_resolve_tokens_chunked(
    need_resolve: list[tuple[str, str]],
    rts_fn,
) -> list[tuple[int, str]]:
    """Resolve ticker tokens for *need_resolve* (sym, exch) pairs in chunks
    of 50, returning a flat list of (token, sym) ready for subscribe_with_sym."""
    CHUNK = 50
    all_batch: list[tuple[int, str]] = []
    for i in range(0, len(need_resolve), CHUNK):
        chunk = need_resolve[i: i + CHUNK]
        try:
            toks = await asyncio.gather(
                *(rts_fn(s, e) for s, e in chunk),
                return_exceptions=True,
            )
            all_batch.extend(
                (tok, sym)
                for (sym, _exch), tok in zip(chunk, toks)
                if tok is not None and not isinstance(tok, BaseException)
            )
        except Exception:
            pass
    return all_batch


def _subscribe_mcx_real_anchor_contracts(
    mcx_opt_syms: list,
    book_pairs: list,
    book_seen: set,
) -> None:
    """Per-option REAL settlement-anchor subscription (2026-12-01) —
    extracted from `_add_mcx_spot_anchors` to keep that function's
    cyclomatic complexity under the CC gate (D/E/F blocks `/dprod`).

    A held option's real underlying-spot pricing partner, resolved by
    `option_underlying_quote_key()` (the SAME function
    positions.py:_enrich_position_greeks uses to stamp
    `underlying_ltp`/`underlying_anchor_contract`), can differ from the
    plain front-month future `_add_mcx_spot_anchors`'s own Pass 1
    subscribes, for bimonthly-cycle roots (GOLD/GOLDM/SILVER/SILVERM) —
    a December option's real partner is the February future, not
    December. Added as a PLAIN subscription pair, never into the
    caller's `aliases` dict: the virtual-root display symbol (e.g.
    "GOLD") must keep resolving to exactly one deterministic
    front-month token regardless of which contract a specific option's
    own Greeks are priced against (see the "MCX virtual-root alias"
    invariant, CLAUDE.md). This is the durable fix — it re-runs every
    cycle with no page open, so it survives the nightly ticker restart
    and a conn_service restart; `positions.py`'s own request-path
    subscribe only closes the gap before this next runs.

    Mutates `book_pairs`/`book_seen` in place, matching the caller's
    own convention. A single symbol's resolve failure is skipped, never
    aborting the batch.
    """
    from backend.api.algo.derivatives import option_underlying_quote_key as _oukq
    for _opt_sym in mcx_opt_syms:
        try:
            _u_key = _oukq(_opt_sym)
        except Exception:
            continue
        if not _u_key or not _u_key.startswith('MCX:'):
            continue
        _anchor_sym = _u_key.split(':', 1)[1]
        _anchor_key = (_anchor_sym, 'MCX')
        if _anchor_key not in book_seen:
            book_seen.add(_anchor_key)
            book_pairs.append(_anchor_key)


async def _add_mcx_spot_anchors(
    book_pairs: list,
    book_seen: set,
) -> dict[str, str]:
    """Subscribe MCX spot anchors for MCX options AND futures.
    Returns {futures_sym.upper(): root} for virtual root alias registration."""
    aliases: dict[str, str] = {}
    try:
        from backend.api.algo.symbol_resolver import list_active_futures as _laf
        mcx_opt_syms = [
            sym for sym, exch in book_pairs
            if exch == 'MCX' and sym and _re_module.search(r'(CE|PE)$', sym)
        ]
        from backend.api.algo.derivatives_symbols import fut_root as _fut_root, symbol_root as _symbol_root
        mcx_roots = {r for r in (_symbol_root(sym) for sym in mcx_opt_syms) if r}
        for root in mcx_roots:
            futs = await _laf(root, 'MCX', limit=1)
            if futs:
                key = (futs[0], 'MCX')
                if key not in book_seen:
                    book_seen.add(key)
                    book_pairs.append(key)
                aliases[futs[0].upper()] = root  # "CRUDEOIL26OCTFUT" → "CRUDEOIL"
        # Per-option REAL settlement-anchor subscription (2026-12-01) —
        # extracted to `_subscribe_mcx_real_anchor_contracts()` (above,
        # 2026-12-02 CC-gate fix) to keep this function's own cyclomatic
        # complexity under the D/E/F threshold. See that function's
        # docstring for the full rationale.
        _subscribe_mcx_real_anchor_contracts(mcx_opt_syms, book_pairs, book_seen)
        # Pass 2: alias MCX futures roots not already covered by Pass 1
        # (pure-futures positions with no CE/PE, so they never appeared
        # in mcx_roots above).
        #
        # 2026-09-28 audit fix — this used to alias whatever
        # specific-expiry symbol was already held, not necessarily the
        # front-month contract. _virtual_root_aliases (kite_ticker.py)
        # is keyed by TOKEN, not root, so a calendar spread (both legs
        # of the SAME root held at once, e.g. CRUDEOIL26OCTFUT AND
        # CRUDEOIL26NOVFUT) registered TWO tokens under the one virtual
        # root symbol "CRUDEOIL" — whichever leg ticked most recently
        # silently won the shared slot any SSE/getSnapshot("CRUDEOIL")
        # consumer reads, flipping unpredictably between the two legs'
        # genuinely different prices. Fixed by resolving the SAME
        # canonical front-month contract Pass 1 uses
        # (list_active_futures(root, limit=1)) for these roots too,
        # instead of aliasing whichever expiry happens to be held —
        # exactly one token per root, deterministically, matching Pass
        # 1's semantics.
        _pass2_roots: set = set()
        for _sym, _exch in list(book_pairs):
            if _exch == 'MCX':
                _root = _fut_root(str(_sym))
                if _root:
                    if _root not in mcx_roots:
                        _pass2_roots.add(_root)
        for _root in _pass2_roots:
            _futs2 = await _laf(_root, 'MCX', limit=1)
            if _futs2:
                _key2 = (_futs2[0], 'MCX')
                if _key2 not in book_seen:
                    book_seen.add(_key2)
                    book_pairs.append(_key2)
                aliases[_futs2[0].upper()] = _root
    except Exception as _e:
        logger.debug(f"Background: MCX spot-anchor subscribe skipped: {_e}")
    return aliases


def _add_nfo_spot_anchors(book_pairs: list) -> dict[str, str]:
    """Subscribe NSE equity/index underlyings as spot anchors for NFO/BFO options.
    Returns {tradingsymbol.upper(): root} for pairs where tradingsymbol != root
    (e.g. {"NIFTY 50": "NIFTY"}) so the caller can register virtual root aliases."""
    from backend.api.algo.derivatives import underlying_ltp_key as _ult_key, fo_root as _fo_root
    aliases: dict[str, str] = {}
    try:
        already = {s.upper() for s, _ in book_pairs}
        nfo_roots = {
            r
            for sym, exch in book_pairs
            if exch in ('NFO', 'BFO') and sym and _re_module.search(r'(CE|PE)$', sym)
            for r in [_fo_root(sym)]
            if r
        }
        for root in nfo_roots:
            ltp_key = _ult_key(root)
            if ':' not in ltp_key:
                continue
            exch_part, sym_part = ltp_key.split(':', 1)
            if sym_part.upper() not in already:
                book_pairs.append((sym_part, exch_part))
            if sym_part.upper() != root.upper():
                aliases[sym_part.upper()] = root  # "NIFTY 50" → "NIFTY"
    except Exception as _e:
        logger.debug(f"Background: NFO/BFO spot-anchor subscribe skipped: {_e}")
    return aliases


async def _perf_subscribe_book_symbols(
    df_holdings: pd.DataFrame,
    df_positions: pd.DataFrame,
) -> None:
    """Phase 2 — union live positions + holdings + a daily_book DB
    snapshot backstop, resolve tokens for anything not yet subscribed,
    and hand the batch to the KiteTicker. Circuit-breaker-safe: the
    snapshot union keeps subscriptions warm for accounts whose broker
    is currently down."""
    try:
        from backend.brokers.kite_ticker import get_ticker as _get_ticker
        from backend.api.routes.quote import _resolve_token_for_sym as _rts
        _ticker = _get_ticker()
        _book_pairs, _book_seen = _perf_collect_book_pairs(df_holdings, df_positions)
        # Backstop: union daily_book snapshot for breaker-open accounts.
        try:
            _snap = await _snapshot_book_symbols(days=7)
            for _k in _snap:
                if _k not in _book_seen:
                    _book_seen.add(_k)
                    _book_pairs.append(_k)
        except Exception as _se:
            logger.debug(f"Background: snapshot book symbols skipped in perf: {_se}")
        # Subscribe underlying spot anchors (MCX futures + NFO/BFO equity/index)
        # so liveSpot in payoff runs from tick cadence, not the 30s batchQuote fallback.
        _mcx_aliases = await _add_mcx_spot_anchors(_book_pairs, _book_seen)
        _nfo_aliases = _add_nfo_spot_anchors(_book_pairs)
        # Resolve tokens for symbols not yet in the ticker.
        # O(1) check via has_sym() — avoids rebuilding the full set each cycle.
        _need_resolve = [
            (sym, exch) for sym, exch in _book_pairs
            if not _ticker.has_sym(sym)
        ]
        if _need_resolve:
            _all_batch = await _bg_resolve_tokens_chunked(_need_resolve, _rts)
            if _all_batch:
                await _ticker.subscribe_with_sym_async(_all_batch)
        # Register virtual root aliases so SSE emits root sym alongside futures/index sym.
        # This lets frontend surfaces read getSnapshot("CRUDEOIL") at tick cadence.
        _all_aliases = {**_mcx_aliases, **_nfo_aliases}
        for _sym_upper, _root in _all_aliases.items():
            _tok = _ticker.get_token_for_sym(_sym_upper)
            if _tok is not None:
                _ticker.set_virtual_root_alias(_tok, _root)
    except Exception as _tke:
        logger.debug(f"Background: ticker book-subscribe skipped: {_tke}")


async def _bg_warm_holiday_cache(
    holiday_cache: dict,
    segments: list[dict],
    fetch_holidays,
) -> None:
    """Refill *holiday_cache* each tick (#142): fetch_holidays keeps its own daily cache."""
    for seg in segments:
        exch = seg['holiday_exchange']
        try:
            holiday_cache[exch] = await _run(fetch_holidays, exch)
        except Exception as e:
            logger.debug(f"Background: holiday load skipped for {exch}: {e}")
            holiday_cache[exch] = set()


def _bg_is_sim_active() -> bool:
    """Return True when a SimDriver is currently active (non-raising)."""
    try:
        from backend.api.algo.sim.driver import get_driver
        return bool(get_driver().active)
    except Exception:
        return False


async def _compute_lkg_stale_pairs(rows: "list") -> set:
    """Return the set of unique `(symbol, exchange)` pairs, among *rows*'
    `kind == 'positions'` entries, whose contract has already passed its
    own expiry freeze window (`expiry_freeze.is_live_row_past_freeze_window`).

    Extracted out of `_preload_db_lkg_cache` (pure extract-function
    refactor, 2026-09-29) — identical runtime behaviour, split into its
    own function purely to distribute cyclomatic complexity below the
    project's D-grade CC gate (the combined function had grown to grade E,
    CC=31, after the 2026-09-29 GOLDM expiry-freeze hardening was added).

    Checks run once per UNIQUE `(symbol, exchange)` pair (not once per raw
    row) via `asyncio.gather`. Non-F&O symbols (holdings — never passed in
    here — and any row that doesn't parse as an F&O contract) return False
    immediately with zero DB calls via the predicate's own fast path.
    Fails OPEN on any lookup error (e.g. a holiday-calendar DB hiccup):
    returns an empty set rather than losing the entire LKG preload, since
    this is a defensive hardening layer, not the confirmed-firing bug path
    (`positions.py:_fetch()` / `_filter_expired_live_rows` is).
    """
    from backend.api.algo.expiry_freeze import is_live_row_past_freeze_window as _is_past_freeze

    _now_ist = timestamp_indian()
    _pos_pairs = list({
        (str(row.symbol or ""), str(row.exchange or ""))
        for row in rows if str(row.kind or "") == "positions"
    })
    _stale_pairs: set = set()
    if not _pos_pairs:
        return _stale_pairs
    try:
        _results = await asyncio.gather(*(
            _is_past_freeze(sym, exch, _now_ist) for sym, exch in _pos_pairs
        ))
        _stale_pairs = {pair for pair, stale in zip(_pos_pairs, _results) if stale}
    except Exception as exc:
        logger.warning(f"[DB-LKG] expiry-freeze check failed, skipping filter: {exc}")
        return set()
    if _stale_pairs:
        logger.info(
            f"[DB-LKG] preload: excluding {len(_stale_pairs)} expired-past-"
            f"freeze-window (symbol, exchange) pair(s): {sorted(_stale_pairs)}"
        )
    return _stale_pairs


def _lkg_group_row(row: "object", grouped: dict, stale_pairs: set) -> None:
    """Classify and append one `daily_book` row into `grouped` (mutated
    in place), keyed `(account, cache_kind)` — the per-row body of
    `_preload_db_lkg_cache`'s grouping loop, extracted (pure
    extract-function refactor, 2026-11-20 F4 fix) to keep that function's
    own cyclomatic complexity below the project's D-grade CC gate — same
    rationale as `_compute_lkg_stale_pairs`/`_funds_row_to_margins_dict`
    above.

    A 'positions' row already past its own expiry-freeze window (per
    `stale_pairs`, see `_compute_lkg_stale_pairs`) and a row with no
    account/kind are both skipped. A 'funds' row is shaped by
    `_funds_row_to_margins_dict` and stored under the "margins" cache
    key (see that helper's docstring for why). Every other kind
    ('holdings'/'positions') keeps the original tradingsymbol/exchange
    shape, stored under its own literal `kind` string.
    """
    account = str(row.account or "")
    kind = str(row.kind or "")
    if not account or not kind:
        return
    if kind == "positions" and (str(row.symbol or ""), str(row.exchange or "")) in stale_pairs:
        return
    if kind == "funds":
        grouped[(account, "margins")].append(_funds_row_to_margins_dict(row, account))
        return
    _avg = float(row.avg_cost or 0.0)
    _ltp = float(row.ltp or 0.0)
    _qty = int(row.qty or 0)
    grouped[(account, kind)].append({
        "account":          account,
        "tradingsymbol":    str(row.symbol or ""),
        "exchange":         str(row.exchange or ""),
        "quantity":         _qty,
        "opening_quantity": _qty,
        "average_price":    _avg,
        "last_price":       _ltp,
        "prev_close":       _ltp,
        "day_change_val":   float(row.day_pnl or 0.0),
        "pnl":              float(row.total_pnl or 0.0),
        # Pre-compute derived value columns so downstream consumers
        # (_enrich_holdings / backfill_market_data) never see NaN/zero
        # on the DB-LKG path when the live broker is unavailable.
        "inv_val":          _avg * _qty,
        "cur_val":          _ltp * _qty,
    })


def _funds_row_to_margins_dict(row: "object", account: str) -> dict:
    """Shape one `daily_book` `kind='funds'` row into the flattened
    Kite-margins()-response column names `_fetch_margins_local` builds
    (via `json_normalize` + `add_prefix("util "/"avail ")`) and
    `routes/funds.py`'s `_COL_MAP` reads — NOT the tradingsymbol/exchange
    shape `_preload_db_lkg_cache`'s holdings/positions branch builds.

    Column mapping, per `daily_snapshot.py:_funds_rows`:
        qty       -> util.debits             avg_cost -> avail.cash
        ltp       -> avail.opening_balance    day_pnl  -> util.realised_m2m
        total_pnl -> net

    Extracted out of `_preload_db_lkg_cache` (pure extract-function
    refactor, 2026-11-20 F4 fix) to keep that function's own cyclomatic
    complexity below the project's D-grade CC gate — same rationale as
    `_compute_lkg_stale_pairs` above (that one already brought the
    function down once, from E/31 to C/20; this branch alone pushed it
    back up to D/26).

    Missing-vs-zero convention preserved: a genuinely absent numeric
    field stays `None`, never coerced to `0.0`.
    """
    return {
        "account": account,
        "type": "C",
        "net": float(row.total_pnl) if row.total_pnl is not None else None,
        "util debits": float(row.qty) if row.qty is not None else None,
        "avail cash": float(row.avg_cost) if row.avg_cost is not None else None,
        "avail opening_balance": float(row.ltp) if row.ltp is not None else None,
        "util realised_m2m": float(row.day_pnl) if row.day_pnl is not None else None,
    }


async def _preload_db_lkg_cache() -> None:
    """Preload the DB-backed LKG cache from daily_book at startup.

    Queries the most-recent batch of holdings + positions + funds rows
    per account (same batch-anchor logic as `_HOLDINGS_SNAPSHOT_SQL` in
    holdings.py) and seeds `broker_apis.set_db_lkg_frame` for each
    account.

    This ensures that after a cold restart where Dhan/Groww login is
    temporarily failing, `_stale_substitute_frame` can serve the previous
    session's data immediately — without waiting for a successful broker
    fetch to populate the in-memory LKG.

    F4 (2026-11-20 incident) — `kind='funds'` was added to this query.
    Margins/funds previously had NO last-known-good that survived a
    restart: ZG0790 had a real `daily_book` funds row sitting unused
    while both conn_service restarts during the incident left margins
    cold with zero substitution. `daily_book`'s funds rows (written by
    `daily_snapshot.py:_funds_rows`) are segment-level cash figures, not
    instrument rows, so they're shaped into the Kite-margins()-flattened
    frame `broker_apis._fetch_margins_local`/`_stale_substitute_frame`
    actually expect, in the per-row loop below — see the comment there
    for why the DB-LKG cache KEY for these rows is "margins", not
    "funds" ("funds" is only the daily_book row's own `kind` column
    value; `_fetch_margins_local` reads the in-memory LKG back out under
    the key "margins", the same string `_fetch_margins_local`'s own
    `_stale_substitute_frame("margins", account)` calls already use).

    Called once at the start of `_task_performance` before the main loop
    (and, since the 2026-11-20 `1115a7b4` fix, also once at conn_service
    startup via `_preload_db_lkg_on_startup` in
    `backend/brokers/service/app.py` — both call this same function, so
    extending it here covers both call sites with no second edit).
    Errors are swallowed — this is a best-effort preload; the in-memory
    LKG remains authoritative once the first successful fetch lands.

    Funds rows are restricted to `exchange='EQUITY'` only (see the SQL's
    WHERE clause below) — `_snap_fetch_funds` (`daily_snapshot.py`) writes
    ONE row per account PER SEGMENT it holds (`equity` AND `commodity`
    when both exist), but `_fetch_margins_local` only ever calls
    `broker.margins(segment="equity")`, never `"commodity"` — its live
    shape is always exactly one row per account. Including the commodity
    row too would silently double a 2-row account into the "margins" LKG
    frame, corrupting any downstream per-account aggregation that assumes
    one row per account (e.g. `routes/funds.py`'s TOTAL-row sum).

    KNOWN LIMITATION, confirmed live on prod (2026-11-20): `daily_book`'s
    unique constraint is `(date, account, kind, symbol)`, and `_funds_rows`
    writes BOTH segments under the SAME sentinel `symbol='__seg__'` — so
    an account with both segments collapses to ONE row per day, and
    whichever segment `_snap_fetch_funds` iterates LAST in its
    `("equity", "commodity")` loop wins the upsert. Confirmed via direct
    query: EVERY `kind='funds'` row in prod is `exchange='COMMODITY'` —
    zero `EQUITY` rows exist at all, for any account, on any day
    checked — so this EQUITY-only filter currently returns NOTHING for
    ZG0790 (or any other account), making this fix a no-op until
    `daily_snapshot.py`'s writer is fixed to stop colliding the two
    segments under one symbol key. This filter is still the right choice
    once that writer fix lands: mapping commodity figures onto an
    equity-shaped margins frame would display WRONG numbers, which is
    worse than showing nothing. Do not loosen this filter to "any
    segment" as a workaround — fix the writer collision instead.

    Funds rows are also exempted from the `db.ltp IS NOT NULL` /
    stale-heuristic filter the holdings/positions branch uses below —
    that heuristic was designed for instrument rows (ltp == avg_cost
    suggesting a stale token); a funds row's `ltp` (opening_balance) can
    legitimately be 0 or null for a Dhan/Groww account with no segment
    balance, and dropping it there would silently re-create the exact gap
    this fix closes.
    """
    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text

    from backend.api.helpers.snapshot_sql import latest_batch_cte
    # funds rows may carry ltp 0/NULL -> no `ltp > 0` filter here (see above).
    _SQL = f"""
        WITH {latest_batch_cte(kind_sql="IN ('holdings', 'positions', 'funds')", group_by_kind=True, require_ltp=False)}
        SELECT db.account, db.kind, db.symbol, db.exchange,
               db.qty, db.avg_cost, db.ltp, db.day_pnl, db.total_pnl,
               db.captured_at
        FROM daily_book db
        JOIN latest_batch lb
          ON db.account = lb.account
         AND db.kind    = lb.kind
         AND db.captured_at = lb.max_at
        WHERE (
                db.kind != 'funds'
                AND db.ltp IS NOT NULL
                AND NOT (db.ltp = 0
                         AND (db.total_pnl = 0 OR db.total_pnl IS NULL)
                         AND db.avg_cost IS NOT NULL AND db.avg_cost > 0)
              )
           OR (db.kind = 'funds' AND db.exchange = 'EQUITY')
        ORDER BY db.account, db.kind, db.symbol
    """
    try:
        async with async_session() as session:
            result = await session.execute(_sql_text(_SQL))
            rows = result.all()
    except Exception as exc:
        logger.warning(f"[DB-LKG] preload query failed: {exc}")
        return

    if not rows:
        logger.debug("[DB-LKG] preload: no daily_book rows found")
        return

    # Defensive hardening (2026-09-29 GOLDM incident, expiry_freeze.py):
    # skip any 'positions' row whose contract has already passed its own
    # expiry freeze window so a future failed/skipped fetch interval can't
    # silently substitute an expired-past-freeze-window row into the LKG
    # fallback. No live evidence this path is currently firing the bug —
    # the confirmed defect was the live-fetch path (`positions.py:_fetch()`,
    # see `_filter_expired_live_rows`) — but this preload shares the
    # identical unfiltered-assumption gap, so it gets the same guard.
    # Non-F&O symbols (holdings rows, equity) return False immediately
    # with zero DB calls via `is_live_row_past_freeze_window`'s fast path.
    # Extracted into `_compute_lkg_stale_pairs` (pure extract-function
    # refactor, 2026-09-29) to keep this function's own cyclomatic
    # complexity below the project's D-grade CC gate — see that helper's
    # docstring for the full behavioural contract (unchanged).
    _stale_pairs = await _compute_lkg_stale_pairs(rows)

    # Group rows by (account, kind) and build DataFrames.
    from collections import defaultdict
    import pandas as pd
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in rows:
        _lkg_group_row(row, grouped, _stale_pairs)

    from backend.brokers.broker_apis import set_db_lkg_frame
    n_loaded = 0
    for (account, kind), acct_rows in grouped.items():
        df = pd.DataFrame(acct_rows)
        set_db_lkg_frame(kind, account, df)
        n_loaded += 1

    logger.info(
        f"[DB-LKG] preloaded {n_loaded} (account, kind) pairs "
        f"from daily_book ({len(rows)} rows total)"
    )


async def _task_performance(state: dict) -> None:
    """Refresh performance data every N minutes during market hours."""
    from backend.brokers.broker_apis import fetch_holidays
    from backend.api.cache import invalidate
    from backend.api.routes.ws import broadcast
    import json

    # These used to read only from YAML; now pull live from the DB
    # settings cache (which reloads on every PATCH via /admin/settings),
    # falling back to YAML, then to the in-code default. That lets the
    # operator retune the performance cadence at runtime without a
    # redeploy. `interval` is picked up here once per task start; the
    # re-read happens each iteration so a settings change lands on the
    # next tick instead of after a service restart.
    from backend.shared.helpers.settings import get_int
    def _interval():
        return get_int("performance.refresh_interval",
                       config.get("performance_refresh_interval", 5))
    def _open_offset():
        return get_int("performance.open_summary_offset_min",
                       config.get("open_summary_offset_minutes", 15))

    seg_state       = _default_seg_state()
    alert_state     = {}
    holiday_cache: dict = {}

    # Preload the DB-backed LKG cache from daily_book so Dhan/Groww accounts
    # can serve their last-session data immediately after a cold restart,
    # before the first successful broker fetch populates the in-memory LKG.
    try:
        await _preload_db_lkg_cache()
    except Exception as _pre_exc:
        logger.warning(f"[DB-LKG] preload failed (non-fatal): {_pre_exc}")

    global _PERF_KICK_EVENT
    _PERF_KICK_EVENT = asyncio.Event()

    while True:
        # Re-read each iteration so a /admin/settings tweak lands on the
        # next cycle instead of after a service restart.
        interval     = _interval()
        open_offset  = _open_offset()
        # asyncio.wait_for instead of plain sleep so the sim driver can
        # signal an immediate kick via kick_performance() when it
        # auto-stops. Without this, an auto-stopped sim left up to 5 min
        # where the live engine wasn't running (still waiting for the
        # next 5-min cycle) AND the sim engine was already inactive.
        try:
            await asyncio.wait_for(_PERF_KICK_EVENT.wait(), timeout=interval * 60)
        except asyncio.TimeoutError:
            pass
        _PERF_KICK_EVENT.clear()

        # Dev-idle gate — on non-main branches, when execution.dev_active
        # is False AND no sim/replay driver is running, skip the broker
        # fetch entirely. Picking PAPER/SIM/REPLAY from the navbar flips
        # dev_active=True; picking IDLE flips it back. Prod (main) always
        # passes this check. Stops dev from hammering broker APIs when no
        # operator is actively trading.
        from backend.shared.helpers.utils import is_engine_idle
        if is_engine_idle():
            continue

        now   = timestamp_indian()
        today = now.date()

        # Refresh holiday calendars at year boundary
        if not holiday_cache or state.get('_hol_year', None) != today.year:
            holiday_cache = {}
            state['_hol_year'] = today.year

        segments = _get_segments()
        await _bg_warm_holiday_cache(holiday_cache, segments, fetch_holidays)

        # Pass `exchange=` to is_market_open so the live-quote probe
        # can override the calendar verdict. Catches MCX evening
        # sessions on equity holidays (NSE's COM segment lists those
        # as closed but MCX is actually trading) and Muhurat days
        # the calendar doesn't list.
        #
        # Perf: offload to a thread because is_market_open → probe_market_active
        # → kite.quote() is a blocking HTTP call (requests/urllib3) inside the
        # asyncio main thread. py-spy caught a sample blocked in ssl.send.
        # Cache (60s TTL) usually short-circuits this, but on a cache miss the
        # loop stalls for ~100-200ms (longer on a Kite outage).
        open_segments = await _perf_probe_open_segments(segments, holiday_cache, now)

        # Market-closure report is owned entirely by `_run_close_once`
        # (polled every 30s from `_task_post_market_cron`, MCX-only — see
        # its docstring). No close-summary work happens on this task's own
        # (coarser, interval-gated) clock; when all segments are closed
        # there's nothing left for the performance-refresh cycle to do.
        if not open_segments:
            if not await asyncio.to_thread(currency_open, now): continue  # noqa: E701

        sim_active = _bg_is_sim_active()

        try:
            (df_holdings, sum_holdings, df_positions, sum_positions,
             df_margins) = await _perf_fetch_all_broker_data()

            ist_display = timestamp_display()
            perf_key    = get_nearest_time(interval=interval)

            # Full portfolio summaries — _fetch_holdings_direct /
            # _fetch_positions_direct already return (raw, summary) where
            # summary IS the per-account + TOTAL groupby aggregate with the
            # same columns that _summarise_holdings/positions would produce
            # from the unfiltered raw frame. Reuse them directly instead of
            # recomputing the same groupby.
            all_sum_h = sum_holdings
            all_sum_p = sum_positions

            # Intraday equity-curve — one point per tick during market hours.
            # Skipped while the simulator is active so fabricated P&L never
            # pollutes the real intraday history.
            if not sim_active:
                _perf_append_intraday_equity(all_sum_h, all_sum_p, now, today)

            await _perf_send_open_summaries(
                open_segments, seg_state, now, today, open_offset,
                all_sum_h, all_sum_p, ist_display, df_margins, df_positions,
            )

            # Loss alerts are now entirely owned by the v2 agent engine below
            # (loss-* BUILTIN_AGENTS). alert_utils.check_and_alert is retired.

            # Run agent engine with market data context — but skip entirely
            # while the simulator is active. The sim driver owns run_cycle
            # while it's running; mixing a live fire with a fabricated one
            # would corrupt rate history and spam the Telegram group.
            await _perf_run_agent_engine(
                sim_active, df_holdings, df_positions, df_margins,
                sum_holdings, sum_positions, ist_display, now, seg_state,
                alert_state, segments,
            )

            # Phase 2 — seed KiteTicker with any newly-discovered symbols
            # from the live positions + holdings book. The sparkline warm
            # task handles watchlist symbols; this covers the trading book
            # (F&O positions, held equities) which changes intraday.
            # subscribe() is idempotent — re-subscribing known tokens is a
            # no-op. We never unsubscribe stale symbols (Phase 2 simplicity).
            #
            # Backstop: when an account's circuit-breaker is open (e.g.
            # Dhan auth failure), its DataFrame is empty.  Union the live
            # pairs with the last-known symbols from daily_book so Kite
            # ticker subscriptions are maintained across breaker-open
            # periods.  _snapshot_book_symbols() is DB-backed and survives
            # conn_service restart + any unhealthy broker account.
            await _perf_subscribe_book_symbols(df_holdings, df_positions)

            # Invalidate only the caches this refresh actually renewed.
            # News / market / instruments have their own longer TTLs (days)
            # and don't change per tick — evicting them here used to force
            # a cold refetch on the next request for no benefit.
            for _k in ("holdings", "positions", "funds", "orders"):
                invalidate(_k)
            broadcast(json.dumps({
                "event":        "performance_updated",
                "refreshed_at": ist_display,
                "interval_key": perf_key,
            }))
            logger.info(f"Background: performance refreshed — {ist_display}")

        except Exception as e:
            logger.error(f"Background: performance refresh failed: {e}")
