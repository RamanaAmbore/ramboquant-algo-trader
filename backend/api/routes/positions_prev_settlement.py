"""Day-change / prev-settlement backfill helpers split out of positions.py (pure no-behaviour extraction; positions re-exports every name)."""

from backend.api.algo.pnl_math import decomposed_intraday_pnl
from backend.api.algo.pnl_math import naive_day_pnl
from backend.api.schemas import PositionRow
import pandas as pd


# Required columns for the decomposed (intraday-aware) day_change_val
# formula. When all five are present the formula uses overnight_qty ×
# (LTP − close) + buy/sell decomposition; otherwise falls back to
# (LTP − close) × qty (naive overnight-only path).
_INTRADAY_FIELDS = {
    'overnight_quantity', 'day_buy_quantity', 'day_sell_quantity',
    'day_buy_value', 'day_sell_value',
}


def _compute_day_change_val(raw: pd.DataFrame, sel: pd.Index) -> pd.Series:
    """Decomposed intraday day_change_val for the rows indexed by `sel`.

    Vectorised pandas wrapper over `pnl_math.decomposed_intraday_pnl`
    (the scalar canonical formula). Both the polars expression in
    `broker_apis._enrich_positions` and this pandas path call into the
    same module so the formula can never drift between routes.

    See `backend/api/algo/pnl_math.py` for the formula definition +
    rationale. Naive fallback `(LTP − close) × quantity` is used when
    the intraday columns aren't all present (Dhan / Groww adapters).
    """
    _ltp = pd.to_numeric(raw.loc[sel, 'last_price'], errors='coerce').fillna(0)
    _cls = pd.to_numeric(raw.loc[sel, 'prev_close'], errors='coerce').fillna(0)
    if _INTRADAY_FIELDS.issubset(raw.columns):
        _oq = pd.to_numeric(raw.loc[sel, 'overnight_quantity'], errors='coerce').fillna(0)
        _bq = pd.to_numeric(raw.loc[sel, 'day_buy_quantity'],   errors='coerce').fillna(0)
        _sq = pd.to_numeric(raw.loc[sel, 'day_sell_quantity'],  errors='coerce').fillna(0)
        _bv = pd.to_numeric(raw.loc[sel, 'day_buy_value'],      errors='coerce').fillna(0)
        _sv = pd.to_numeric(raw.loc[sel, 'day_sell_value'],     errors='coerce').fillna(0)
        # decomposed_intraday_pnl(oq, ltp, cls, bq, bv, sv, sq) on Series — pandas
        # broadcasts each scalar op across the index, yielding the same Series shape.
        return decomposed_intraday_pnl(_oq, _ltp, _cls, _bq, _bv, _sv, _sq)
    _qty = pd.to_numeric(raw.loc[sel, 'quantity'], errors='coerce').fillna(0)
    return naive_day_pnl(_ltp, _cls, _qty)


def _backfill_prev_settlement_pnl(
    raw: pd.DataFrame,
    prev_pnl_map: dict[tuple[str, str], float],
    prev_pnl_kind_map: "dict[tuple[str, str], str] | None" = None,
    prev_pnl_qty_map: "dict[tuple[str, str], float] | None" = None,
) -> None:
    """Set `prev_settlement_pnl` (and `baseline_stale`) on each row from
    yesterday's daily_book total_pnl.

    No-ops when `raw` is empty. Rows with no matching key in `prev_pnl_map`
    (positions opened today) keep `prev_settlement_pnl = None` — the
    PositionRow default for that optional field.

    When `prev_pnl_kind_map` / `prev_pnl_qty_map` are supplied, routes the
    raw baseline through `pnl_math`-adjacent
    `positions_helpers._resolve_prev_settlement_pnl` — a holdings-kind
    baseline (the "holding sold into a CNC position" case) is only used
    when today's row is a genuine CNC sale from that holding, pro-rated by
    the actual sold quantity rather than the holding's full lifetime P&L
    (audit item #4). Omitting the two maps preserves the old unconditional
    behaviour (used by callers that haven't threaded the new maps through).

    `baseline_stale` (2026-11 Day P&L audit) — set via
    `pnl_math.is_baseline_gap(resolved, overnight_quantity)` for every row
    that has an `overnight_quantity` column: True when `prev_settlement_pnl`
    ends up None NOT because the position genuinely opened today, but
    because the broker reports a non-zero overnight carry-over with no
    daily_book baseline resolved for it — i.e. a snapshot-writer gap, not a
    confirmed base_pnl=0. Computed for every row regardless of whether its
    key is present in `prev_pnl_map`, which is why this function no longer
    early-returns when `prev_pnl_map` is empty (a totally empty map is
    exactly the case most likely to hide a systemic gap).
    """
    if raw.empty:
        return
    if 'prev_settlement_pnl' not in raw.columns:
        raw['prev_settlement_pnl'] = None
    if 'baseline_stale' not in raw.columns:
        raw['baseline_stale'] = False
    from backend.api.algo.pnl_math import is_baseline_gap
    from backend.api.routes.positions_helpers import _resolve_prev_settlement_pnl
    _pnl_map = prev_pnl_map or {}
    _kind_map = prev_pnl_kind_map or {}
    _qty_map = prev_pnl_qty_map or {}
    _has_product = 'product' in raw.columns
    _has_dsq = 'day_sell_quantity' in raw.columns
    _has_oq = 'overnight_quantity' in raw.columns
    for idx in raw.index:
        key = (str(raw.at[idx, 'account']), str(raw.at[idx, 'tradingsymbol']))
        resolved = None
        if key in _pnl_map:
            resolved = _resolve_prev_settlement_pnl(
                _pnl_map[key],
                _kind_map.get(key),
                _qty_map.get(key),
                product=raw.at[idx, 'product'] if _has_product else None,
                day_sell_qty=raw.at[idx, 'day_sell_quantity'] if _has_dsq else None,
            )
            raw.at[idx, 'prev_settlement_pnl'] = resolved
        if _has_oq:
            raw.at[idx, 'baseline_stale'] = is_baseline_gap(
                resolved, raw.at[idx, 'overnight_quantity']
            )


def _rebase_prev_settlement_pnl_from_decomposition(
    raw: pd.DataFrame, prev_pnl_kind_map: "dict | None" = None,
) -> int:
    """Replace `prev_settlement_pnl` with `pnl - decomposed_day_pnl` for a
    CARRIED row (overnight qty != 0) that has a resolved baseline, a real
    prior settlement price and the full intraday decomposition. Returns the
    number of rows rebased.

    Why (2026-12-16, live-confirmed): `daily_book.total_pnl` (Kite `pnl`,
    which INCLUDES that day's realised) becomes the next session's base, but
    Kite's next-day `pnl` restarts as `(ltp - FIFO cost of the carried lots)
    x qty` and drops the realised. `pnl - prev_settlement_pnl` is then off by
    exactly yesterday's realised amount (ZJ GOLDM26DEC128000PE: -6,295 vs the
    true -15,260). The decomposed ledger figure
    `oq x (ltp - pc) + (bq x ltp - bv) + (sv - sq x ltp)` depends only on the
    settlement price and today's fills, so the baseline is re-derived from it
    and every consumer of the baseline-diff SSOT (`baseDayPnlForPosition`,
    `_model_actual_day_pnl`) inherits the right Day P&L with no frontend
    change. Untouched: rows without the decomposition / `prev_close`
    (Dhan/Groww paths that don't ship it, or whose `overnight_quantity` is 0),
    gap rows (no baseline), and holdings-pro-rated baselines.
    """
    need = {'pnl', 'last_price', 'prev_close', 'prev_settlement_pnl', 'account', 'tradingsymbol'}
    if raw.empty or not need.issubset(raw.columns) or not _INTRADAY_FIELDS.issubset(raw.columns):
        return 0
    oq = pd.to_numeric(raw['overnight_quantity'], errors='coerce').fillna(0)
    pc = pd.to_numeric(raw['prev_close'], errors='coerce').fillna(0)
    ltp = pd.to_numeric(raw['last_price'], errors='coerce').fillna(0)
    psp = pd.to_numeric(raw['prev_settlement_pnl'], errors='coerce')
    mask = (oq != 0) & (pc > 0) & (ltp > 0) & psp.notna()
    kinds = prev_pnl_kind_map or {}
    if kinds:
        is_hold = pd.Series(
            [kinds.get((str(a), str(t))) == 'holdings'
             for a, t in zip(raw['account'], raw['tradingsymbol'])],
            index=raw.index,
        )
        mask &= ~is_hold
    if not mask.any():
        return 0
    sel = raw.index[mask]
    day = _compute_day_change_val(raw, sel)
    pnl = pd.to_numeric(raw.loc[sel, 'pnl'], errors='coerce')
    ok = pnl.notna() & day.notna()
    if not ok.any():
        return 0
    raw.loc[sel[ok.values], 'prev_settlement_pnl'] = (pnl - day)[ok]
    return int(ok.sum())


_NULLABLE_COLS: frozenset[str] = frozenset({'prev_settlement_pnl', 'lots', 'lot_size'})


def _dict_to_position_row(r: dict) -> "PositionRow":
    """Build a PositionRow from a polars `to_dicts()` record.

    Fields in _NULLABLE_COLS are allowed to stay None; all other None
    values are coerced to 0 to satisfy the non-optional Struct fields.
    """
    return PositionRow(**{k: (v if v is not None or k in _NULLABLE_COLS else 0) for k, v in r.items()})
