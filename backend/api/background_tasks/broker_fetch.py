"""broker_fetch: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import pandas as pd
from backend.api.background_tasks._common import logger


# ---------------------------------------------------------------------------
# Direct broker fetch helpers
# ---------------------------------------------------------------------------

def _fetch_margins_direct() -> pd.DataFrame:
    """
    Returns pandas DataFrame with REAL (unmasked) account codes — the agent
    engine's own condition evaluation needs the real codes to match against
    per-account thresholds. "Masking is unnecessary because it only reaches
    the owner" is NOT the policy and was wrong: account codes are masked at
    the render boundary regardless of audience (docs/reference/broker-conn.md "Account masking"
    / "mask_account(s)... Used in all alerts + summaries"). The actual
    masking point for this frame's data is downstream, in the summary-table
    builders (`alert_utils._build_funds_rows` et al.) that format this
    DataFrame for Telegram/email — those mask each account code before it
    reaches a notification. Public `/api/funds` re-applies masking on its
    own output for the marketing site, a separate consumer of the same raw
    data.
    """
    from backend.brokers import broker_apis
    df = pd.concat(broker_apis.fetch_margins(), ignore_index=True)
    total_row = df.select_dtypes(include='number').sum()
    total_row['account'] = 'TOTAL'
    return pd.concat([df, pd.DataFrame([total_row])], ignore_index=True)


def _bg_holdings_add_pct(frame: "pd.DataFrame") -> None:
    """Mutate *frame* in-place: add pnl_percentage and day_change_percentage columns.

    day_change_percentage denominator is the opening value (cur_val − day_change_val),
    i.e. yesterday's closing value.  This matches _compute_summary_df in holdings.py
    which uses ``prev = cur - dcv`` as the denominator for day_change_percentage.
    Using cur_val as denominator would understate the move for positive days.
    """
    if 'pnl' in frame.columns and 'inv_val' in frame.columns:
        from backend.api.algo.pnl_math import pnl_pct_series
        frame['pnl_percentage'] = pnl_pct_series(frame['pnl'], frame['inv_val'])
    if 'day_change_val' in frame.columns and 'cur_val' in frame.columns:
        open_val = frame['cur_val'] - frame['day_change_val']
        # Guard against zero denominator (all-zero or new position row).
        # #38: null (NaN) rather than 0 when there is no opening value.
        frame['day_change_percentage'] = frame['day_change_val'] / open_val.where(open_val != 0) * 100


def _fetch_holdings_direct() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Returns (row_df, summary_df) with real account codes (see _fetch_margins_direct)."""
    from backend.brokers import broker_apis
    raw = pd.concat(broker_apis.fetch_holdings(), ignore_index=True)

    if raw.empty or 'account' not in raw.columns:
        empty = pd.DataFrame(columns=['account', 'inv_val', 'cur_val', 'pnl', 'day_change_val',
                                      'pnl_percentage', 'day_change_percentage'])
        return raw, empty

    sum_cols = [c for c in ['inv_val', 'cur_val', 'pnl', 'day_change_val'] if c in raw.columns]
    grouped = raw.groupby('account')[sum_cols].sum().reset_index()
    _bg_holdings_add_pct(grouped)

    totals = grouped[sum_cols].sum().to_frame().T
    totals['account'] = 'TOTAL'
    _bg_holdings_add_pct(totals)

    summary = pd.concat([grouped, totals], ignore_index=True).fillna(0)
    return raw, summary


def _rebuild_holdings_summary(raw: "pd.DataFrame") -> "pd.DataFrame":
    """Recompute the per-account + TOTAL summary from a (possibly mutated)
    holdings row DataFrame.  Used by _perf_fetch_all_broker_data after the
    async stale-close override patches close_price and day_change_val in-place."""
    if raw.empty or 'account' not in raw.columns:
        return pd.DataFrame(columns=['account', 'inv_val', 'cur_val', 'pnl', 'day_change_val',
                                     'pnl_percentage', 'day_change_percentage'])
    sum_cols = [c for c in ['inv_val', 'cur_val', 'pnl', 'day_change_val'] if c in raw.columns]
    grouped = raw.groupby('account')[sum_cols].sum().reset_index()
    _bg_holdings_add_pct(grouped)
    totals = grouped[sum_cols].sum().to_frame().T
    totals['account'] = 'TOTAL'
    _bg_holdings_add_pct(totals)
    return pd.concat([grouped, totals], ignore_index=True).fillna(0)


def _rebuild_positions_summary(raw: "pd.DataFrame") -> "pd.DataFrame":
    """Recompute the per-account + TOTAL summary from a (possibly mutated)
    positions row DataFrame.  Used by _perf_fetch_all_broker_data after the
    async stale-close override patches close_price and day_change_val in-place.

    Day P&L SSOT: when `realised`/`unrealised` (broker-sourced) and
    `prev_settlement_pnl` (backfilled by `_override_stale_close_from_snapshot`,
    which always runs immediately before this function) are present, the
    `day_change_val` column used for the per-account sum is overridden with
    the baseline-diff formula so this SSE/polling rollup agrees with
    `_build_polars_summary` in positions.py. Uses the pnl-fallback-aware
    variant (`pnl_math.baseline_diff_day_pnl_series_with_fallback`) when a
    `pnl` column is present — SAME trigger positions.py's
    `_with_baseline_diff_day_change` uses, so a row where `realised` AND
    `unrealised` are both exactly 0 but `pnl` is nonzero (e.g. Groww rows
    missing native realised_pnl/unrealised_pnl) resolves identically on
    both paths instead of silently disagreeing (2026-09 Day P&L audit
    round 3, item #4). Falls back to the plain (no-pnl-fallback) series
    when `pnl` is absent, and to the legacy `day_change_val` column
    (apply_day_change_backstop-derived) when realised/unrealised are
    absent entirely — this keeps the sync `_fetch_positions_direct`
    worker (which runs before the baseline is available) unaffected;
    only this post-override rebuild is upgraded.
    """
    # Captured up front — `.attrs` is a plain dict on the DataFrame
    # instance and generally survives `.copy()`/in-place mutation, but
    # this function is the single choke point _perf_fetch_all_broker_data
    # relies on to rebuild `sum_positions` post-override, so the
    # propagation is made explicit here rather than assumed.
    _partial_outage = getattr(raw, 'attrs', {}).get('partial_outage')
    if raw.empty or 'account' not in raw.columns:
        empty = pd.DataFrame(columns=['account', 'pnl', 'day_change_val', 'day_change_percentage'])
        if _partial_outage:
            empty.attrs['partial_outage'] = _partial_outage
        return empty
    if {'realised', 'unrealised'}.issubset(raw.columns):
        from backend.api.algo.pnl_math import (
            baseline_diff_day_pnl_series, baseline_diff_day_pnl_series_with_fallback,
        )
        raw = raw.copy()
        _base = raw['prev_settlement_pnl'] if 'prev_settlement_pnl' in raw.columns else 0.0
        if 'pnl' in raw.columns:
            raw['day_change_val'] = baseline_diff_day_pnl_series_with_fallback(
                raw['realised'], raw['unrealised'], raw['pnl'], _base
            )
        else:
            raw['day_change_val'] = baseline_diff_day_pnl_series(
                raw['realised'], raw['unrealised'], _base
            )
        # baseline_stale (2026-11 Day P&L audit; corrected in the 6D
        # follow-up audit) — a daily_book snapshot-writer gap row must
        # contribute its own lifetime `pnl` here, NOT a hard 0.0, for
        # the SAME reason positions.py:_with_baseline_diff_day_change
        # does — this rollup feeds the performance-refresh
        # `sum_positions` summary, in turn read by NavStrip's P slot AND
        # the `day_val`/`day_pct` grammar metrics (`loss-positions-
        # total` and every other agent condition keyed on Positions
        # scope). A hard 0.0 here silently reads a position that is
        # genuinely losing real money today as flat in the one feed the
        # critical-tier loss guard reads — see
        # pnl_math.baseline_gap_day_pnl_substitute's own docstring.
        if 'baseline_stale' in raw.columns:
            from backend.api.algo.pnl_math import baseline_gap_day_pnl_substitute
            _gap_fallback = (
                pd.to_numeric(raw['pnl'], errors='coerce').apply(
                    baseline_gap_day_pnl_substitute
                ) if 'pnl' in raw.columns
                else pd.Series(0.0, index=raw.index)
            )
            raw['day_change_val'] = raw['day_change_val'].where(
                ~raw['baseline_stale'].fillna(False).astype(bool), _gap_fallback
            )
    sum_cols = [c for c in ('pnl', 'day_change_val') if c in raw.columns]
    grouped = raw.groupby('account')[sum_cols].sum().reset_index() if sum_cols \
        else pd.DataFrame(columns=['account'] + list(sum_cols))
    # Compute per-account denominator: Σ|prev_close × quantity|
    # Prefer prev_close (post-override canonical column); fall back to close_price
    # (raw broker column) so test fixtures that supply close_price still work.
    _close_col = 'prev_close' if 'prev_close' in raw.columns else (
        'close_price' if 'close_price' in raw.columns else None
    )
    if _close_col and 'quantity' in raw.columns:
        _prev_val_series = (
            pd.to_numeric(raw[_close_col], errors='coerce').fillna(0)
            * pd.to_numeric(raw['quantity'], errors='coerce').fillna(0)
        ).abs()
        _raw_w = raw.copy()
        _raw_w['_prev_val'] = _prev_val_series
        denom = _raw_w.groupby('account')['_prev_val'].sum().reset_index()
        grouped = grouped.merge(denom, on='account', how='left').fillna({'_prev_val': 0.0})
    else:
        grouped['_prev_val'] = 0.0
    total_row: dict = {'account': 'TOTAL'}
    for _c in sum_cols:
        total_row[_c] = float(grouped[_c].sum()) if _c in grouped.columns else 0.0
    total_row['_prev_val'] = float(grouped['_prev_val'].sum())
    summary = pd.concat([grouped, pd.DataFrame([total_row])], ignore_index=True)
    open_val = summary['_prev_val']
    if 'day_change_val' in summary.columns:
        dcv = summary['day_change_val']
        summary['day_change_percentage'] = dcv.where(
            open_val == 0,
            dcv / open_val.where(open_val != 0, 1) * 100
        ).where(open_val != 0, 0)
    else:
        summary['day_change_percentage'] = 0.0
    result = summary.drop(columns=['_prev_val'])
    if _partial_outage:
        result.attrs['partial_outage'] = _partial_outage
    return result


def _account_margin_base(df_margins: "pd.DataFrame", account) -> float | None:
    """Total margin base for one account = used margin + available net
    margin ('util debits' + 'net'). Used as the day_pct/pnl_rate_pct
    denominator for POSITIONS (fix #10 — audit defect: notional was
    Σ|prev_close × quantity| over CURRENT rows, which drops closed
    (qty=0) legs from the denominator while their P&L stays in the
    numerator; worked example: -25k realised + one small open leg
    computed to -500% against notional).

    2026-10 audit fix (pnl_pct denominator): the actual formula now
    lives in `backend.api.algo.pnl_math.account_margin_base` so
    `grammar.py`'s `_metric_pnl_pct` resolver can share the SAME
    denominator without creating a circular import (background.py
    imports the agent engine → grammar.py; grammar.py must not import
    background.py back). This function is kept as a thin alias so
    every existing caller in this module (`_apply_positions_margin_pct`
    etc.) keeps working unchanged.
    """
    from backend.api.algo.pnl_math import account_margin_base
    return account_margin_base(df_margins, account)


def _apply_positions_margin_pct(
    summary: "pd.DataFrame", df_margins: "pd.DataFrame",
) -> "pd.DataFrame":
    """Add a `day_change_pct_margin` column to a positions summary frame
    (fix #10): day_change_val / account margin base × 100 — see
    `_account_margin_base` for the denominator rationale.

    MCX lots-vs-contracts — verified, not assumed, before wiring this
    in (per the audit's explicit ask): this denominator is entirely ₹
    sourced from the funds API, with no quantity/lot_size term at all,
    so the historical MCX lots-vs-contracts bug class (CLAUDE.md
    "Critical math guards") cannot reach this computation. The notional
    denominator it replaces was ALSO already lot-safe — `quantity` is
    normalised to contracts by `broker_apis._annotate_lot_size` before
    `_fetch_positions_direct` / `_rebuild_positions_summary` ever read
    it (confirmed by reading `_annotate_lot_size` + `_fetch_positions_local`,
    2026-09 alerts audit) — so no unit bug existed at this specific
    point either way.

    Writes a NEW column rather than overwriting `day_change_percentage`
    (notional-based) — that column has no other confirmed consumer today
    (send_summary's `_summary_positions_rows` only reads `pnl`), but
    leaving it untouched avoids ever having to prove a negative for a
    future caller. NaN where margin data is unavailable for an account;
    `grammar_tokens.metric_day_pct._metric_day_pct` and this module's `_update_pnl_history`
    both treat NaN as "skip" rather than falling back to notional.
    """
    if summary is None or summary.empty or 'account' not in summary.columns:
        return summary
    summary = summary.copy()
    if 'day_change_val' not in summary.columns:
        summary['day_change_pct_margin'] = float('nan')
        return summary
    # Vectorised (no iterrows — perf gate) — one margin-base lookup per
    # DISTINCT account (typically a handful), then a single vectorised
    # divide across the whole frame.
    base_map = {
        acct: _account_margin_base(df_margins, acct)
        for acct in summary['account'].unique()
    }
    bases = pd.to_numeric(summary['account'].map(base_map), errors='coerce')
    dcv = pd.to_numeric(summary['day_change_val'], errors='coerce')
    summary['day_change_pct_margin'] = (dcv / bases) * 100.0
    return summary


def _fetch_positions_direct() -> tuple[pd.DataFrame, pd.DataFrame]:
    from backend.brokers import broker_apis
    from backend.api.algo.pnl_math import apply_day_change_backstop
    from backend.api.routes.positions import (
        _override_stale_ltp_from_ticker, _is_positions_outage,
        _positions_partial_outage_accounts,
    )
    per_acct = broker_apis.fetch_positions()
    # Outage detection — reuses positions.py's `_is_positions_outage` (A2,
    # 2026-09) rather than a parallel implementation. Covers the same two
    # masked-failure shapes: (1) per_acct non-empty but every frame carries
    # attrs['fetch_failed']=True (all accounts have zero rows AND no LKG to
    # substitute — see `_stale_substitute_frame`'s docstring in
    # broker_apis.py, which only sets fetch_failed on the no-LKG branch), or
    # (2) per_acct == [] while accounts are configured. Pre-fix, shape (1)
    # concatenated to an empty-but-well-formed frame and fell straight
    # through the `raw.empty` guard below as a fake "no positions" result —
    # this worker feeds `_perf_fetch_all_broker_data` (background poller:
    # intraday-equity curve, open/close summaries, the loss-* agent engine's
    # sum_positions) AND `_compute_firm_nav` (auth.py — NavCard
    # `/api/auth/firm-nav`, `/api/auth/me/nav`, redundant direct-fetch
    # inside its own day/cum P&L fallback path) directly, so a masked
    # outage silently reported P&L=0 through every one of those surfaces
    # instead of erroring loudly.
    # Shape (2) previously raised an opaque `ValueError: No objects to
    # concatenate` from `pd.concat([])` — same end result (exception
    # propagates to the caller's broad except) but with a confusing message;
    # now raises the same clear outage message as shape (1).
    if _is_positions_outage(per_acct):
        raise RuntimeError(
            "Broker (Kite) returned no positions data — upstream Bad Gateway / "
            "outage (background._fetch_positions_direct)"
        )
    # PARTIAL outage (some, not all, accounts fetch_failed) — must be
    # detected BEFORE pd.concat (attrs are dropped after concat). Carried
    # forward as a `.attrs['partial_outage']` flag on both returned frames
    # (never as a tuple-shape change — other callers depend on the plain
    # (raw, summary) contract) so the agent engine's total-scope leaf
    # (grammar_tokens.scope_positions_total._scope_positions_total) and
    # _update_pnl_history's TOTAL
    # pnl_history sample can both skip/freeze this tick instead of
    # silently evaluating/recording a P&L total that's missing one
    # account's contribution.
    _partial_outage_accts = _positions_partial_outage_accounts(per_acct)
    raw = pd.concat(per_acct, ignore_index=True) if per_acct else pd.DataFrame()
    if raw.empty or 'account' not in raw.columns:
        empty = pd.DataFrame(columns=['account', 'pnl', 'day_change_val', 'day_change_percentage'])
        if _partial_outage_accts:
            raw.attrs['partial_outage'] = _partial_outage_accts
            empty.attrs['partial_outage'] = _partial_outage_accts
        return raw, empty
    # Mirror the ordering of _patch_raw_positions in positions.py:
    #   1. _override_stale_ltp_from_ticker — patch last_price + day_change_val
    #      from the live KiteTicker tick_map for rows where Kite's REST lags.
    #      (Sync function — safe to call from a ThreadPoolExecutor worker.)
    #   2. apply_day_change_backstop — rescue Case 1 + Case 3 where Kite
    #      omits day_change_val for new / fully-closed positions.
    # NOTE: _override_stale_close_from_snapshot is async; it is called by
    # _perf_fetch_all_broker_data after this sync worker returns.
    _override_stale_ltp_from_ticker(raw)
    # Apply the shared Case 1 + Case 3 Day P&L backstop so this task's
    # summary agrees with the /api/positions route (both go through
    # `apply_day_change_backstop`). Without this, the NavStrip P "today"
    # slot ships lifetime pnl for new / fully-closed positions when
    # Kite's REST endpoint ships last_price=0 and the polars enrichment
    # gate zeroes day_change_val.
    raw = apply_day_change_backstop(raw)
    # Include day_change_val in the per-account groupby so the
    # performance TOTAL row has the intraday delta that
    # `_perf_extract_total_pnl_fields` feeds into NavStrip P slot 1.
    sum_cols = [c for c in ('pnl', 'day_change_val') if c in raw.columns]
    if sum_cols:
        grouped = raw.groupby('account')[sum_cols].sum().reset_index()
    else:
        grouped = pd.DataFrame(columns=['account'] + sum_cols)
    # Compute per-account denominator: Σ|prev_close × quantity|
    # Prefer prev_close (post-override canonical column); fall back to close_price
    # (raw broker column) so test fixtures that supply close_price still work.
    _close_col = 'prev_close' if 'prev_close' in raw.columns else (
        'close_price' if 'close_price' in raw.columns else None
    )
    if _close_col and 'quantity' in raw.columns:
        _prev_val_series = (
            pd.to_numeric(raw[_close_col], errors='coerce').fillna(0)
            * pd.to_numeric(raw['quantity'], errors='coerce').fillna(0)
        ).abs()
        _raw_copy = raw.copy()
        _raw_copy['_prev_val'] = _prev_val_series
        denom = _raw_copy.groupby('account')['_prev_val'].sum().reset_index()
        grouped = grouped.merge(denom, on='account', how='left').fillna({'_prev_val': 0.0})
    else:
        grouped['_prev_val'] = 0.0
    total_row = {'account': 'TOTAL'}
    for _c in sum_cols:
        total_row[_c] = grouped[_c].sum() if _c in grouped.columns else 0.0
    total_row['_prev_val'] = float(grouped['_prev_val'].sum())
    total   = pd.DataFrame([total_row])
    summary = pd.concat([grouped, total], ignore_index=True)
    open_val = summary['_prev_val']
    if 'day_change_val' in summary.columns:
        dcv = summary['day_change_val']
        summary['day_change_percentage'] = dcv.where(
            open_val == 0,
            dcv / open_val.where(open_val != 0, 1) * 100
        ).where(open_val != 0, 0)
    else:
        summary['day_change_percentage'] = 0.0
    summary = summary.drop(columns=['_prev_val'])
    if _partial_outage_accts:
        raw.attrs['partial_outage'] = _partial_outage_accts
        summary.attrs['partial_outage'] = _partial_outage_accts
    return raw, summary


def _fetch_settlement_closes() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Raw close_price fetch for CloseReset — no enrichment, no backfill, no token needed."""
    from backend.brokers import broker_apis
    try:
        frames_h = broker_apis.fetch_holdings(raw_only=True)
        df_h = pd.concat(frames_h, ignore_index=True) if frames_h else pd.DataFrame()
    except Exception as exc:
        logger.warning("[PREV-CLOSE-FIX] raw holdings close fetch failed: %s", exc)
        df_h = pd.DataFrame()
    try:
        frames_p = broker_apis.fetch_positions(raw_only=True)
        df_p = pd.concat(frames_p, ignore_index=True) if frames_p else pd.DataFrame()
    except Exception as exc:
        logger.warning("[PREV-CLOSE-FIX] raw positions close fetch failed: %s", exc)
        df_p = pd.DataFrame()
    return df_h, df_p


def _bg_build_underlying_keys(
    df_positions: "pd.DataFrame",
) -> "dict[str, str]":
    """Return {underlying_name: kite_ltp_key} for every distinct F&O symbol
    in df_positions.  Pure computation; no IO."""
    from backend.api.algo.derivatives import parse_tradingsymbol, option_underlying_quote_key
    out: dict[str, str] = {}
    for sym in df_positions['tradingsymbol'].dropna().astype(str).unique():
        parsed = parse_tradingsymbol(sym)
        if not parsed:
            continue
        name = parsed.get('root')
        ltp_key = option_underlying_quote_key(sym)
        if name and ltp_key:
            out.setdefault(name, ltp_key)
    return out


def _bg_extract_ltp_from_resp(
    underlyings: "dict[str, str]",
    resp: dict,
) -> "dict[str, float]":
    """Map broker.ltp() response back to {underlying_name: float}."""
    out: dict[str, float] = {}
    for name, key in underlyings.items():
        quote = resp.get(key) or {}
        ltp = quote.get('last_price')
        if ltp is None:
            continue
        try:
            out[name] = float(ltp)
        except (TypeError, ValueError):
            continue
    return out


def _resolve_spot_prices(df_positions: pd.DataFrame) -> dict[str, float]:
    """Fetch underlying spot LTPs for every distinct option/future
    underlying in the open position book. One broker.ltp call covers
    every flavour (NSE index, stock options, MCX commodity futures).

    Returns {underlying_name: ltp}. Empty dict on broker failure or
    empty book. Consumed by ctx.spot_prices for the expiry-aware
    grammar resolvers (is_itm / is_ntm).
    """
    if df_positions is None or df_positions.empty or 'tradingsymbol' not in df_positions.columns:
        return {}
    underlyings = _bg_build_underlying_keys(df_positions)
    if not underlyings:
        # Observability (2026-12-01): was silent. Visible at INFO so a
        # NavStrip "Theoretical Day P&L" slot stuck on "—" despite real
        # F&O positions held is diagnosable from logs alone.
        logger.info(
            "[SPOT-PRICES] no F&O underlyings resolved from df_positions — "
            "theoretical loss features will show null this tick"
        )
        return {}
    try:
        from backend.brokers.registry import get_market_data_broker
        broker = get_market_data_broker()
        resp = broker.ltp(list(underlyings.values())) or {}
    except Exception as e:
        # Observability (2026-12-01): raised from DEBUG to INFO — a
        # grammar-resolver reprice failure downstream of this is otherwise
        # undiagnosable from prod logs (INFO floor), since DEBUG is never
        # written there.
        logger.info(f"[SPOT-PRICES] _resolve_spot_prices: broker.ltp failed: {e}")
        return {}
    return _bg_extract_ltp_from_resp(underlyings, resp)
