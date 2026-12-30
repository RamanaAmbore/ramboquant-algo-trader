"""Day P&L of a position row whose exchange is closed (#187).

Same settlement reference as holdings (`holdings_settlement`) and the same
decomposed formula as the live route. `prev_settlement_pnl` is rebased with the
row so that `pnl - prev_settlement_pnl` (what the summaries and the frontend
use) equals the row's `day_change_val`. Lifetime `pnl` stays the broker's.
"""
from __future__ import annotations

from backend.api.algo.pnl_math import decomposed_intraday_pnl


def _num(row, name: str) -> float:
    return float(getattr(row, name, 0) or 0)


def _day_and_base(r, ltp: float, ref: float) -> "tuple[float | None, float | None]":
    """(Day P&L, rebased baseline or None to keep the row's own)."""
    qty, pnl = _num(r, "quantity"), _num(r, "pnl")
    base = getattr(r, "prev_settlement_pnl", None)
    if getattr(r, "baseline_stale", False):
        return pnl, None                      # summaries count lifetime pnl
    oq, bq, sq = (_num(r, n) for n in
                  ("overnight_quantity", "day_buy_quantity", "day_sell_quantity"))
    split_ok = abs(oq + bq - sq - qty) < 1e-6
    cnc_sale = getattr(r, "product", "") == "CNC" and qty < 0   # holdings-sold rule
    # no split: the price move needs a carried baseline, else the row is new today
    if ref > 0 and not cnc_sale and (oq != 0 if split_ok else base is not None):
        day = (decomposed_intraday_pnl(oq, ltp, ref, bq, _num(r, "day_buy_value"),
                                       _num(r, "day_sell_value"), sq)
               if split_ok else (ltp - ref) * qty)
        return day, pnl - day
    if base is not None:
        return pnl - base, None
    return (pnl if pnl or (split_ok and oq == 0) else None), None   # opened today


def closed_day_fields(r, snap_ltp: float, snap_day_pnl, ref: float,
                      unowned: bool = False) -> dict:
    """Struct fields to replace on a closed-exchange position row. `unowned`: the
    batch is from an earlier session and `ref` is not from this account's own
    row (it may have bought in that session), so the stored Day P&L wins."""
    if unowned and snap_day_pnl is not None and not getattr(r, "baseline_stale", False):
        day, base = snap_day_pnl, _num(r, "pnl") - snap_day_pnl
    else:
        day, base = _day_and_base(r, snap_ltp, ref)
    qty = _num(r, "quantity")
    if day is None:
        day = snap_day_pnl or ((snap_ltp - ref) * qty if ref > 0 else None)
    if day is None:
        return {}
    prev_val = abs(ref * qty) if ref > 0 else 0.0
    out: dict = {"day_change_val": day,
                 "day_change_percentage": day / prev_val * 100.0 if prev_val else 0.0}
    if ref > 0:     # a row opened today keeps its own prev_close
        out["prev_close"] = ref
    if base is not None and hasattr(r, "prev_settlement_pnl"):
        out["prev_settlement_pnl"] = base
    return out
