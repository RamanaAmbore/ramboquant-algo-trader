"""Outage/stale-account signal, polars summary and closed-row hygiene helpers split out of positions.py (pure no-behaviour extraction; positions re-exports every name)."""

import pandas as pd
import polars as pl


def _extract_per_account_signal(per_acct: list) -> list[dict]:
    """Normalize `per_acct` into a list of {account, stale, fetch_failed,
    stale_since} dicts, regardless of whether `pd.concat` has already run
    on it.

    2026-09-27 audit fix: `per_acct` here is `broker_apis.fetch_positions()`'s
    return value, which runs `_apply_backfill_to_list` internally —
    whenever 2+ accounts are configured and at least one holds real
    positions, that helper concatenates every per-account frame into ONE
    combined frame BEFORE this module ever sees it. `pd.concat` clears
    `.attrs` on the result whenever the inputs' attrs differ (the normal
    case — only a stale/failed account's frame carries these keys), so
    every function below that reads `df.attrs` per-frame always saw {}
    the moment a second account was configured — confirmed by direct
    reproduction: a stale-substituted account, a zero-row fetch_failed
    account, and a healthy account together yielded `_accounts_flagged_
    stale() == set()`, `_build_stale_since_map() == {}`,
    `_positions_partial_outage_accounts() == []`, and
    `_is_positions_outage() == False` — a real per-account outage
    silently went undetected.

    Fix: `_apply_backfill_to_list` now captures each input frame's own
    attrs into a `_per_account_signal` list BEFORE concatenating, stashed
    on the combined frame's own attrs. This function reads that when
    present (the common case, `len(per_acct) == 1` with the attr set);
    otherwise falls back to reading each frame's own attrs directly,
    unchanged from before — covers `_apply_backfill_to_list`'s early-return
    paths (empty / all-empty input), where `per_acct` is still the raw,
    un-concatenated multi-frame list with intact per-frame attrs.
    """
    if len(per_acct) == 1:
        sig = getattr(per_acct[0], "attrs", {}).get("_per_account_signal")
        if sig is not None:
            return sig
    out: list[dict] = []
    for df in per_acct:
        attrs = getattr(df, "attrs", {}) or {}
        acct = attrs.get("account")
        if not acct and not df.empty and "account" in df.columns:
            acct = df["account"].iloc[0]
        out.append({
            "account": str(acct) if acct else None,
            "stale": bool(attrs.get("stale", False)),
            "fetch_failed": bool(attrs.get("fetch_failed", False)),
            "stale_since": attrs.get("stale_since"),
            "empty": bool(df.empty),
        })
    return out


def _is_positions_outage(per_acct: list) -> bool:
    """Return True when `per_acct` (the raw per-account DataFrame list from
    `broker_apis.fetch_positions()`) represents a masked broker outage
    rather than a genuine empty book.

    Two shapes count as an outage:
      1. `per_acct` is non-empty and EVERY frame carries
         `attrs['fetch_failed'] = True` (the pre-existing "all failed"
         check).
      2. `per_acct` is the empty list `[]` while accounts are actually
         configured (`backend.brokers.registry._loaded_accounts()` is
         non-empty). This is the shape `for_all_accounts` / the
         conn_service RPC boundary produce when nothing could be resolved
         for ANY configured account — it vacuously satisfies neither
         branch of the "all failed" check (`per_acct and ...` short-
         circuits False on `[]`), so pre-fix it fell through to a fake-
         live empty `PositionsResponse` (A2, 2026-09).

    A genuinely account-less box (fresh install, zero broker accounts
    configured anywhere) ALSO yields `per_acct == []`, but
    `_loaded_accounts()` is empty too in that case — correctly NOT an
    outage, so callers fall through to the legitimate empty-book path.
    """
    if per_acct:
        signal = _extract_per_account_signal(per_acct)
        return bool(signal) and all(s['fetch_failed'] for s in signal)
    from backend.brokers.registry import _loaded_accounts
    return bool(_loaded_accounts())


def _positions_partial_outage_accounts(per_acct: list) -> list[str]:
    """Account codes whose per-account frame is `fetch_failed=True` (zero
    rows, no last-known-good substitute available) while NOT every
    account failed this way — the "partial outage" shape.

    `pd.concat(per_acct, ...)` silently drops a `fetch_failed` frame's
    (non-)contribution from the resulting `raw`/`summary` totals — the
    account just vanishes from any per-account or TOTAL sum, as if it
    never existed, rather than being flagged as missing. Distinct from:
      - `_is_positions_outage` — ALL accounts failed this way; that case
        already raises before this helper would even be reached.
      - `_accounts_flagged_stale` — also covers the `stale`-but-has-rows
        LKG-substitute shape, which DOES still contribute real
        (if slightly outdated) data and is not this specific
        "silently vanishes from the sum" problem.

    Must be called BEFORE `pd.concat` — attrs are dropped after concat,
    same constraint as `_accounts_flagged_stale`.

    Returns a list (not set) so it's directly usable as a DataFrame
    `.attrs['partial_outage']` value (JSON/attrs-friendly, order-stable).
    A failed frame whose account code can't be resolved is still counted
    (as `'?'`) — never silently dropped, since a zero-row `fetch_failed`
    frame can never fall back to `df['account'].iloc[0]`.
    """
    if not per_acct:
        return []
    signal = _extract_per_account_signal(per_acct)
    failed = [s for s in signal if s['fetch_failed']]
    if not failed or len(failed) == len(signal):
        # Nothing failed, or full outage (already handled by
        # _is_positions_outage) — neither is the "partial" shape.
        return []
    return [s['account'] if s['account'] else "?" for s in failed]


def _accounts_flagged_stale(per_acct: list) -> set[str]:
    """Return account codes for per-account frames marked `stale` or
    `fetch_failed` — covers `_stale_substitute_frame`'s breaker-open path
    AND R1's any-failure substitution path, INCLUDING the no-LKG-available
    case where the frame carries zero rows (a rows-based `stale_accounts`
    build alone would silently miss those). Must be called BEFORE
    pd.concat — attrs are dropped after concat, same constraint as
    `_build_stale_since_map`.

    Reads `attrs['account']` first (set by `_stale_substitute_frame` on
    every return path); falls back to the frame's own `account` column
    for callers that populate rows without the attr.
    """
    out: set[str] = set()
    for s in _extract_per_account_signal(per_acct or []):
        if s['account'] and (s['stale'] or s['fetch_failed']):
            out.add(s['account'])
    return out


def _build_stale_since_map(per_acct: list) -> dict[str, str]:
    """Extract account → "HH:MM IST" map from stale-substituted DataFrames.

    Must be called BEFORE pd.concat (which drops DataFrame.attrs).
    Returns {} when no frames are stale or per_acct is empty.
    """
    from zoneinfo import ZoneInfo
    from datetime import datetime
    result: dict[str, str] = {}
    for s in _extract_per_account_signal(per_acct or []):
        if not s['stale_since'] or s['empty'] or not s['account']:
            continue
        try:
            result[s['account']] = datetime.fromtimestamp(
                float(s['stale_since']), tz=ZoneInfo("Asia/Kolkata")
            ).strftime("%H:%M IST")
        except Exception:
            pass
    return result


def _with_baseline_diff_day_change(df: "pl.DataFrame") -> "pl.DataFrame":
    """Return `df` with `day_change_val` overridden to the baseline-diff Day
    P&L SSOT when `realised` + `unrealised` + `prev_settlement_pnl` are
    present. No-op (returns `df` unchanged) when those columns are absent —
    preserves the legacy per-row `day_change_val` for callers/tests that
    don't carry the full baseline columns (e.g. paper-trading synthetic
    rows).

    Uses `pnl_math.baseline_diff_day_pnl_expr_with_fallback` when a `pnl`
    column is also present, so rows where `realised`/`unrealised` are both
    exactly 0 (not populated) fall back to `pnl` as the realised leg —
    the SAME trigger `_row_baseline_diff_day_pnl` (positions_helpers.py)
    uses row-by-row, so the live-fetch summary and the mode='both' merge
    path (which rebuilds via `build_summary_from_rows`) can never disagree
    on the same underlying data. Falls back to the plain (no-pnl-fallback)
    expression when `pnl` is absent.

    When a `baseline_stale` column is present (2026-11 Day P&L audit;
    corrected in the 6D follow-up audit), overrides the computed value
    on any row flagged True to its own lifetime `pnl` (never a hard
    0.0 — see `pnl_math.baseline_gap_day_pnl_substitute`'s docstring
    for why a flagged row must never silently read as "no loss" in the
    critical-tier `loss-positions-total` agent's own feed) — mirrors
    `_row_baseline_diff_day_pnl`'s own short-circuit, so this polars path
    (the live-fetch account/symbol summary) can never disagree with the
    row-level path about a daily_book snapshot-writer gap row's
    contribution to the rollup.
    """
    if not {'realised', 'unrealised'}.issubset(df.columns):
        return df
    from backend.api.algo.pnl_math import (
        baseline_diff_day_pnl_expr, baseline_diff_day_pnl_expr_with_fallback,
    )
    _base_col = 'prev_settlement_pnl' if 'prev_settlement_pnl' in df.columns else None
    if _base_col is None:
        df = df.with_columns(pl.lit(0.0).alias('prev_settlement_pnl'))
        _base_col = 'prev_settlement_pnl'
    if 'pnl' in df.columns:
        _expr = baseline_diff_day_pnl_expr_with_fallback(
            'realised', 'unrealised', 'pnl', _base_col
        )
    else:
        _expr = baseline_diff_day_pnl_expr('realised', 'unrealised', _base_col)
    if 'baseline_stale' in df.columns:
        # A flagged row substitutes its own lifetime `pnl` (never a hard
        # 0.0) — see pnl_math.baseline_gap_day_pnl_substitute. Falls
        # back to 0.0 only when `pnl` itself isn't present on this frame
        # (no real-pnl signal available either way in that case).
        _gap_fallback = (
            pl.col('pnl').cast(pl.Float64, strict=False).fill_null(0.0)
            if 'pnl' in df.columns else pl.lit(0.0)
        )
        _expr = (
            pl.when(pl.col('baseline_stale').fill_null(False))
            .then(_gap_fallback)
            .otherwise(_expr)
        )
    return df.with_columns(_expr.alias('day_change_val'))


def _build_polars_summary(df: "pl.DataFrame") -> "pl.DataFrame":
    """Build a per-account + TOTAL summary DataFrame from the live-positions polars frame.

    `day_change_val` is the baseline-diff Day P&L SSOT, summed per account
    (see `_with_baseline_diff_day_change`) — NOT the legacy per-row
    apply_day_change_backstop value.

    The day_change_percentage denominator is Σ|close × qty| per account —
    the same formula the snapshot path uses via `build_summary_from_rows`.
    Returns a polars DataFrame with columns:
      account, pnl, day_change_val, day_change_percentage, day_prev_val
    """
    df = _with_baseline_diff_day_change(df)
    df = df.with_columns(
        (pl.col('prev_close') * pl.col('quantity')).abs().alias('_prev_val')
    )
    sum_cols = [c for c in ('pnl', 'day_change_val', '_prev_val') if c in df.columns]
    if sum_cols:
        grouped = df.group_by('account').agg([pl.col(c).sum() for c in sum_cols])
    else:
        grouped = pl.DataFrame({'account': []})
    for col in ('pnl', 'day_change_val', '_prev_val'):
        if col not in grouped.columns:
            grouped = grouped.with_columns(pl.lit(0.0).alias(col))
    totals = pl.DataFrame([{
        'account': 'TOTAL',
        'pnl': grouped['pnl'].sum(),
        'day_change_val': grouped['day_change_val'].sum(),
        '_prev_val': grouped['_prev_val'].sum(),
    }])
    summary_df = pl.concat([grouped, totals], how='diagonal').fill_nan(0).fill_null(0)
    return summary_df.with_columns(
        (pl.col('day_change_val') / pl.col('_prev_val').replace(0, None) * 100)
        .fill_nan(0).fill_null(0)
        .alias('day_change_percentage')
    ).rename({'_prev_val': 'day_prev_val'})


def _polars_df_to_structs(struct_cls, df: "pl.DataFrame") -> list:
    """Convert a polars summary DataFrame's rows into a list of msgspec
    Structs, coercing null → 0 (Polars fill_null upstream already handles
    most cases; this is a final defensive pass). Shared by the account-level
    (`PositionsSummaryRow`) and symbol-level (`PositionsSymbolSummaryRow`)
    rollup conversions in `_fetch()` — extracted to keep `_fetch()`'s own
    cyclomatic complexity under the project's D-grade gate.
    """
    return [
        struct_cls(**{k: (v if v is not None else 0) for k, v in r.items()})
        for r in df.to_dicts()
    ]


def _build_polars_symbol_summary(df: "pl.DataFrame") -> "pl.DataFrame":
    """Build a per-symbol (across accounts) + TOTAL summary DataFrame from the
    live-positions polars frame. Parallel rollup to `_build_polars_summary`,
    grouped by `tradingsymbol` instead of `account`. Returns a polars
    DataFrame with columns: tradingsymbol, pnl, day_change_val,
    day_change_percentage, day_prev_val.
    """
    df = _with_baseline_diff_day_change(df)
    df = df.with_columns(
        (pl.col('prev_close') * pl.col('quantity')).abs().alias('_prev_val')
    )
    sum_cols = [c for c in ('pnl', 'day_change_val', '_prev_val') if c in df.columns]
    if sum_cols and 'tradingsymbol' in df.columns:
        grouped = df.group_by('tradingsymbol').agg([pl.col(c).sum() for c in sum_cols])
    else:
        grouped = pl.DataFrame({'tradingsymbol': []})
    for col in ('pnl', 'day_change_val', '_prev_val'):
        if col not in grouped.columns:
            grouped = grouped.with_columns(pl.lit(0.0).alias(col))
    totals = pl.DataFrame([{
        'tradingsymbol': 'TOTAL',
        'pnl': grouped['pnl'].sum(),
        'day_change_val': grouped['day_change_val'].sum(),
        '_prev_val': grouped['_prev_val'].sum(),
    }])
    summary_df = pl.concat([grouped, totals], how='diagonal').fill_nan(0).fill_null(0)
    return summary_df.with_columns(
        (pl.col('day_change_val') / pl.col('_prev_val').replace(0, None) * 100)
        .fill_nan(0).fill_null(0)
        .alias('day_change_percentage')
    ).rename({'_prev_val': 'day_prev_val'})


def _restore_closed_position_avg_cost(raw: "pd.DataFrame") -> None:
    """Restore `average_price` for a flat (quantity == 0) live position row.

    2026-11-05 live fix (operator: "lots, price, avg for positions
    closed are shown as zero. keep the correct values."). Kite zeroes
    `average_price` once a position's net quantity goes to zero —
    documented broker behaviour, not a signal that no entry price
    exists. The row's own whole-life `buy_price`/`sell_price` fields
    (NOT the today-only `day_buy_price`/`day_sell_price` pair) still
    carry the real entry price for whichever side opened the position.
    Same derivation `daily_snapshot.py:_positions_build_row` uses for
    the daily_book write path (`pnl_math.closed_position_entry_price`)
    — this is the live-fetch-path counterpart, since a closed position
    is most commonly viewed live (during market hours, right after the
    close) rather than only in the overnight snapshot.

    No-op when `raw` is empty or lacks the columns this needs — a
    missing `buy_price`/`sell_price` pair just means the fallback
    (Kite's own zeroed `average_price`, left untouched) applies, same
    as before this fix.
    """
    if raw.empty or 'average_price' not in raw.columns or 'quantity' not in raw.columns:
        return
    _qty = pd.to_numeric(raw['quantity'], errors='coerce').fillna(0)
    _flat_mask = (_qty == 0)
    if not _flat_mask.any():
        return
    from backend.api.algo.pnl_math import closed_position_entry_price

    def _entry_price(row):
        avg_px = pd.to_numeric(row.get('average_price'), errors='coerce')
        avg_px = float(avg_px) if pd.notna(avg_px) else 0.0
        oq_raw = pd.to_numeric(row.get('overnight_quantity'), errors='coerce')
        oq_raw = float(oq_raw) if pd.notna(oq_raw) else 0.0
        return closed_position_entry_price(row.to_dict(), avg_px, oq_raw)

    raw.loc[_flat_mask, 'average_price'] = raw.loc[_flat_mask].apply(_entry_price, axis=1)


def _restore_closed_position_lots(raw: "pd.DataFrame") -> None:
    """Set `lots` (entry lot count) for a flat (quantity == 0) live
    position row — the live-fetch-path sibling of `_restore_closed_
    position_avg_cost` above, same 2026-11-05 live fix. Kite zeroes the
    lot count along with `average_price` once net quantity hits zero.

    `PositionRow.lots` is deliberately left `None` (never 0) for every
    OTHER row — `lotsForRow.js`'s frontend fast path treats `lots != null`
    as "trust this value," so a real 0 on a genuinely-open position would
    wrongly short-circuit its own qty/lot_size derivation. Only a flat
    row, where no other derivation is possible (qty is 0), gets a real
    value here.

    Mirrors `daily_snapshot.py:_positions_build_row`'s identical
    `multiplier > 1` branch exactly — MCX/NCO's `entry_qty_raw` is
    already lot-equivalent after `broker_apis._annotate_lot_size`'s own
    contract scaling, so it is NOT divided by `lot_size` a second time.
    """
    if raw.empty or 'quantity' not in raw.columns or 'lot_size' not in raw.columns:
        return
    _qty = pd.to_numeric(raw['quantity'], errors='coerce').fillna(0)
    _flat_mask = (_qty == 0)
    if not _flat_mask.any():
        return
    from backend.api.algo.pnl_math import closed_position_entry_lots

    def _entry_lots(row):
        oq_raw = pd.to_numeric(row.get('overnight_quantity'), errors='coerce')
        oq_raw = float(oq_raw) if pd.notna(oq_raw) else 0.0
        entry_qty_raw = closed_position_entry_lots(row.to_dict(), oq_raw)
        if entry_qty_raw is None:
            return None
        multiplier = pd.to_numeric(row.get('multiplier'), errors='coerce')
        multiplier = float(multiplier) if pd.notna(multiplier) else 1.0
        lot_size_val = pd.to_numeric(row.get('lot_size'), errors='coerce')
        lot_size_val = int(lot_size_val) if pd.notna(lot_size_val) else 0
        if multiplier > 1:
            return int(entry_qty_raw)
        return int(entry_qty_raw) // lot_size_val if lot_size_val > 0 else None  # #72

    if 'lots' not in raw.columns:
        raw['lots'] = None
    raw.loc[_flat_mask, 'lots'] = raw.loc[_flat_mask].apply(_entry_lots, axis=1)


def _apply_flat_row_hygiene(raw: "pd.DataFrame") -> None:
    """Zero day_change and day_change_percentage for pure intraday round-trips.

    Rows with quantity==0 AND overnight_quantity==0 are pure intraday
    round-trips where LTP is meaningless and day_change_val should be zero.
    Closed overnight positions (qty==0, oq>0) must retain their backstop
    day_change_val set by apply_day_change_backstop — this function must NOT
    overwrite them.

    No-ops when raw is empty or the relevant columns are absent.
    """
    import pandas as _pd
    if raw.empty or 'quantity' not in raw.columns:
        return
    _qty = _pd.to_numeric(raw['quantity'], errors='coerce').fillna(0)
    _oq  = _pd.to_numeric(
        raw['overnight_quantity'] if 'overnight_quantity' in raw.columns
        else _pd.Series(0.0, index=raw.index),
        errors='coerce',
    ).fillna(0)
    _flat_mask = (_qty == 0) & (_oq == 0)
    if not _flat_mask.any():
        return
    if 'day_change' in raw.columns:
        raw.loc[_flat_mask, 'day_change'] = 0.0
    # day_change_val: only zero when pnl is also zero (break-even round-trip).
    # When abs(pnl) > 0.005 the backstop (apply_day_change_backstop Case 3)
    # has already restored dcv = pnl for this closed intraday row — preserve it
    # so the NavStrip P slot shows the realised gain/loss, not phantom zero.
    # Half-paisa threshold (0.005) matches _override_stale_close_from_snapshot.
    if 'day_change_val' in raw.columns:
        _pnl_raw = (
            raw['pnl'] if 'pnl' in raw.columns
            else _pd.Series(0.0, index=raw.index)
        )
        _pnl = _pd.to_numeric(_pnl_raw, errors='coerce').fillna(0)
        raw.loc[_flat_mask & (_pnl.abs() < 0.005), 'day_change_val'] = 0.0
    # day_change_percentage: denominator collapses to 0 when qty=0;
    # undefined percentage — zero it rather than show a spurious value.
    if 'day_change_percentage' in raw.columns:
        raw.loc[_flat_mask, 'day_change_percentage'] = 0.0
