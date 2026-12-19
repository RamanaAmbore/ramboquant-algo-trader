"""Holdings/positions DataFrame enrichment (polars expression builders).

Pure no-behaviour extraction from broker_apis.py; broker_apis re-exports every
name below so ``backend.brokers.broker_apis.<name>`` keeps working.
"""
import numpy as np
import pandas as pd
import polars as pl

from backend.api.algo.pnl_math import decomposed_intraday_pnl, naive_day_pnl
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.brokers.broker_apis")


def _col_f64(col: str) -> pl.Expr:
    """Return a Float64 expression for `col`, coercing nulls/bad values to 0.0."""
    return pl.col(col).cast(pl.Float64, strict=False).fill_null(0.0)


def _col_f64_nullable(col: str) -> pl.Expr:
    """Like _col_f64 but keeps nulls as nulls (for broker-value trust checks)."""
    return pl.col(col).cast(pl.Float64, strict=False)


def _build_holdings_pnl_expr(
    lf: "pl.DataFrame",
    has_pnl: bool,
) -> "pl.Expr":
    """Polars expression for the `pnl` column in holdings enrichment.
    Trust broker pnl when not-null AND non-zero; otherwise compute from
    (ltp-avg)*qty.
    Caller must confirm has_ltp + has_avg + has_qty before calling.
    Uses `quantity` (remaining shares) not `opening_quantity` (original lot) so
    partial-sold holdings don't overstate P&L on the already-sold portion.

    The non-zero guard is required because Kite sends pnl=0.0 explicitly
    (not null) during the pre-market window when last_price=0. Trusting that
    zero would set cur_val = inv_val + 0 = inv_val, making the NavStrip H slot
    show invested amount instead of current market value.
    At true breakeven (ltp==avg) the formula also gives 0, so there is no
    regression for genuinely flat positions.
    """
    _ltp = _col_f64("last_price")
    _avg = _col_f64("average_price")
    _qty = _col_f64("quantity")
    _pnl_calc = (_ltp - _avg) * _qty
    if has_pnl:
        _broker_pnl = _col_f64_nullable("pnl")
        # Trust broker pnl only when non-null AND non-zero. A zero from the
        # broker is indistinguishable from "no data" (e.g. Kite pre-market
        # window sends pnl=0 when last_price=0). At true breakeven (ltp==avg)
        # the computed formula also gives 0, so there is no regression.
        _valid_prices = (_ltp > 0) & (_avg > 0)
        return (
            pl.when(_broker_pnl.is_not_null() & (_broker_pnl != 0.0))
            .then(_broker_pnl)
            .when(_valid_prices)
            .then(_pnl_calc)
            .otherwise(pl.lit(0.0))
            .alias("pnl")
        )
    return (
        pl.when((_ltp > 0) & (_avg > 0))
        .then(_pnl_calc)
        .otherwise(pl.lit(0.0))
        .alias("pnl")
    )


def _build_holdings_curval_exprs(
    lf: "pl.DataFrame",
    has_qty: bool = True,
    cols: "set | None" = None,
) -> list["pl.Expr"]:
    """Polars expressions for cur_val and pnl_percentage.
    Requires `pnl` to already exist as a materialised column in `lf`
    (i.e. from a prior with_columns pass). Do NOT call this in the same
    with_columns pass that computes `pnl` — sibling aliases are invisible
    to each other within a single pass.

    cur_val = ltp × qty when ltp > 0, otherwise inv_val (fallback).
    Using inv_val + pnl was wrong: when Kite sends last_price=0 during
    the pre-market / rate-limit cooloff window, pnl=0 too, so
    cur_val = inv_val + 0 = inv_val — showing invested value as current
    value in the NavStrip H slot.

    When `quantity` is absent but `opening_quantity` is present, use the
    latter. When neither qty column is available (broker frame has neither),
    fall back to inv_val + pnl (old formula) to avoid a ColumnNotFoundError.
    """
    _pnl_expr = pl.col("pnl")
    _inv_expr = _col_f64("inv_val")
    _ltp_expr = _col_f64("last_price")

    # Resolve qty column — prefer `quantity` (remaining shares), fall back
    # to `opening_quantity`, then to None (no qty column present).
    _all_cols = cols if cols is not None else set(lf.columns)
    _qty_col = (
        "quantity"         if has_qty and "quantity"         in _all_cols else
        "opening_quantity" if "opening_quantity"              in _all_cols else
        None
    )

    if _qty_col is not None:
        _qty_expr = _col_f64(_qty_col)
        _cur_val_expr = (
            pl.when(_ltp_expr > 0)
            .then(_ltp_expr * _qty_expr)
            .otherwise(_inv_expr)
            .alias("cur_val")
        )
    else:
        # No qty column available — fall back to inv_val + pnl so the
        # function does not crash with ColumnNotFoundError.
        _cur_val_expr = (_inv_expr + _pnl_expr).alias("cur_val")

    return [
        _cur_val_expr,
        pl.when(_inv_expr != 0.0)
        .then(_pnl_expr / _inv_expr * 100.0)
        .otherwise(pl.lit(0.0))
        .alias("pnl_percentage"),
    ]


def _build_holdings_dcv_expr(
    lf: "pl.DataFrame",
    has_avg: bool,
    has_pnl: bool,
    has_dcv: bool,
) -> "pl.Expr":
    """Polars expression for day_change_val in holdings enrichment.
    Caller must confirm has_ltp + has_close + has_qty before calling.
    Day P&L = pnl − overnight_pnl (handles still-held / partial-sold /
    full-sold positions). Falls back to (ltp-close)*qty when intraday
    fields or broker pnl are absent.
    Uses `quantity` (remaining shares) not `opening_quantity` so partial-sold
    holdings compute day P&L only on the unsold portion.
    """
    _ltp = _col_f64("last_price")
    _cls = _col_f64("prev_close")
    _qty = _col_f64("quantity")
    if has_avg and has_pnl:
        _avg2      = _col_f64("average_price")
        _pnl2      = _col_f64_nullable("pnl")
        _overnight = (_cls - _avg2) * _qty
        _dcv_calc = pl.when(_pnl2.is_not_null()).then(
            _pnl2 - _overnight
        ).otherwise(
            (_ltp - _cls) * _qty
        )
    else:
        _dcv_calc = (_ltp - _cls) * _qty

    if has_dcv:
        _broker_dcv = _col_f64_nullable("day_change_val")
        return (
            pl.when(_broker_dcv.is_not_null())
            .then(_broker_dcv)
            .otherwise(_dcv_calc)
            .alias("day_change_val")
        )
    return (
        pl.when((_ltp > 0) & (_cls > 0))
        .then(_dcv_calc)
        .otherwise(pl.lit(0.0))
        .alias("day_change_val")
    )


def _apply_holdings_dcv_fallback(df: pd.DataFrame) -> None:
    """Fallback: when polars pass left day_change_val==0 but the broker supplied
    a scalar day_change (ltp−close) with a valid close, multiply by quantity
    (remaining shares, not opening_quantity). Handles Dhan/Groww rows where
    backfill symbol resolution failed so the main formula could not fire.
    Mutates df in place; no-op when required columns absent.
    """
    _qty_col = "quantity" if "quantity" in df.columns else "opening_quantity"
    _cols = ("day_change", "day_change_val", "prev_close", _qty_col)
    if not all(c in df.columns for c in _cols):
        return
    _f_dcv = pd.to_numeric(df["day_change_val"],  errors="coerce").fillna(0)
    _f_dc  = pd.to_numeric(df["day_change"],       errors="coerce").fillna(0)
    _f_cls = pd.to_numeric(df["prev_close"],        errors="coerce").fillna(0)
    _f_qty = pd.to_numeric(df[_qty_col],           errors="coerce").fillna(0)
    _mask  = (_f_dcv == 0) & (_f_dc != 0) & (_f_cls > 0) & (_f_qty != 0)
    if _mask.any():
        df.loc[_mask, "day_change_val"] = (_f_dc * _f_qty)[_mask]


def _enrich_holdings_qty_col(cols: set) -> str:
    """Select the correct qty column: `quantity` (remaining) preferred; fallback opening_quantity."""
    return "quantity" if "quantity" in cols else "opening_quantity"


def _build_holdings_computed_exprs(
    lf: "pl.DataFrame",
    has_ltp: bool,
    has_avg: bool,
    has_qty: bool,
    has_close: bool,
    has_pnl: bool,
    has_invval: bool,
    has_dcv: bool,
    cols: set,
) -> "list[pl.Expr]":
    """Build pass-2 Polars derived-column expressions for holdings enrichment.
    Called from _enrich_holdings after pnl has already been materialised in lf
    by a separate pass-1 with_columns call. This function must NOT add the pnl
    expression — that is owned by pass 1 in _enrich_holdings.
    Extracted to keep parent CC at grade C.
    """
    exprs: list[pl.Expr] = []

    if has_pnl and has_invval:
        # pnl was materialised in pass 1 (_enrich_holdings) before this
        # function is called; it is a real column in lf, not a sibling alias.
        exprs.extend(_build_holdings_curval_exprs(lf, has_qty=has_qty, cols=cols))

    if has_close and has_avg:
        exprs.append(
            (_col_f64("prev_close") - _col_f64("average_price"))
            .alias("price_change")
        )

    if has_ltp and has_close and has_qty:
        exprs.append(_build_holdings_dcv_expr(lf, has_avg, has_pnl, has_dcv))
    elif "day_change" in cols:
        # Last-resort path: broker shipped a scalar day_change but not the
        # individual price columns needed for the formula. Multiply by
        # `quantity` (remaining shares) when available; fall back to
        # `opening_quantity` for adapters that only ship the original lot.
        _qty_name = "quantity" if has_qty else "opening_quantity"
        if _qty_name in cols:
            exprs.append(
                (_col_f64("day_change") * _col_f64(_qty_name))
                .alias("day_change_val")
            )

    if has_pnl and has_qty:
        exprs.append(
            pl.when(pl.col("quantity").cast(pl.Float64) != 0.0)
            .then(pl.col("pnl").cast(pl.Float64) / pl.col("quantity").cast(pl.Float64))
            .otherwise(pl.lit(0.0))
            .alias("pnl_per_share")
        )

    return exprs


def _enrich_holdings_writeback(df: pd.DataFrame, lf: "pl.DataFrame") -> None:
    """Write computed Polars columns back to the pandas DataFrame in-place."""
    for c in ("pnl", "inv_val", "cur_val", "pnl_percentage", "price_change", "day_change_val", "pnl_per_share"):
        if c in lf.columns:
            df[c] = lf[c].to_pandas()


def _enrich_holdings(df: pd.DataFrame) -> pd.DataFrame:
    """Polars-vectorized computed-column enrichment for holdings DataFrames.

    Converts the pandas DataFrame to a Polars DataFrame once, applies derived
    columns in two sequential with_columns passes, then converts back to pandas:
      Pass 1 — pnl (must be materialised before pass 2 because Polars
                sibling aliases are invisible within a single with_columns call)
      Pass 2 — cur_val, pnl_percentage, price_change, day_change_val

    This replaces ~8 separate pd.to_numeric().fillna() + Series-arithmetic
    sequences — ~2-3× faster for typical 20-50 row per-account frames because
    Polars casts object-dtype columns to Float64 faster than pandas.

    All semantics from the original pandas path are preserved exactly — the
    same fallback priority rules, NaN-vs-0 sentinel distinctions, and the
    broker-value trust hierarchy (use broker column when not-null, fall back
    to our formula otherwise).
    """
    cols = set(df.columns)

    # Merge pledged (collateral_quantity) and unsettled (t1_quantity) shares into
    # effective quantity so holdings locked as margin collateral remain visible.
    # Kite returns quantity=0, collateral_quantity=N for pledged holdings —
    # leaving them separate zeros out inv_val/cur_val and hides them in Pulse.
    if "quantity" in cols:
        _qty = pd.to_numeric(df["quantity"], errors="coerce").fillna(0).astype(int)
        if "collateral_quantity" in cols:
            _qty = _qty + pd.to_numeric(df["collateral_quantity"], errors="coerce").fillna(0).astype(int)
        if "t1_quantity" in cols:
            _qty = _qty + pd.to_numeric(df["t1_quantity"], errors="coerce").fillna(0).astype(int)
        df["quantity"] = _qty
        cols = set(df.columns)  # refresh after mutate

    # ── inv_val = avg × qty (remaining shares, not opening_quantity) ──
    # Use `quantity` (remaining after partial sells) for all value/P&L
    # computations. `opening_quantity` is kept as a display-only field.
    _qty_col_name = _enrich_holdings_qty_col(cols)
    if {"average_price", _qty_col_name}.issubset(cols):
        df["inv_val"] = (
            pd.to_numeric(df["average_price"], errors="coerce").fillna(0)
            * pd.to_numeric(df[_qty_col_name], errors="coerce").fillna(0)
        )

    # ── Polars block: pnl (pass 1), then cur_val / pnl_percentage /
    #    price_change / day_change_val (pass 2) ──────────────────────
    # Build a polars frame from the current pandas df (after inv_val).
    # Two passes are required because Polars sibling aliases are invisible
    # within a single with_columns call — pnl must be in the frame before
    # cur_val / pnl_percentage can reference it.
    cols = set(df.columns)  # refresh after inv_val

    has_ltp    = "last_price"     in cols
    has_avg    = "average_price"  in cols
    has_qty    = "quantity"       in cols  # remaining shares after partial sells
    has_close  = "prev_close"     in cols
    has_pnl    = "pnl"            in cols
    has_invval = "inv_val"        in cols
    has_dcv    = "day_change_val" in cols

    lf = pl.from_pandas(df, nan_to_null=True)

    # ── Pass 1: materialise pnl so pass-2 expressions can reference it
    #    as a real column (sibling aliases are invisible within a single
    #    with_columns call — the Polars sibling-alias bug).
    if has_ltp and has_avg and has_qty:
        lf = lf.with_columns([_build_holdings_pnl_expr(lf, has_pnl)])
        has_pnl = True  # pnl now exists in the frame

    # ── Pass 2: cur_val, pnl_percentage, price_change, day_change_val
    #    These may reference the pnl column materialised in pass 1.
    exprs2 = _build_holdings_computed_exprs(
        lf, has_ltp, has_avg, has_qty, has_close,
        has_pnl, has_invval, has_dcv, cols,
    )
    if exprs2:
        lf = lf.with_columns(exprs2)

    # Write back only the columns that now exist in the polars frame
    # (avoids KeyError if an expression alias didn't fire).
    _enrich_holdings_writeback(df, lf)

    _apply_holdings_dcv_fallback(df)

    # authorised_date — keep in pandas (datetime parse + strftime is
    # one line; not worth a polars round-trip for a rarely-present column).
    if "authorised_date" in df.columns:
        df["authorised_date"] = pd.to_datetime(
            df["authorised_date"], errors="coerce"
        ).dt.strftime("%d%b%y")

    return df


def _capture_per_account_signal(frames: list[pd.DataFrame]) -> list[dict]:
    """Extract {account, stale, fetch_failed, stale_since} from each
    input frame's OWN `.attrs` before `_apply_backfill_to_list` collapses
    them into one combined frame via `pd.concat`.

    2026-09-27 audit fix: `pd.concat` clears `.attrs` on the resulting
    frame whenever the inputs' attrs differ — the normal case here, since
    only a stale/failed account's frame carries these keys at all. A
    fetch_failed frame with zero rows is ALSO excluded from `non_empty`
    entirely (silently absent from the concatenated data), so its signal
    would be lost twice over without this capture. Stashed onto the
    combined frame's own attrs as `_per_account_signal` so
    `positions.py`'s stale/outage detection (which needs this recorded
    BEFORE concat, per its own docstrings) can still read it after the
    fact. See `positions.py:_extract_per_account_signal`.
    """
    out: list[dict] = []
    for df in frames:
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


def _stale_accounts_from_signal(combined: "pd.DataFrame") -> set[str]:
    """Account codes flagged `stale=True` in `combined.attrs['_per_account_signal']`
    (set by `_apply_backfill_to_list`). Used by the post-backfill LKG
    re-record passes in `_fetch_holdings_cached`/`_fetch_positions_cached`
    to skip re-stamping a stale-substituted account's `stale_since` —
    see those call sites for the 2026-09-27 audit fix this backs.
    """
    return {
        s["account"] for s in (combined.attrs.get("_per_account_signal") or [])
        if s.get("stale") and s.get("account")
    }


def _broker_kind(broker) -> str:
    """Resolve a broker adapter instance to its P&L-sourcing category:
    'kite' (default — also covers the legacy `kite=` path where
    `broker is None`), 'dhan', or 'groww'.

    Reads `broker.broker_id` rather than `type(broker).__name__`. The
    latter always reads "RemoteBroker" when running under
    RAMBOQ_USE_CONN_SERVICE=1 (main API process), which would silently
    misclassify every Dhan/Groww account as Kite. `broker_id` is
    overridden correctly by every adapter (KiteBroker → "zerodha_kite",
    DhanBroker → "dhan", GrowwBroker → "groww") AND by RemoteBroker
    (forwards the real vendor id from conn_service), so this works
    identically in both process topologies.
    """
    if broker is None:
        return "kite"
    try:
        bid = str(getattr(broker, "broker_id", "") or "").lower()
    except Exception:
        return "kite"
    if "dhan" in bid:
        return "dhan"
    if "groww" in bid:
        return "groww"
    return "kite"


def _positions_total_pnl_expr(
    broker_kind: str,
    broker_pnl: "pl.Expr",
    broker_realised: "pl.Expr",
    broker_unrealised: "pl.Expr",
    pnl_calc: "pl.Expr",
    pnl_calc_valid: "pl.Expr",
) -> "pl.Expr":
    """Per-broker `current_total_profit = realised + unrealised` sourcing.

    Pure function — polars Exprs in, polars Expr out — so it can be
    unit-tested independently of the enrichment pipeline it feeds.

      • Kite:  native `pnl` already equals `realised + unrealised`
        (confirmed via Zerodha's own forum statement). Use it directly
        when non-null. Adding `realised` on top double-counts — that
        was the historical bug this function fixes.
      • Groww: mirrors Kite when its native `pnl` is non-null. Falls
        back to `realised + unrealised` only when `pnl` is null/absent
        (the adapter must emit a genuine null for "absent" — see
        `backend/brokers/adapters/groww.py`'s row-builder note).
      • Dhan:  no trustworthy native combined field. Always
        `realised (native) + (ltp − avg) × qty` (locally derived,
        `pnl_calc` — both inputs broker-authoritative for Dhan). The
        adapter's own `pnl` field is itself just `pnl_calc` under a
        different name, so it is never read here. `pnl_calc_valid`
        (`(ltp>0)&(avg>0)`) gates the derived term to 0 on cold/pre-open
        rows — matches the Dhan adapter's own `_normalise_position_
        prices_and_pnl` guard, so a pre-open ltp=0 row contributes
        `realised` only rather than a phantom `−avg×qty` loss.

    Callers must pass `broker_realised` / `broker_unrealised` already
    `.fill_null(0.0)`'d (NaN/absent realised must be a no-op, not a
    null-poisoned sum) — see the two call-site invocations for the
    exact construction.
    """
    _bn = (broker_kind or "kite").lower()
    if _bn == "dhan":
        _guarded_calc = pl.when(pnl_calc_valid).then(pnl_calc).otherwise(pl.lit(0.0))
        return broker_realised + _guarded_calc
    if _bn == "groww":
        return (
            pl.when(broker_pnl.is_not_null())
            .then(broker_pnl)
            .otherwise(broker_realised + broker_unrealised)
        )
    # Kite (default).
    return (
        pl.when(broker_pnl.is_not_null())
        .then(broker_pnl)
        .otherwise(pnl_calc)
    )


def _enrich_positions(df: pd.DataFrame, broker_kind: str = "kite") -> pd.DataFrame:
    """Polars-vectorized computed-column enrichment for positions DataFrames.

    Converts to Polars once, evaluates all P&L and day-change expressions in a
    single with_columns pass, converts back to pandas. Replaces ~10 sequential
    pd.to_numeric().fillna() + Series-arithmetic chains. All semantics preserved:

      • day_change   = LTP − close (cosmetic per-share delta)
      • pnl          = current_total_profit (realised + unrealised),
                        sourced per-broker via `_positions_total_pnl_expr`
                        (`broker_kind` param — "kite"/"dhan"/"groww";
                        default "kite"). Kite/Groww trust native `pnl`
                        directly when present (already the combined
                        total — do NOT add `realised` on top, that
                        double-counts); Dhan/Groww-fallback compute
                        `realised + (LTP−avg)×qty` from primitives.
      • day_change_val:
          1. Decomposed intraday formula (full field set) — freezes closed positions
          2. broker.m2m when intraday fields absent
          3. Adapter-shipped day_change_val when present
          4. Naive (LTP−close)×qty otherwise
      • day_change_percentage = day_change_val / |close × qty| × 100
      • pnl_percentage        = pnl / |avg × qty| × 100
    """
    cols = set(df.columns)
    _intraday_fields = {'overnight_quantity', 'day_buy_quantity',
                        'day_sell_quantity', 'day_buy_value', 'day_sell_value'}
    has_intraday = _intraday_fields.issubset(cols)

    lf = pl.from_pandas(df, nan_to_null=True)

    _ltp = _col_f64('last_price')
    _avg = _col_f64('average_price')
    _cls = _col_f64('prev_close')
    _qty = _col_f64('quantity')

    _pnl_calc = (_ltp - _avg) * _qty

    # ── day_change_val (decomposed intraday formula or fallbacks) ────
    if has_intraday:
        # Canonical formula — see `backend/api/algo/pnl_math.py` for the
        # rationale. `decomposed_intraday_pnl` takes scalars or polars
        # exprs interchangeably (each op is `+ * −` so polars Expr math
        # broadcasts the same way pandas Series math does).
        _oq = _col_f64('overnight_quantity')
        _bq = _col_f64('day_buy_quantity')
        _sq = _col_f64('day_sell_quantity')
        _bv = _col_f64('day_buy_value')
        _sv = _col_f64('day_sell_value')
        _dcv_calc_expr = decomposed_intraday_pnl(
            _oq, _ltp, _cls, _bq, _bv, _sv, _sq,
        )
        # Validity guard: zero when LTP unhealthy (pre-open warm-up).
        _dcv_expr = pl.when(_ltp > 0).then(_dcv_calc_expr).otherwise(pl.lit(0.0))
    else:
        # Pre-intraday fallback. When close is missing/zero for fresh same-day
        # buys, use (LTP − avg) × qty so the row shows movement since entry.
        _dcv_naive = naive_day_pnl(_ltp, _cls, _qty)
        _dcv_entry = (_ltp - _avg) * _qty
        _dcv_calc_expr = pl.when((_cls <= 0) & (_avg > 0) & (_ltp > 0)).then(_dcv_entry).otherwise(_dcv_naive)
        if 'm2m' in cols:
            _broker_m2m = _col_f64_nullable('m2m')
            _dcv_expr = (
                pl.when(_broker_m2m.is_not_null())
                .then(_broker_m2m)
                .otherwise(_dcv_calc_expr)
            )
        elif 'day_change_val' in cols:
            _broker_dcv = _col_f64_nullable('day_change_val')
            _dcv_expr = (
                pl.when(_broker_dcv.is_not_null())
                .then(_broker_dcv)
                .otherwise(_dcv_calc_expr)
            )
        else:
            _dcv_expr = pl.when((_ltp > 0) & (_cls > 0)).then(_dcv_calc_expr).otherwise(pl.lit(0.0))

    # ── pnl (current_total_profit = realised + unrealised) ─────────────
    # Per-broker sourcing — see `_positions_total_pnl_expr` docstring.
    # Historical bug: `_broker_pnl + _broker_realised` unconditionally
    # double-counted for Kite, since Kite's native `pnl` already equals
    # realised + unrealised (confirmed via Zerodha's own forum statement).
    if 'pnl' in cols:
        _broker_pnl = _col_f64_nullable('pnl')
        _broker_realised = (
            _col_f64_nullable('realised').fill_null(0.0)
            if 'realised' in cols else pl.lit(0.0)
        )
        _broker_unrealised = (
            _col_f64_nullable('unrealised').fill_null(0.0)
            if 'unrealised' in cols else pl.lit(0.0)
        )
        _pnl_expr = _positions_total_pnl_expr(
            broker_kind, _broker_pnl, _broker_realised, _broker_unrealised, _pnl_calc,
            (_ltp > 0) & (_avg > 0),
        )
    else:
        _pnl_expr = (
            pl.when((_ltp > 0) & (_avg > 0))
            .then(_pnl_calc)
            .otherwise(pl.lit(0.0))
        )

    # First pass: day_change, pnl, day_change_val (independent of each other).
    lf = lf.with_columns([
        (_ltp - _cls).alias("day_change"),
        _pnl_expr.alias("pnl"),
        _dcv_expr.alias("day_change_val"),
    ])
    # Second pass: percentages that depend on the first pass results.
    # Contract A note: a position opened TODAY has prev_close=0 (no prior
    # session for this symbol), so |close × qty| collapses to 0 and the
    # percent would round to 0. Fall back to |avg × qty| (= notional at
    # entry) so opened-today rows still show a meaningful Day % — the same
    # number the operator computes mentally as `(LTP − entry)/entry × 100`.
    _close_denom = (_cls * _col_f64('quantity')).abs()
    _avg_denom   = (_col_f64('average_price') * _col_f64('quantity')).abs()
    lf = lf.with_columns([
        pl.when(_close_denom != 0.0)
        .then(pl.col("day_change_val") / _close_denom * 100.0)
        .when(_avg_denom != 0.0)
        .then(pl.col("day_change_val") / _avg_denom * 100.0)
        .otherwise(pl.lit(0.0))
        .alias("day_change_percentage"),
        pl.when((_col_f64('average_price') * _col_f64('quantity')).abs() != 0.0)
        .then(pl.col("pnl") / (_col_f64('average_price') * _col_f64('quantity')).abs() * 100.0)
        .otherwise(pl.lit(0.0))
        .alias("pnl_percentage"),
    ])

    # Write computed columns back to pandas.
    for c in ("day_change", "pnl", "day_change_val",
              "day_change_percentage", "pnl_percentage"):
        if c in lf.columns:
            df[c] = lf[c].to_pandas()

    return df
