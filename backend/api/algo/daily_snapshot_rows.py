"""Pure row builders for the daily_book snapshot (holdings/positions/trades/funds payload shaping).

Extracted verbatim from backend/api/algo/daily_snapshot.py (no behaviour change);
the facade re-exports every name below.
"""

from typing import Optional
from sqlalchemy import text
from datetime import date
import json
from backend.shared.exchanges import FO_EXCHANGES


def _extract_snapshot_extras(r: dict, ltp_val: float | None,
                             settled: bool) -> dict:
    """Extract OHLC + volume + OI + day-change fields from a broker row
    into a stable, JSONB-serialisable dict. Attached to `payload_json` as
    a nested `snapshot_extras` block. Consumers (positions.py / holdings.py
    close-override, movers page, sparkline cache readers) read from this
    block when `daily_book.payload_json` is available.

    Fields:
      • open, high, low        — day OHLC (`ohlc` sub-dict on Kite payload)
      • close_settled          — Kite adjusted close (weighted avg last 30 min)
      • prev_close             — prior session close (used by frontend
                                 delta-to-prev display)
      • volume                 — day volume (int)
      • oi                     — open interest (F&O; None on equity)
      • day_change_val         — Kite `day_change` (rupees delta)
      • day_change_pct         — Kite `day_change_percentage`
      • ltp                    — last traded price (mirrored here for
                                 downstream readers that only load the
                                 payload without walking to `daily_book.ltp`)
      • settled                — True when produced by close_settled path;
                                 False for close (or unsettled) capture.

    None-safe — every field is optional. A row builder that doesn't have
    a value just leaves it None. Downstream readers must tolerate absence.
    """
    ohlc = r.get("ohlc") or {}

    def _f(v):
        try:
            return float(v) if v is not None else None
        except Exception:
            return None

    return {
        "open":            _f(ohlc.get("open")),
        "high":            _f(ohlc.get("high")),
        "low":             _f(ohlc.get("low")),
        "close_settled":   _f(ohlc.get("close")) if settled else None,
        "prev_close":      _f(r.get("close_price") or r.get("prev_close")),
        "volume":          (int(r.get("volume")) if r.get("volume") is not None else None),
        "oi":              (int(r.get("oi"))     if r.get("oi")     is not None else None),
        "day_change_val":  _f(r.get("day_change")),
        "day_change_pct":  _f(r.get("day_change_percentage")),
        "ltp":             _f(ltp_val),
        "settled":         bool(settled),
    }

def fallback_ltp_source(r: dict, ltp_val: "float | None") -> "str | None":
    """'broker_close' when the stored ltp stands in for a missing last_price (#187)."""
    return "broker_close" if ltp_val is not None and not r.get("last_price") else None


def _row_payload_with_extras(r: dict, ltp_val: float | None,
                             settled: bool, ltp_source: "str | None" = None) -> str:
    """Build the `payload_json` string with an embedded `snapshot_extras`
    block. Returns a JSON-encoded str. Ensures broker's raw row is still
    the top-level object (backwards compatible with any existing reader
    that json-loads payload_json and expects Kite-shape keys)."""
    body = dict(r)
    try:
        body["snapshot_extras"] = _extract_snapshot_extras(r, ltp_val, settled)
        if ltp_source:      # `ltp` is not a traded price; price readers skip the row
            body["snapshot_extras"]["ltp_source"] = ltp_source
    except Exception:
        pass  # never let payload enrichment fail the snapshot
    return json.dumps(body, default=str)


def kite_seg_from_exchange(exchange: str) -> str:
    """Map an exchange string to the `daily_book.segment` vocabulary
    (equity / derivatives / commodity / currency), derived from the exchange
    registry. Unknown codes and MF fall back to "equity".

    NCO now resolves to "commodity" and BCD to "currency" (previously both
    fell through to "equity")."""
    from backend.shared.exchanges import EXCHANGES, segment_for_exchange

    code = (exchange or "").upper().strip()
    spec = EXCHANGES.get(code)
    if spec is None:
        return "equity"
    if segment_for_exchange(code) == "commodity":
        return "commodity"
    if spec.demotion_class == "cds_bcd":
        return "currency"
    if spec.is_fo:
        return "derivatives"
    return "equity"

def _is_zero_payload_row(row: dict, ltp: Optional[float], day_pnl: Optional[float], total_pnl: Optional[float]) -> bool:
    """Return True when a broker row looks like a bad/zeroed payload.

    The heuristic: the symbol has a real avg_cost (it exists in the portfolio)
    but the broker returned ltp=0, day_pnl=0, and total_pnl=0 all at once.
    This pattern only occurs on auth failures (invalid token) or upstream outages
    — never on a legitimately flat position. We skip such rows to avoid
    overwriting a previously-good snapshot with a zeroed-out one.
    """
    avg_cost = row.get("average_price")
    avg_cost_f = float(avg_cost) if avg_cost is not None else 0.0
    if avg_cost_f <= 0:
        return False  # no cost basis — could genuinely be zero
    ltp_f      = ltp      if ltp      is not None else 0.0
    day_pnl_f  = day_pnl  if day_pnl  is not None else 0.0
    total_pnl_f = total_pnl if total_pnl is not None else 0.0
    return ltp_f == 0.0 and day_pnl_f == 0.0 and total_pnl_f == 0.0

_INTRADAY_FIELDS = frozenset({
    "overnight_quantity", "day_buy_quantity", "day_sell_quantity",
    "day_buy_value", "day_sell_value",
})


def _snap_compute_day_pnl(r: dict, ltp_val: float, close_price, qty, multiplier: int = 1) -> Optional[float]:
    """Compute day P&L for one position row using decomposed formula when available.

    Uses decomposed_intraday_pnl when all intraday split fields are present
    (Kite / Dhan / Groww adapters); falls back to naive_day_pnl otherwise.
    Returns None when ltp_val is None or close_price is unavailable.

    ``multiplier`` — the Kite lot_size for MCX/NCO contracts. Kite ships
    overnight_quantity, day_buy_quantity, day_sell_quantity in LOTS while
    ltp/cls are per-unit prices and day_buy_value/day_sell_value are
    absolute ₹. Scaling the qty fields by multiplier converts them to
    contracts so the decomposed formula computes the correct ₹ P&L.
    For equity/NFO multiplier=1, so the formula is unchanged.
    """
    from backend.api.algo.pnl_math import decomposed_intraday_pnl, naive_day_pnl
    if ltp_val is None or close_price is None:
        return None
    cls = float(close_price)
    if cls <= 0.0:
        return None
    qty_f = float(qty)
    m = int(multiplier) if multiplier and int(multiplier) > 1 else 1
    if _INTRADAY_FIELDS.issubset(r.keys()):
        try:
            return float(decomposed_intraday_pnl(
                oq=float(r.get("overnight_quantity") or 0) * m,
                ltp=ltp_val,
                cls=cls,
                bq=float(r.get("day_buy_quantity")  or 0) * m,
                bv=float(r.get("day_buy_value")     or 0),
                sv=float(r.get("day_sell_value")    or 0),
                sq=float(r.get("day_sell_quantity") or 0) * m,
            ))
        except Exception:
            pass
    return float(naive_day_pnl(ltp_val, cls, qty_f * m))


def _snap_position_eod_vals(
    r: dict, mid_session: bool, qty, multiplier: int = 1,
    close_ref=None,
) -> tuple[Optional[float], Optional[float], Optional[float], bool]:
    """Return (ltp_val, day_pnl, total_pnl_v, skip) for one position row.

    `skip=True` when the bad-payload guard fires (all-zero fingerprint).
    ltp_val and day_pnl are None when mid-session to prevent partial-day
    values from polluting the EOD snapshot.

    ``multiplier`` — forwarded to ``_snap_compute_day_pnl`` so MCX/NCO
    overnight/buy/sell quantities (in lots) are scaled to contracts before
    the day P&L formula runs.

    ``close_ref`` — preferred prior-session close; falls back to
    ``r.get("close_price")`` when None (first-day / no prior daily_book row).
    """
    if mid_session:
        return None, None, None, False
    ltp_val = r.get("last_price")
    ltp_val = float(ltp_val) if ltp_val is not None else None
    effective_close = close_ref if close_ref is not None else (r.get("close_price") or r.get("prev_close"))
    # 2026-11-25 fix (live incident) — Kite's positions() for a contract
    # already purged from the instrument master (an expired option —
    # see CLAUDE.md's "Kite purges expired contracts" note) returns no
    # last_price at all, even though the position's own pnl is still
    # reported (confirmed live: GOLD26NOV option legs, last_price
    # missing, pnl populated, the morning after their own expiry).
    # Without a fallback, the EOD settlement write leaves `ltp=NULL`,
    # and the closed-hours `latest_batch` selector (`ltp IS NOT NULL
    # AND ltp > 0`) then skips this account's ENTIRE batch and serves
    # a stale PRIOR day's snapshot instead of today's. Same fallback
    # `_snap_holding_eod_vals` already has for the identical reason
    # (Dhan/some brokers returning last_price=0 on a non-trading day).
    if not ltp_val and effective_close:
        ltp_val = float(effective_close)
    day_pnl = _snap_compute_day_pnl(r, ltp_val, effective_close, qty, multiplier)
    # SSOT: current_total_profit(realised, unrealised) — NOT pnl + realised
    # (double-counts; Kite's raw `pnl` already equals realised + unrealised).
    # See backend/api/algo/pnl_math.py module docstring for the full
    # Day P&L / Exp P&L redesign rationale.
    #
    # This writes `daily_book.total_pnl` — TOMORROW's `base_pnl` for every
    # reader (_BASELINE_PNL_CTE_SQL). Every reader now applies
    # `resolve_realised_unrealised`'s pnl-fallback when `realised` AND
    # `unrealised` are both exactly 0 (not populated); the writer must
    # apply the SAME fallback at write time, or a row where both legs are
    # genuinely 0 but `pnl != 0` (harmless for Kite today — Kite rows
    # always have realised=0, unrealised=pnl — but real for Groww/future
    # brokers without a native split) gets written with base=0, causing
    # the entire `pnl` to show as the NEXT day's Day P&L (2026-09 Day P&L
    # audit round 3, item #5).
    from backend.api.algo.pnl_math import current_total_profit, resolve_realised_unrealised
    _unrealised = r.get("unrealised")
    _realised   = r.get("realised")
    if _unrealised is not None or _realised is not None:
        _resolved_r, _resolved_u = resolve_realised_unrealised(_realised, _unrealised, r.get("pnl"))
        total_pnl_v = current_total_profit(_resolved_r, _resolved_u)
    else:
        total_pnl_v = None
    skip = _is_zero_payload_row(r, ltp_val, day_pnl, total_pnl_v)
    return ltp_val, day_pnl, total_pnl_v, skip

def _closed_position_exit_ltp(
    r: dict, ltp_val: Optional[float], oq_raw: float, multiplier: int
) -> Optional[float]:
    """Return exit-price ltp for a closed position (qty=0).

    Derives VWAP from today's day trade data: sell side for longs/flat,
    buy side for shorts. Falls back to ltp_val when trade data is absent.
    """
    if ltp_val is None:
        return ltp_val
    if oq_raw >= 0:
        sell_qty = float(r.get("day_sell_quantity") or 0)
        sell_val = float(r.get("day_sell_value")    or 0)
        if sell_qty > 0 and sell_val > 0:
            return sell_val / (sell_qty * max(multiplier, 1))
    else:
        buy_qty = float(r.get("day_buy_quantity") or 0)
        buy_val = float(r.get("day_buy_value")    or 0)
        if buy_qty > 0 and buy_val > 0:
            return buy_val / (buy_qty * max(multiplier, 1))
    return ltp_val

def _position_previous_close(
    oq_raw: float, avg_px: float, qty_contracts: int,
    pos_close_ref: Optional[float], r: dict,
) -> Optional[float]:
    """Return previous_close for one position row.

    New position (oq=0, qty>0): no prior settlement — use avg_cost so
    day P&L = (ltp - entry_price) × qty from day 1.
    Overnight / closed: daily_book.ltp SSOT or broker close_price fallback.
    """
    if oq_raw == 0 and avg_px > 0 and qty_contracts != 0:
        return avg_px
    _cp = r.get("close_price") or r.get("prev_close")
    return pos_close_ref or (float(_cp) if _cp else None)


def _positions_load_lot_index() -> dict:
    """Return the kite _LOT_INDEX mapping or an empty dict on import failure."""
    try:
        from backend.brokers.adapters.kite import _LOT_INDEX as _kite_lot_index
        return _kite_lot_index
    except Exception:
        return {}

def _positions_qty_fields(
    r: dict, exchange: str, symbol: str, _kite_lot_index: dict,
) -> tuple[int, int, int, dict, int]:
    """Compute (qty_contracts, lots_val, lot_size_val, r_for_pnl, pnl_mult).

    MCX/NCO rows: Kite supplies qty in LOTS plus a multiplier field.
    NFO/CDS/BFO: Kite ships contracts; lot_size comes from _LOT_INDEX.
    Equity: qty_contracts == lots_val == qty_raw; lot_size = 1.

    Compute contracts, lots, lot_size uniformly:
      MCX/NCO (multiplier > 1): lots = qty_raw (from Kite in lots),
        contracts = lots × multiplier, lot_size = multiplier
      NFO/CDS/BFO (multiplier == 1, but has real lot_size in _LOT_INDEX):
        contracts = qty_raw (Kite ships contracts already),
        lot_size = from _LOT_INDEX, lots = contracts // lot_size. Not in the
        index = unknown: lots = lot_size = 0, never 1 (lots would equal qty).
      Equity: contracts = qty_raw, lots = qty_raw, lot_size = 1
    """
    qty_raw  = r.get("quantity") or 0
    raw_mult = r.get("multiplier")
    multiplier = int(float(raw_mult)) if raw_mult else 1
    if multiplier < 1:
        multiplier = 1

    if multiplier > 1:
        # MCX / NCO path — quantities from Kite are in lots; scale to contracts.
        qty_contracts = int(qty_raw) * multiplier
        lots_val      = int(qty_raw)
        lot_size_val  = multiplier
        # Build a scaled copy of r for day P&L computation — quantities
        # must be in contracts before decomposed_intraday_pnl runs.
        r_for_pnl = {**r,
            "overnight_quantity": float(r.get("overnight_quantity") or 0) * multiplier,
            "day_buy_quantity":   float(r.get("day_buy_quantity")   or 0) * multiplier,
            "day_sell_quantity":  float(r.get("day_sell_quantity")  or 0) * multiplier,
        }
        pnl_mult = 1  # already scaled in r_for_pnl
    else:
        # NFO / CDS / BFO / equity path
        qty_contracts = int(qty_raw)
        ls = _kite_lot_index.get((exchange, symbol), 0)
        if ls < 1:
            ls = 0 if exchange in FO_EXCHANGES else 1  # #72: 0 = unknown
        lot_size_val = ls
        lots_val     = qty_contracts // ls if ls else 0
        r_for_pnl    = r
        pnl_mult     = 1

    return qty_contracts, lots_val, lot_size_val, r_for_pnl, pnl_mult

def _positions_row_total_pnl(r: dict) -> Optional[float]:
    """Return current_total_profit(realised, unrealised) for one raw broker
    position row, or None when neither field is present.

    SSOT: backend.api.algo.pnl_math.current_total_profit. This is the value
    persisted to daily_book.total_pnl — the canonical "current total
    profit" that tomorrow's baseline-diff Day P&L formula subtracts
    base_pnl from. Must never be `pnl + realised` (double-counts).
    """
    from backend.api.algo.pnl_math import current_total_profit
    _unrealised = r.get("unrealised")
    _realised = r.get("realised")
    if _unrealised is None and _realised is None:
        return None
    return current_total_profit(_realised, _unrealised)


def _positions_build_row(
    r: dict, account: str, target_date: date, exchange: str, symbol: str,
    qty_contracts: int, lots_val: int, lot_size_val: int,
    ltp_val: Optional[float], day_pnl: Optional[float],
    oq_raw: float, avg_px: float, pos_close_ref: Optional[float],
    settled: bool, multiplier: int,
) -> dict:
    """Assemble the final daily_book row dict for one position.

    Closed positions (qty_contracts == 0) receive a VWAP-derived ltp from
    _closed_position_exit_ltp so the snapshot records the actual exit
    price, and an entry avg_cost/lots derived from the same row's own
    whole-life buy/sell fields via closed_position_entry_price /
    closed_position_entry_lots (pnl_math.py) — Kite zeroes both
    `average_price` and the lot count once net quantity hits zero, which
    is documented broker behaviour, not "no entry data exists" (2026-11-05
    live fix, operator: "lots, price, avg for positions closed are shown
    as zero. keep the correct values.").
    """
    from backend.api.algo.pnl_math import closed_position_entry_price, closed_position_entry_lots

    ltp_source = fallback_ltp_source(r, ltp_val)
    if qty_contracts == 0:
        traded = ltp_val
        ltp_val = _closed_position_exit_ltp(r, ltp_val, oq_raw, multiplier)
        if ltp_val != traded:
            ltp_source = "exit_vwap"
        avg_cost_val = closed_position_entry_price(r, avg_px or None, oq_raw, multiplier)
        entry_qty_raw = closed_position_entry_lots(r, oq_raw)
        if entry_qty_raw is not None:
            lots_val = (
                int(entry_qty_raw) if multiplier > 1
                else int(entry_qty_raw) // lot_size_val if lot_size_val else 0
            )
    else:
        avg_cost_val = float(r["average_price"]) if r.get("average_price") is not None else None

    previous_close_val = _position_previous_close(
        oq_raw, avg_px, qty_contracts, pos_close_ref, r
    )

    return {
        "date":           target_date,
        "account":        account,
        "segment":        kite_seg_from_exchange(exchange),
        "kind":           "positions",
        "symbol":         symbol,
        "exchange":       exchange,
        "qty":            qty_contracts,
        "lots":           lots_val,
        "lot_size":       lot_size_val,
        "avg_cost":       avg_cost_val,
        "ltp":            ltp_val,
        "day_pnl":        day_pnl,
        # SSOT: current_total_profit(realised, unrealised) — this value is
        # persisted to daily_book.total_pnl and becomes TOMORROW's base_pnl
        # for the baseline-diff Day P&L formula (pnl_math.py). Must NOT be
        # `pnl + realised` (double-counts for Kite, whose native `pnl`
        # field already equals realised + unrealised).
        "total_pnl":      _positions_row_total_pnl(r),
        "previous_close": previous_close_val,
        "payload_json":   _row_payload_with_extras(r, ltp_val, settled, ltp_source),
    }

def _trades_rows(account: str, target_date: date, raw: list[dict]) -> list[dict]:
    rows = []
    for r in raw:
        symbol = r.get("tradingsymbol", "")
        if not symbol:
            continue
        exchange = r.get("exchange", "NSE")
        _t_qty = int(r.get("filled_quantity") or r.get("quantity") or 0)
        rows.append({
            "date":         target_date,
            "account":      account,
            "segment":      kite_seg_from_exchange(exchange),
            "kind":         "trades",
            "symbol":       symbol,
            "exchange":     exchange,
            "qty":          _t_qty,
            "lots":         _t_qty,   # Trades: qty in contracts; lot annotation not critical
            "lot_size":     1,
            "avg_cost":     float(r["average_price"]) if r.get("average_price") is not None else None,
            "ltp":            None,
            "day_pnl":        None,
            "total_pnl":      None,
            "previous_close": None,
            "payload_json":   json.dumps(r, default=str),
        })
    return rows

def funds_symbol(segment: str) -> str:
    """Sentinel symbol of a funds row. daily_book is unique on (date, account,
    kind, symbol), so each segment needs its own; equity keeps `__seg__`."""
    return "__seg__" if segment == "equity" else f"__seg__{segment}"


async def drop_legacy_funds_row(session, row: dict) -> None:
    """Remove the pre-#187 row that held a non-equity segment under `__seg__`."""
    if row["segment"] == "equity":
        return
    await session.execute(text(
        "DELETE FROM daily_book WHERE date = :date AND account = :account "
        "AND kind = 'funds' AND symbol = '__seg__' AND segment = :segment"),
        {k: row[k] for k in ("date", "account", "segment")})


def _funds_rows(account: str, target_date: date, raw: list[dict]) -> list[dict]:
    """Per-segment funds snapshot rows. One row per (account, segment).
    Goes into daily_book with kind='funds', symbol=funds_symbol(segment),
    exchange = segment_label uppercased.

    The amount columns map to:
        qty       — utilised.debits (total cash spent today; integer ₹)
        avg_cost  — available.cash  (free cash, withdrawable)
        ltp       — available.opening_balance  (start-of-day cash)
        day_pnl   — utilised.realised_m2m  (today's realised P&L)
        total_pnl — net  (segment net worth)
    """
    rows = []
    for r in raw:
        seg_label = (r.get("segment_label") or "equity").lower()
        avail = r.get("available") or {}
        util  = r.get("utilised")  or {}
        _f_qty = int(float(util.get("debits") or 0))
        rows.append({
            "date":         target_date,
            "account":      account,
            "segment":      seg_label,
            "kind":         "funds",
            "symbol":       funds_symbol(seg_label),
            "exchange":     seg_label.upper(),
            "qty":          _f_qty,
            "lots":         _f_qty,   # Funds row: no lot concept; sentinel value
            "lot_size":     1,
            "avg_cost":     (float(avail.get("cash"))
                             if avail.get("cash") is not None else None),
            "ltp":          (float(avail.get("opening_balance"))
                             if avail.get("opening_balance") is not None else None),
            "day_pnl":      (float(util.get("realised_m2m"))
                             if util.get("realised_m2m") is not None else None),
            "total_pnl":      (float(r["net"])
                               if r.get("net") is not None else None),
            "previous_close": None,
            "payload_json":   json.dumps(r, default=str),
        })
    return rows
