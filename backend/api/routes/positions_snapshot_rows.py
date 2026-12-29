"""Snapshot / payload-row helpers split out of positions_helpers.py
(pure no-behaviour extraction; positions_helpers re-exports every name).

Holds the previous-close / settlement-pnl resolvers, daily_book payload
parsers and the snapshot-row builders (_positions_snapshot seams)."""

from __future__ import annotations

import json as _json

from backend.api.algo.pnl_math import decomposed_intraday_pnl
from backend.api.schemas import PositionRow
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Shared previous-close resolution helpers (used by both holdings and positions)
# ---------------------------------------------------------------------------

def _resolve_previous_close(
    pc_f: float,
    ltp_f: float,
    backup_f: float,
    prev_ltp_f: "float | None" = None,
) -> float:
    """Return a corrected prev_close, falling back when NULL or ≈ ltp.

    When `pc_f` is zero/missing or equal to `ltp_f` within 0.01 (rolling-shift
    corruption where prev_close was overwritten by the current LTP), try
    `backup_f` first, then `prev_ltp_f` (prior snapshot batch LTP). Returns
    the original `pc_f` when no correction is needed.
    """
    if pc_f <= 0 or (ltp_f > 0 and abs(pc_f - ltp_f) < 0.01):
        if backup_f > 0 and abs(backup_f - ltp_f) >= 0.01:
            return backup_f
        if prev_ltp_f is not None and prev_ltp_f > 0:
            return prev_ltp_f
    return pc_f


def _resolve_prev_settlement_pnl(
    raw_value: "float | None",
    kind: "str | None",
    hold_qty: "float | None",
    *,
    product: "str | None",
    day_sell_qty: "float | None",
) -> "float | None":
    """Gate/pro-rate a batch-anchored baseline before it's used as
    `prev_settlement_pnl` (audit item #4 — "holdings phantom baseline").

    `_BASELINE_PNL_CTE_SQL`'s `pnl_final` picks a 'positions'-kind row over
    a 'holdings'-kind row for the same (account, symbol) when both exist —
    but when ONLY a holdings row exists (no positions-kind row in
    yesterday's batch), that holding's `total_pnl` is the LIFETIME
    unrealised gain on the WHOLE holding, not a valid baseline for an
    unrelated same-symbol positions row today (a fresh MIS trade, or a CNC
    top-up) — using it verbatim can be off by lakhs.

    A holdings-kind baseline is legitimate ONLY for the documented
    "holding sold into a CNC position" case (CLAUDE.md "Holdings sold →
    P&L splits"): today's row must be a CNC sale that actually drew down
    (some of) that holding. In that case the baseline is pro-rated by the
    fraction of the holding actually sold — `hold_total_pnl × min(sold,
    hold_qty) / hold_qty` — which reduces to
    `(prev_close − avg) × sold_qty`, matching the documented "sold portion
    day P&L" formula, rather than subtracting the FULL holding's lifetime
    gain from today's (much smaller) sold-quantity P&L.

    A 'positions'-kind baseline (or no kind info at all — older callers
    that haven't threaded kind/qty through) passes through unchanged.

    Returns None (no baseline — base_pnl defaults to 0 downstream) when a
    holdings-kind baseline doesn't meet the CNC-sale gate.
    """
    if raw_value is None:
        return None
    if kind != "holdings":
        return float(raw_value)
    try:
        _hold_qty = float(hold_qty) if hold_qty is not None else 0.0
    except (TypeError, ValueError):
        _hold_qty = 0.0
    try:
        _sold = float(day_sell_qty) if day_sell_qty is not None else 0.0
    except (TypeError, ValueError):
        _sold = 0.0
    if str(product or "").upper() != "CNC" or _hold_qty <= 0 or _sold <= 0:
        return None
    _ratio = min(_sold, _hold_qty) / _hold_qty
    return float(raw_value) * _ratio


def _parse_overnight_qty(payload_json, fallback_qty: float) -> float:
    """Return overnight_quantity from payload_json, falling back to fallback_qty."""
    try:
        pj = _json.loads(payload_json) if isinstance(payload_json, str) else payload_json
        pj = pj if isinstance(pj, dict) else {}
    except (_json.JSONDecodeError, ValueError, TypeError):
        pj = {}
    oq_raw = pj.get("overnight_quantity")
    return float(oq_raw) if oq_raw is not None else float(fallback_qty)


def _payload_qty_unit_factor(exchange, qty, payload_json, lot_size) -> float:
    """Contracts-per-unit factor for the quantity fields embedded in `payload_json`.

    `daily_book.qty` is stored in CONTRACTS but the raw broker row kept in
    `payload_json` is verbatim, and Kite ships MCX quantities (`quantity`,
    `overnight_quantity`, `day_buy_quantity`...) in LOTS. Using the payload's
    `overnight_quantity` against contract-denominated `avg`/`total_pnl` made the
    post-close Day P&L of every MCX row ~lot_size times too small on the
    price-move term (GOLD27FEBFUT -200: -171,496 instead of +254,600; 2026-12-18
    MCX close, firm Day P&L swung ~7.3L negative).

    Only commodity exchanges are scaled. A payload `multiplier` above 1 is the
    unit, the writer's own rule (`_positions_qty_fields`): `qty` can be newer
    than the preserved payload, so their ratio is not a unit. Without one, the
    ratio `|qty| / |payload quantity|` (whole, >= 2) or, for a zero payload
    quantity, the stored `lot_size` is used; ambiguous returns 1.0.
    """
    from backend.shared.exchanges import is_commodity_exchange
    if not is_commodity_exchange(exchange):
        return 1.0
    mult = _parse_payload_num(payload_json, "multiplier")
    if mult and mult > 1:
        return float(mult)
    pq = _parse_payload_num(payload_json, "quantity")
    if pq:
        ratio = abs(float(qty or 0)) / abs(pq)
        if ratio >= 2 and abs(ratio - round(ratio)) < 1e-6:
            return float(round(ratio))
        return 1.0
    try:
        ls = float(lot_size) if lot_size is not None else 0.0
    except (TypeError, ValueError):
        ls = 0.0
    return ls if ls > 1 else 1.0


def _parse_payload_num(payload_json, key: str) -> "float | None":
    """Return a top-level numeric field from payload_json, or None when
    absent/unparseable. `payload_json` embeds the broker's raw row dict
    verbatim at the top level (see daily_snapshot.py's
    `_row_payload_with_extras`), so day_sell_quantity / etc. are readable
    directly without going through the `snapshot_extras` sub-dict."""
    try:
        pj = _json.loads(payload_json) if isinstance(payload_json, str) else payload_json
        pj = pj if isinstance(pj, dict) else {}
    except (_json.JSONDecodeError, ValueError, TypeError):
        return None
    raw = pj.get(key)
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _compute_snapshot_day_pnl(
    actual_pc: "float | None",
    total_pnl: float,
    avg: float,
    oq: float,
    day_pnl_raw,
) -> "float | None":
    """Compute day_pnl from the universal formula when prev_close is available.

    Formula: day_pnl = total_pnl - (prev_close - avg) * oq
      Overnight open (oq=qty):  (ltp-avg)*oq - (prev-avg)*oq = (ltp-prev)*oq ✓
      New today (oq=0):         total_pnl - 0 = realised ✓
      Closed overnight (oq>0):  realised - (prev-avg)*oq = (exit-prev)*oq ✓

    Falls back to `day_pnl_raw` when prev_close is unavailable.
    """
    if actual_pc and actual_pc > 0:
        return total_pnl - (actual_pc - avg) * oq
    return day_pnl_raw


# ---------------------------------------------------------------------------
# 1. Summary builder — SSOT (was copied verbatim in _positions_snapshot,
#    _build_paper_positions_response, and the mode=both merge in get_positions)
# ---------------------------------------------------------------------------

def _row_baseline_diff_day_pnl(row: PositionRow) -> float:
    """SSOT Day P&L for one PositionRow via
    pnl_math.baseline_diff_day_pnl_with_fallback.

    Prefers the `realised`/`unrealised` decomposition when populated (the
    live-fetch path, `_fetch()` in positions.py). Falls back to `row.pnl`
    as the "realised" leg with unrealised=0 when both are zero together —
    same trigger `pnl_math.resolve_realised_unrealised` uses everywhere
    else (polars summary builders, frontend `currentTotalProfit`), so this
    row-level path can never disagree with the vectorised ones on the same
    data.

    `row.baseline_stale` (2026-11 Day P&L audit; corrected in the 6D
    follow-up audit) short-circuits BEFORE the base_pnl=0 default is
    ever applied, so a daily_book snapshot-writer gap never contributes
    its full lifetime pnl to `build_summary_from_rows` /
    `build_symbol_summary_from_rows` (the account/symbol/TOTAL rollups)
    the way the un-guarded formula would (`current_total_profit - 0`).

    This no longer substitutes a hard 0.0 — that silently read a
    genuinely losing position as flat in the exact aggregate the
    critical-tier `loss-positions-total` agent reads (see
    `pnl_math.baseline_gap_day_pnl_substitute`'s own docstring). Uses
    the row's own lifetime `pnl` as a conservative substitute instead.
    """
    if getattr(row, "baseline_stale", False):
        from backend.api.algo.pnl_math import baseline_gap_day_pnl_substitute
        return baseline_gap_day_pnl_substitute(row.pnl)
    from backend.api.algo.pnl_math import baseline_diff_day_pnl_with_fallback
    _base = row.prev_settlement_pnl or 0.0
    return baseline_diff_day_pnl_with_fallback(row.realised, row.unrealised, row.pnl, _base)



# ---------------------------------------------------------------------------
# 2. Snapshot helpers  (_positions_snapshot seams)
# ---------------------------------------------------------------------------

def extract_snapshot_extras(payload_json: object) -> dict:
    """Return the ``snapshot_extras`` sub-dict from a daily_book payload_json
    column value (dict or JSON string).  Returns {} on any parse failure.
    """
    if not payload_json:
        return {}
    try:
        pj = payload_json if isinstance(payload_json, dict) else _json.loads(payload_json)
        if isinstance(pj, dict):
            extras = pj.get("snapshot_extras")
            if isinstance(extras, dict):
                return extras
    except Exception:
        pass
    return {}



def resolve_snapshot_day_pnl(
    day_pnl_col: object,
    day_pnl_f: float,
    extras: dict,
) -> float:
    """Return the effective day_pnl_f for a snapshot row.

    When the top-level ``day_pnl`` column is NULL (mid-session gate erased it),
    fall back to ``snapshot_extras.day_change_val``.  A legitimate 0.0 from the
    writer always wins over the extras fallback.
    """
    if day_pnl_col is None:
        raw = extras.get("day_change_val")
        if raw is not None:
            try:
                return float(raw)
            except (TypeError, ValueError):
                pass
    return day_pnl_f


def resolve_snapshot_day_pct(
    day_pnl_col: object,
    day_pnl_f: float,
    ltp_f: float,
    qty_i: int,
    inv_val: float,
    extras: dict,
    close_price_f: float | None = None,
) -> float:
    """Return the effective day_change_percentage for a snapshot row.

    Prefers ``snapshot_extras.day_change_pct`` when the column was NULL
    (same condition as ``resolve_snapshot_day_pnl``).  Falls back to
    computed value when extras don't have the key.

    ``close_price_f`` — the prior-session settlement price to use as the
    denominator for day-change percentage.  When provided and > 0, used
    instead of ``ltp_f`` so the denominator is the correct opening value
    (not today's LTP, which would understate the move).  Falls back to
    ``ltp_f`` when close_price_f is None or zero (same-day buys / cold-boot).
    """
    ex_pct = extras.get("day_change_pct") if day_pnl_col is None else None
    if ex_pct is not None:
        try:
            return float(ex_pct)
        except (TypeError, ValueError):
            pass
    # Use the prior-session close as denominator when available (prevents
    # understating the move when LTP has moved significantly from close).
    denom_price = (
        close_price_f
        if close_price_f is not None and close_price_f > 0
        else ltp_f
    )
    close_notional = abs(denom_price * qty_i)
    if close_notional:
        return day_pnl_f / close_notional * 100.0
    return day_pnl_f / inv_val * 100.0 if inv_val else 0.0


def build_snapshot_position_row(
    account: object,
    symbol: object,
    exchange: object,
    qty: object,
    avg_cost: object,
    ltp: object,
    day_pnl: object,
    total_pnl: object,
    extras: dict,
    *,
    previous_close: float | None = None,
    prev_settlement_pnl: float | None = None,
    product: str = "NRML",
    overnight_quantity: int | None = None,
) -> PositionRow:
    """Construct a PositionRow from raw daily_book snapshot columns.

    All financial calculations here mirror the writer logic in
    ``daily_snapshot.py`` so closed-hours readers are always consistent
    with what was persisted.

    ``previous_close`` — when provided and > 0, used as ``prev_close``
    (prior-session official settlement) on the returned PositionRow.
    Must be computed BEFORE resolve_snapshot_day_pct so the correct
    denominator (prior-session close × qty, not LTP × qty) is used.
    Without this, prev_close = LTP and baseDayPnlForPosition computes
    total_pnl - oq×(ltp-ltp) = total_pnl - 0, which collapses correctly
    only for new positions; for overnight positions the day-P&L becomes 0.

    ``prev_settlement_pnl`` — frozen yesterday's total_pnl from the
    most-recent daily_book snapshot captured before midnight IST. When set,
    day P&L = total_pnl − prev_settlement_pnl (authoritative). When None,
    the frontend falls back to reconstructing day P&L from price data.

    ``product`` — the Kite product type (NRML / MIS / CNC). Extracted from
    ``payload_json.get("product", "NRML")`` at the call site. Defaults to
    "NRML" so existing callers without payload_json access are unaffected.

    ``baseline_stale`` on the returned row (2026-11 Day P&L audit) is set
    via ``pnl_math.is_baseline_gap(prev_settlement_pnl, overnight_quantity)``
    — True only when ``prev_settlement_pnl`` is None AND the caller passed
    an explicit non-zero ``overnight_quantity`` (a broker-confirmed carry-
    over with no resolved daily_book baseline — a snapshot-writer gap, not
    a genuine new position). Deliberately uses the raw ``overnight_quantity``
    PARAMETER, not the ``oq_i`` fallback-to-``qty_i`` value computed below —
    callers that omit ``overnight_quantity`` (most existing tests) must get
    ``baseline_stale=False`` unconditionally, never a false positive from
    treating "no signal" as "fully carried over".
    """
    avg_cost_f  = float(avg_cost)  if avg_cost  is not None else 0.0
    ltp_f       = float(ltp)       if ltp       is not None else 0.0
    total_pnl_f = float(total_pnl) if total_pnl is not None else 0.0
    day_pnl_f   = float(day_pnl)   if day_pnl   is not None else 0.0
    qty_i       = int(qty)         if qty       is not None else 0

    day_pnl_f = resolve_snapshot_day_pnl(day_pnl, day_pnl_f, extras)

    inv_val = abs(avg_cost_f * qty_i)
    pnl_pct = (total_pnl_f / inv_val * 100.0) if inv_val else 0.0

    # prev_close: frozen prior-session settlement price (from daily_book.ltp).
    # Falls back to ltp_f when unavailable (same-day buys / cold-boot).
    prev_close_f = (
        float(previous_close)
        if previous_close is not None and float(previous_close) > 0
        else ltp_f
    )

    day_pct = resolve_snapshot_day_pct(
        day_pnl, day_pnl_f, ltp_f, qty_i, inv_val, extras,
        close_price_f=prev_close_f,
    )

    # overnight_quantity: use the value from payload_json when provided by the
    # caller (via build_row_from_snapshot_raw); fall back to qty_i so existing
    # call sites that don't pass overnight_quantity are unaffected.
    oq_i = int(overnight_quantity) if overnight_quantity is not None else qty_i

    # baseline_stale gap check deliberately uses the RAW overnight_quantity
    # parameter (0 when the caller passed none), not oq_i's fallback-to-
    # qty_i — see docstring above.
    from backend.api.algo.pnl_math import is_baseline_gap
    baseline_stale = is_baseline_gap(
        prev_settlement_pnl,
        overnight_quantity if overnight_quantity is not None else 0,
    )

    # realised/unrealised split — snapshot rows only persist the combined
    # `total_pnl` (daily_book has no separate columns for the two legs), so
    # reconstruct a real split rather than leaving both at the PositionRow
    # struct default of 0.0. A naive "unrealised=0, realised=total_pnl" would
    # double-count on any downstream consumer that separately re-adds an
    # open-leg EV term (e.g. Exp P&L's `ev + realised`) — so derive
    # unrealised from mark-to-market on the currently-held qty and let
    # realised absorb the remainder. For a flat (qty=0) row unrealised is
    # correctly 0 and the full total_pnl lands on realised, matching a
    # fully-closed position. Sum always equals total_pnl by construction,
    # so `resolve_realised_unrealised`'s "both zero -> fall back to pnl"
    # trigger only fires when total_pnl itself is exactly 0 (harmless: pnl
    # is also 0 in that case).
    unrealised_f = (
        (ltp_f - avg_cost_f) * qty_i
        if (ltp_f > 0 and avg_cost_f > 0)
        else 0.0
    )
    realised_f = total_pnl_f - unrealised_f

    return PositionRow(
        account=str(account),
        tradingsymbol=str(symbol),
        exchange=str(exchange or ""),
        product=product,
        quantity=qty_i,
        average_price=avg_cost_f,
        pnl=total_pnl_f,
        last_price=ltp_f,
        pnl_percentage=pnl_pct,
        realised=realised_f,
        unrealised=unrealised_f,
        day_change_val=day_pnl_f,
        day_change_percentage=day_pct,
        overnight_quantity=oq_i,
        last_price_stale=True,
        price_source="snapshot_settled",
        current_price=ltp_f,
        is_animating=False,
        prev_settlement_pnl=prev_settlement_pnl,
        prev_close=prev_close_f,
        baseline_stale=baseline_stale,
    )


def extract_snapshot_product(payload_json: object) -> str:
    """Return the Kite product type (NRML/MIS/CNC) from payload_json."""
    if not payload_json:
        return "NRML"
    try:
        pj = payload_json if isinstance(payload_json, dict) else _json.loads(payload_json)
        if isinstance(pj, dict):
            return pj.get("product", "NRML") or "NRML"
    except Exception:
        pass
    return "NRML"


def _snapshot_overnight_contracts(payload_json, effective_qty, exchange, row_lot_size) -> float:
    """overnight_quantity in CONTRACTS (payload value, scaled out of lots on MCX).

    Falls back to `effective_qty` for snapshots written before the field existed."""
    oq = _parse_overnight_qty(payload_json, effective_qty)
    if _parse_payload_num(payload_json, "overnight_quantity") is not None:
        oq *= _payload_qty_unit_factor(exchange, effective_qty, payload_json, row_lot_size)
    return oq


def _payload_day_trades(payload_json, qty, exchange, row_lot_size, symbol,
                        product, prev_settlement_kind, ltp, prev_close):
    """(oq, bq, bv, sv, sq) in contracts for the exact Day P&L (the row's `avg` is
    blended once traded). None, keeping the total-based formula, when: the payload
    lacks the split or it does not add up to `qty` (preserved from an earlier write
    than the qty column); a CNC sale of a holding (its carry is not in
    overnight_quantity); no ltp; or a carried quantity with no previous close."""
    if product == "CNC" or prev_settlement_kind == "holdings" or not ltp or float(ltp) <= 0:
        return None
    nums = [_parse_payload_num(payload_json, k) for k in (
        "overnight_quantity", "day_buy_quantity", "day_buy_value",
        "day_sell_value", "day_sell_quantity")]
    if any(n is None for n in nums):
        return None
    oq, bq, bv, sv, sq = nums
    if (bq and not bv) or (sq and not sv):
        return None
    f = _payload_qty_unit_factor(exchange, qty, payload_json, row_lot_size)
    oq, bq, sq = oq * f, bq * f, sq * f
    if abs(oq + bq - sq - float(qty or 0)) > 1e-6:
        logger.warning("[POSITIONS] %s: stored intraday split does not match qty", symbol)
        return None
    return None if oq and not prev_close else (oq, bq, bv, sv, sq)


def _should_rebase_snapshot_baseline(prev_pnl_val, payload_json, oq, prev_close,
                                     prev_settlement_kind, computed_day_pnl) -> bool:
    """True for a CARRIED row with a resolved baseline, a real prior close and the
    intraday decomposition (holdings-pro-rated baselines are left alone)."""
    return bool(
        prev_pnl_val is not None
        and _parse_payload_num(payload_json, "overnight_quantity") is not None
        and oq and prev_close and prev_close > 0
        and prev_settlement_kind != "holdings"
        and computed_day_pnl is not None
    )


def _positive_or(value, fallback):
    """`value` when it is a positive number, else `fallback`."""
    return value if value and float(value) > 0 else fallback


def build_row_from_snapshot_raw(raw_row: tuple) -> PositionRow:
    """Build a PositionRow from a 14+-column daily_book raw snapshot tuple.

    Column order: account, symbol, exchange, qty, avg_cost, ltp,
    day_pnl, total_pnl, payload_json, captured_at, prev_close (aliased
    as 'previous_close' in the SQL), prev_ltp, prev_settlement_pnl,
    prev_close_backup, [prev_settlement_kind, prev_settlement_qty, row_lot_size].

    The last two columns (indices 14/15) are optional — behind `len`
    guards so older 13/14-column fixtures (pre-audit-item-#4) still parse,
    just without the holdings-baseline gate/pro-ration applied (falls
    through to the old unconditional behaviour, since `kind=None` isn't
    `'holdings'`).

    Extracted from ``_positions_snapshot`` to reduce that function's CC.
    """
    # Pad the optional tail columns (kind, qty, lot_size, settle_ltp) with None.
    cols = tuple(raw_row) + (None,) * (18 - len(raw_row))
    (account, symbol, exchange, qty, avg_cost, ltp,
     day_pnl, total_pnl, payload_json, _captured_at, previous_close,
     prev_ltp, prev_settlement_pnl, previous_close_backup,
     prev_settlement_kind, prev_settlement_qty, row_lot_size, settle_ltp) = cols[:18]
    # Prior session's settlement LTP: the Day P&L reference (CLAUDE.md "Critical
    # math guards"). The stored prev_close is the broker's close, a fallback only.
    previous_close = _positive_or(settle_ltp, previous_close)

    extras = extract_snapshot_extras(payload_json)
    # daily_book.qty is already in CONTRACTS — _positions_qty_fields converted
    # lots × lot_size before the row was written.  No multiplier needed here.
    effective_qty = qty or 0

    # `previous_close` (daily_book.prev_close aliased in SQL) is the prior-session
    # settlement LTP frozen by COALESCE on the first daily UPSERT.
    # Read it directly: if it is absent or zero, there is no prior-session reference
    # available (cold-boot first day). The corruption guard (pc ≈ ltp) is no longer
    # applied — at session open ltp == prev_close is valid because no intraday
    # movement has occurred yet.
    _pc_raw = float(previous_close) if previous_close and float(previous_close) > 0 else 0.0
    actual_previous_close = float(_pc_raw) if _pc_raw and float(_pc_raw) > 0 else None
    _product = extract_snapshot_product(payload_json)
    prev_pnl_val = _resolve_prev_settlement_pnl(
        float(prev_settlement_pnl) if prev_settlement_pnl is not None else None,
        prev_settlement_kind,
        prev_settlement_qty,
        product=_product,
        day_sell_qty=_parse_payload_num(payload_json, "day_sell_quantity"),
    )
    # Universal day_pnl formula using overnight_quantity from payload_json.
    # Handles all position states (overnight open, new today, partial close,
    # fully closed intraday, fully closed overnight) when prev_close is known.
    # Formula: day_pnl = total_pnl - (prev_close - avg) * oq
    #   Overnight open (oq=qty):  (ltp-avg)*oq - (prev-avg)*oq = (ltp-prev)*oq ✓
    #   New today (oq=0):         (ltp-avg)*qty - 0 = (ltp-entry)*qty ✓
    #   Partial close (oq>qty>0): (ltp-avg)*rem + realised - (prev-avg)*oq ✓
    #   Closed intraday (oq=0):   realised - 0 = realised ✓
    #   Closed overnight (oq>0):  realised - (prev-avg)*oq = (exit-prev)*oq ✓
    _avg = float(avg_cost) if avg_cost else 0.0
    _total = float(total_pnl) if total_pnl is not None else 0.0
    # Snapshots written before this fix have no overnight_quantity field — fall
    # back to effective_qty (the old behavior: all held qty = overnight qty).
    _oq = _snapshot_overnight_contracts(payload_json, effective_qty, exchange, row_lot_size)

    computed_day_pnl = _compute_snapshot_day_pnl(actual_previous_close, _total, _avg, _oq, day_pnl)
    trades = _payload_day_trades(payload_json, effective_qty, exchange, row_lot_size, symbol,
                                 _product, prev_settlement_kind, ltp, actual_previous_close)
    if trades:
        computed_day_pnl = decomposed_intraday_pnl(
            trades[0], float(ltp), actual_previous_close or 0.0, *trades[1:])
    # 2026-12-16 cross-session fix: the stored baseline (yesterday's total_pnl)
    # includes yesterday's REALISED amount that Kite's next-day pnl no longer
    # carries, so `total - base` is off by exactly that amount. The universal
    # formula above is exact against the settlement price, so the baseline the
    # baseline-diff SSOT subtracts is re-derived from it (carried rows only;
    # holdings-pro-rated baselines and rows without a prior close untouched).
    if (trades and prev_pnl_val is not None) or _should_rebase_snapshot_baseline(
            prev_pnl_val, payload_json, _oq, actual_previous_close,
            prev_settlement_kind, computed_day_pnl):
        prev_pnl_val = _total - float(computed_day_pnl)

    row = build_snapshot_position_row(
        account, symbol, exchange, effective_qty, avg_cost, ltp,
        computed_day_pnl, total_pnl, extras,
        previous_close=actual_previous_close,
        prev_settlement_pnl=prev_pnl_val,
        product=_product,
        overnight_quantity=int(_oq),
    )
    # NAV's carried-futures term is the broker's own m2m (same basis as its cash).
    row.m2m = _parse_payload_num(payload_json, "m2m") if trades else None
    return row
