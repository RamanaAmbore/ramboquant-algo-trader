"""Paper-position ledger math and row P&L (#83, DRV-26). Paper mode only:
nothing here reads or writes a live broker row.

The fill accumulation moved here verbatim from ``paper.py`` (which re-exports
it). Two calls taken on the admin's behalf, both documented on the issue:

1. **Realised P&L of a partly closed paper leg is included, from the paper
   fills.** Live convention: ``average_price`` is the open side's average
   (buy average for a net long, sell average for a net short),
   ``realised = (sell_avg - buy_avg) x min(buy_qty, sell_qty)`` and
   ``pnl = realised + (ltp - average_price) x qty``. Before, the row carried a
   break-even average ``abs(net notional) / abs(net qty)`` with realised 0:
   the same total in the ordinary case, but the ``abs`` gave a wrong total
   once realised profit exceeded the remaining cost. A leg that was never
   reduced is unchanged (same average, realised 0, ``unrealised`` left 0).
2. **An unresolved ltp is UNMARKED, not priced at 0.** A paper row whose
   ``last_price`` is missing or <= 0 after the ticker patch is priced at the
   best estimate (the prior settlement ``prev_close``, else its own average)
   and flagged ``price_estimated`` (the "*" convention) and
   ``last_price_stale``; its Day P&L is 0. Before, it showed a false full
   loss ``(0 - avg) x qty`` and ``(0 - prev_close) x qty`` for the day.
"""
from __future__ import annotations

import pandas as pd

from backend.api.algo.pnl_math import naive_day_pnl
from backend.api.helpers.price_estimate import mark_estimated_frame
from backend.shared.exchanges import exch_or_default


def _paper_accumulate_one_row(g: dict, r, cutoff_ts=None) -> None:
    """Accumulate one FILLED AlgoOrder `r` into group dict `g`.

    When `cutoff_ts` is given, also accumulates a PARALLEL "as-of-cutoff"
    net_qty/notional (`prev_net_qty`/`prev_notional`) using only fills
    whose `filled_at` is strictly before `cutoff_ts` — the overnight Day
    P&L baseline `synthesize_paper_positions()` needs (see that
    function's docstring). `r.filled_at < cutoff_ts` is a tz-aware
    comparison (both sides carry tzinfo); a row with no `filled_at`
    (shouldn't happen for a genuinely FILLED row, but tolerated
    defensively) is treated as NOT before cutoff — i.e. as today's fill
    — rather than silently crediting an unknown-timestamp fill as
    overnight.
    """
    qty_filled = int(r.filled_quantity or r.quantity or 0)
    fill_px = float(r.fill_price or r.initial_price or 0.0)
    sign = 1 if str(r.transaction_type or "BUY").upper() == "BUY" else -1
    g["net_qty"]  += sign * qty_filled
    g["notional"] += sign * qty_filled * fill_px
    side = "buy" if sign > 0 else "sell"
    g[side + "_qty"] += qty_filled
    g[side + "_val"] += qty_filled * fill_px
    if not g["exchange"]:
        g["exchange"] = exch_or_default(r.exchange)
    if r.product:
        g["product"] = str(r.product)
    try:
        is_before_cutoff = (
            cutoff_ts is not None and r.filled_at is not None and r.filled_at < cutoff_ts
        )
    except TypeError:
        # filled_at isn't a comparable datetime (defensive — shouldn't
        # happen for a real FILLED row). Treat as NOT before cutoff
        # rather than raising, same fail-safe stance as a None filled_at.
        is_before_cutoff = False
    if is_before_cutoff:
        g["prev_net_qty"]  += sign * qty_filled
        g["prev_notional"] += sign * qty_filled * fill_px


def _paper_accumulate_groups(rows, cutoff_ts=None) -> dict:
    """Group FILLED AlgoOrder rows by (account, symbol), accumulating net qty + notional.

    BUY = +qty, SELL = -qty. Used by synthesize_paper_positions to compute
    the weighted-average fill price per net position. `cutoff_ts` (when
    given) also accumulates the as-of-cutoff `prev_net_qty`/`prev_notional`
    pair — see `_paper_accumulate_one_row()`'s docstring.
    """
    from collections import defaultdict
    groups: dict[tuple[str, str], dict] = defaultdict(lambda: {
        "net_qty": 0, "notional": 0.0, "exchange": "", "product": "NRML",
        "prev_net_qty": 0, "prev_notional": 0.0,
        "buy_qty": 0, "buy_val": 0.0, "sell_qty": 0, "sell_val": 0.0,
    })
    for r in rows:
        _paper_accumulate_one_row(groups[(str(r.account), str(r.symbol))], r, cutoff_ts)
    return groups


def paper_avg_and_realised(g: dict) -> tuple[float, float]:
    """``(average_price, realised)`` of one accumulated (account, symbol) group."""
    net_qty = g["net_qty"]
    closed = min(g.get("buy_qty", 0), g.get("sell_qty", 0))
    if not closed:
        abs_qty = abs(net_qty)
        return (abs(g["notional"]) / abs_qty if abs_qty else 0.0), 0.0
    buy_avg = g["buy_val"] / g["buy_qty"]
    sell_avg = g["sell_val"] / g["sell_qty"]
    return (buy_avg if net_qty > 0 else sell_avg), (sell_avg - buy_avg) * closed


def _num(raw: pd.DataFrame, col: str) -> pd.Series:
    if col not in raw.columns:
        return pd.Series(0.0, index=raw.index)
    return pd.to_numeric(raw[col], errors='coerce').fillna(0)


def _price_unmarked_rows(raw: pd.DataFrame) -> pd.Series:
    """Give rows with no ltp an estimated price; returns the unmarked mask."""
    unmarked = ~(_num(raw, 'last_price') > 0)
    if unmarked.any():
        cls = _num(raw, 'prev_close')
        proxy = cls.where(cls > 0, _num(raw, 'average_price'))
        raw['last_price'] = pd.to_numeric(raw['last_price'], errors='coerce').astype(float)
        raw.loc[unmarked, 'last_price'] = proxy[unmarked]
        mark_estimated_frame(raw, unmarked)
        if 'last_price_stale' not in raw.columns:
            raw['last_price_stale'] = False
        raw.loc[unmarked, 'last_price_stale'] = True
    return unmarked


def apply_paper_pnl(raw: pd.DataFrame) -> None:
    """In place: lifetime and day P&L columns of the paper frame."""
    unmarked = pd.Series(False, index=raw.index)
    if 'last_price' in raw.columns and 'average_price' in raw.columns:
        unmarked = _price_unmarked_rows(raw)
        _ltp = _num(raw, 'last_price')
        _avg = _num(raw, 'average_price')
        _qty = _num(raw, 'quantity')
        _unreal = (_ltp - _avg) * _qty
        _realised = _num(raw, 'realised')
        raw['pnl'] = _unreal + _realised
        if 'realised' in raw.columns:
            raw['unrealised'] = _unreal.where(_realised != 0, 0.0)
        raw['pnl_percentage'] = (
            raw['pnl'] / ((_avg * _qty).abs().replace(0, float('nan'))) * 100
        ).fillna(0)

    # Naive (LTP - close) x qty: paper rows carry no overnight/buy/sell
    # decomposition; the overnight baseline is `prev_settlement_pnl`.
    if 'last_price' in raw.columns and 'prev_close' in raw.columns:
        _ltp_s = _num(raw, 'last_price')
        _cls_s = _num(raw, 'prev_close')
        _qty_s = _num(raw, 'quantity')
        raw['day_change_val'] = naive_day_pnl(_ltp_s, _cls_s, _qty_s)
        raw['day_change'] = _ltp_s - _cls_s
        _prev_val = (_cls_s * _qty_s).abs()
        raw['day_change_percentage'] = (
            raw['day_change_val'] / _prev_val.replace(0, float('nan')) * 100
        ).fillna(0)
        if unmarked.any():
            raw.loc[unmarked, ['day_change_val', 'day_change', 'day_change_percentage']] = 0.0
