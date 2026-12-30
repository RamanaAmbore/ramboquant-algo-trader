"""Market-data backfill pure helpers (key index, missing-value tests, derived recompute).

Moved verbatim out of broker_apis.py (facade split, no behaviour change).
"""
from backend.brokers.broker_last_good import is_dead_quote
import pandas as pd
from backend.shared.exchanges import DEFAULT_FO_EXCHANGE, FO_EXCHANGES, exch_or_default
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger('backend.brokers.broker_apis')


def _bmd_build_key_index(df):
    """Compute the missing-row mask, the per-row quote key list, and
    the deduplicated list of quote keys to fetch.

    Returns (mask_series, key_per_row_list, unique_keys_list). When no
    row needs backfill, returns (None, [], [])."""
    # A row needs backfill if EITHER prev_close or last_price is
    # zero / missing. Unions across both criteria so the single
    # batched quote call covers everything.
    _cls_missing = (pd.to_numeric(df['prev_close'], errors='coerce').fillna(0).le(0)
                    if 'prev_close' in df.columns
                    else pd.Series(False, index=df.index))
    _ltp_missing = (pd.to_numeric(df['last_price'], errors='coerce').fillna(0).le(0)
                    if 'last_price' in df.columns
                    else pd.Series(False, index=df.index))
    _missing = _cls_missing | _ltp_missing

    # Stale fingerprint: overnight F&O position where Kite REST LTP = prev_close
    # (WS tick not yet received; day_change_val collapses to 0 when ltp = cls).
    # Extend the backfill batch so PriceBroker.quote() delivers a fresh LTP and
    # _bmd_recompute_derived can fix day_change_val = (fresh_ltp - cls) × qty.
    _FO_EXCH = set(FO_EXCHANGES)  # registry: also NCO, BCD (#44)
    if ('overnight_quantity' in df.columns and 'exchange' in df.columns
            and 'last_price' in df.columns and 'prev_close' in df.columns):
        _oq_s   = pd.to_numeric(df['overnight_quantity'], errors='coerce').fillna(0)
        _exch_s = df['exchange'].fillna('').astype(str).str.upper()
        _ltp_s  = pd.to_numeric(df['last_price'],  errors='coerce').fillna(0)
        _cls_s  = pd.to_numeric(df['prev_close'],  errors='coerce').fillna(0)
        _stale_fp = (
            (_oq_s != 0) &
            (_exch_s.isin(_FO_EXCH)) &
            (_ltp_s > 0) & (_cls_s > 0) &
            ((_ltp_s - _cls_s).abs() <= 0.005)
        )
        _missing = _missing | _stale_fp

    if not _missing.any():
        return None, [], []

    _missing_rows = df[_missing]
    _key_per_row: list[str] = []
    _seen_keys: set[str] = set()
    _unique_keys: list[str] = []
    _exch_vals = (
        _missing_rows['exchange'].fillna('').astype(str).str.upper()
        if 'exchange' in _missing_rows.columns
        else pd.Series(DEFAULT_FO_EXCHANGE, index=_missing_rows.index)
    )
    _sym_vals = (
        _missing_rows['tradingsymbol'].fillna('').astype(str).str.upper()
        if 'tradingsymbol' in _missing_rows.columns
        else pd.Series('', index=_missing_rows.index)
    )
    for _exch_raw, _sym in zip(_exch_vals.tolist(), _sym_vals.tolist()):
        _exch = exch_or_default(_exch_raw)
        if _sym:
            _k = f"{_exch}:{_sym}"
            _key_per_row.append(_k)
            if _k not in _seen_keys:
                _seen_keys.add(_k)
                _unique_keys.append(_k)
        else:
            _key_per_row.append('')
    return _missing, _key_per_row, _unique_keys


def _is_dead_raw_quote(q: dict) -> bool:
    """Dead-quote test on a raw broker quote dict (see `is_dead_quote`)."""
    try:
        depth = q.get('depth') or {}
        def _top(side):
            rows = depth.get(side) or []
            return (rows[0].get('price') if rows and isinstance(rows[0], dict) else 0) or 0
        ohlc = q.get('ohlc') if isinstance(q.get('ohlc'), dict) else {}
        return is_dead_quote(
            q.get('last_price'), ohlc.get('close'), q.get('volume'),
            _top('buy'), _top('sell'),
        )
    except Exception:
        return False


def _bmd_is_missing_val(value) -> bool:
    """A row's close/last_price is missing when it's NaN, non-numeric, or ≤0."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return True
    if v != v:  # NaN
        return True
    return v <= 0


def _bmd_mark_stale_column(df, stale_indices: set) -> None:
    """Mark rows whose LTP came from the last-known-good cache so
    routes can propagate the staleness flag to the response schema."""
    if not stale_indices:
        return
    if 'last_price_stale' not in df.columns:
        df['last_price_stale'] = False
    for idx in stale_indices:
        df.at[idx, 'last_price_stale'] = True
    logger.info(
        f"market-data backfill: {len(stale_indices)} rows rescued "
        f"by last-known-good LTP cache (live sources unavailable)"
    )


def _bmd_recompute_derived(df, patched_indices: set) -> None:
    """Re-run the (LTP - close) × qty recompute on patched rows only.
    The per-account fetch already wrote a value (0 or broker-
    reported) the consumer treats as authoritative — overwrite it
    now that we have real market data. Also recomputes pnl / cur_val /
    pnl_percentage / day_change / day_change_percentage as available."""
    _qty_col = 'quantity' if 'quantity' in df.columns else 'opening_quantity'
    if _qty_col not in df.columns or 'last_price' not in df.columns:
        return

    _idx_array = pd.Index(sorted(patched_indices))
    _ltp_p = pd.to_numeric(df.loc[_idx_array, 'last_price'], errors='coerce').fillna(0)
    _cls_p = pd.to_numeric(df.loc[_idx_array, 'prev_close'], errors='coerce').fillna(0)
    _qty_p = pd.to_numeric(df.loc[_idx_array, _qty_col], errors='coerce').fillna(0)
    _dcv_p = (_ltp_p - _cls_p) * _qty_p
    _valid_p = (_ltp_p > 0) & (_cls_p > 0)
    if 'day_change_val' in df.columns:
        # Only overwrite when the broker did not supply a decomposed intraday
        # P&L value (i.e. the existing value is zero or NaN/None). Dhan/Groww
        # rows that already carry the correct decomposed value (accounting for
        # day buys/sells) must not be clobbered by this naive formula.
        _existing_dcv = pd.to_numeric(
            df.loc[_idx_array, 'day_change_val'], errors='coerce'
        )
        _should_overwrite = _valid_p & (_existing_dcv.isna() | (_existing_dcv == 0.0))
        df.loc[_idx_array, 'day_change_val'] = _dcv_p.where(
            _should_overwrite, df.loc[_idx_array, 'day_change_val']
        )
    else:
        df.loc[_idx_array, 'day_change_val'] = _dcv_p.where(_valid_p, 0.0)
    if 'day_change' in df.columns:
        df.loc[_idx_array, 'day_change'] = _ltp_p - _cls_p

    # day_change_percentage rides off close × qty in the consumer's
    # per-account summary. For row-level we update the column
    # directly so the API response is consistent.
    if 'day_change_percentage' in df.columns:
        _prev_val_p = (_cls_p * _qty_p).abs()
        _pct_p = (_dcv_p / _prev_val_p.replace(0, pd.NA) * 100).fillna(0)
        df.loc[_idx_array, 'day_change_percentage'] = _pct_p.where(
            _valid_p, df.loc[_idx_array, 'day_change_percentage']
        )

    # Recompute pnl on rows where LTP was patched and we have a
    # cost basis. The source broker's pnl on those rows was
    # computed against the (broken) zero LTP, so it's typically
    # wrong (= -cost × qty for a long position). Cost basis is
    # the only field we trust the source broker for here — it's
    # the account-specific fact only that broker knows.
    if 'average_price' in df.columns and 'pnl' in df.columns:
        _avg_p = pd.to_numeric(df.loc[_idx_array, 'average_price'], errors='coerce').fillna(0)
        _mtm_p = (_ltp_p - _avg_p) * _qty_p
        _pnl_calc = _mtm_p
        # Include realised when present (positions carry it; holdings
        # typically don't because holdings are open-only).
        if 'realised' in df.columns:
            _rea_p = pd.to_numeric(df.loc[_idx_array, 'realised'], errors='coerce').fillna(0)
            _pnl_calc = _pnl_calc + _rea_p
        _valid_pnl = (_ltp_p > 0) & (_avg_p > 0)
        df.loc[_idx_array, 'pnl'] = _pnl_calc.where(
            _valid_pnl, df.loc[_idx_array, 'pnl']
        )
        # Mirror the mark-to-market leg onto `unrealised` — Day P&L now
        # sources from `realised + unrealised` (baseline-diff SSOT), not
        # `pnl`. Without this, `unrealised` stays whatever the source
        # broker shipped before the LTP was backfilled (Dhan in
        # particular sets `unrealised = pnl_calc = 0` when it omits LTP
        # — see `_normalise_position_prices_and_pnl` — so a fresh LTP
        # here silently never reaches Day P&L, showing a phantom loss of
        # the full pre-existing MTM). Never touches `realised`.
        if 'unrealised' in df.columns:
            df.loc[_idx_array, 'unrealised'] = _mtm_p.where(
                _valid_pnl, df.loc[_idx_array, 'unrealised']
            )
        # cur_val + pnl_percentage chain off pnl — keep them
        # consistent when present.
        if 'inv_val' in df.columns and 'cur_val' in df.columns:
            _inv_p = pd.to_numeric(df.loc[_idx_array, 'inv_val'], errors='coerce').fillna(0)
            # Use ltp × qty for cur_val (not inv_val + pnl). When last_price was
            # zero the broker's pnl was also stale (= -cost × qty), so
            # inv_val + pnl would give ~0. ltp × qty is the authoritative market
            # value; fall back to inv_val only when the patched ltp is still 0.
            df.loc[_idx_array, 'cur_val'] = (_ltp_p * _qty_p).where(_ltp_p > 0, _inv_p)
            if 'pnl_percentage' in df.columns:
                _pp = (df.loc[_idx_array, 'pnl'] / _inv_p.replace(0, pd.NA) * 100).fillna(0)
                df.loc[_idx_array, 'pnl_percentage'] = _pp
