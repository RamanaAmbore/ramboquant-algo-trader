"""Pending-open tagging helpers split out of positions.py (pure no-behaviour extraction; positions re-exports every name)."""

import pandas as pd


def _pending_open_mask(raw: pd.DataFrame, pending_exchanges: set) -> "pd.Series":
    """Boolean mask shared by `_pin_pending_open_rows` (numeric pin, this
    module) and `tag_position_rows_price_source` (ctx.position_rows
    price_source tag, background.py — Sprint 3 of the auto-close-short-
    option plan) — the ONE predicate for "this row is on a pending-open
    exchange with a resolved prev_close", so the two call sites can
    never disagree about which rows were actually numerically pinned.
    Returns an all-False Series (never raises) on missing columns or an
    empty frame."""
    if raw.empty or not pending_exchanges or 'exchange' not in raw.columns \
            or 'prev_close' not in raw.columns:
        return pd.Series(False, index=raw.index, dtype=bool)
    pc = pd.to_numeric(raw['prev_close'], errors='coerce').fillna(0)
    return raw['exchange'].astype(str).str.upper().isin(pending_exchanges) & (pc > 0)


def is_segment_preopen_estimate_window(exchange: str, now=None) -> bool:
    """True when *exchange* is in its equity-segment NSE pre-open window
    (09:00 until the session opens) on a day the segment really trades.

    GAP-31 (operator 2026-12-24, "best estimate or proxy with * as
    suffix"): inside this window a live ticker ltp that differs from
    prev_close is shown as a best-estimate price (flagged
    ``price_estimated``) instead of being pinned to prev_close. Narrower
    than `is_segment_pending_open` on purpose: the 08:00-09:00 MCX gap
    that caused the 2026-10-22 phantom-P&L incident stays pinned, and a
    holiday (segment never opens today) stays pinned. Fail-closed (False
    -> keep the pin) on any error.
    """
    try:
        from datetime import time as _dtime
        from backend.shared.helpers.market_times import NSE_PREOPEN
        from backend.api.helpers.snapshot_gate import (
            is_segment_pending_open, _segment_today_open_time,
        )
        from backend.shared.exchanges import segment_for_exchange
        from backend.api.helpers.segment_cfg import segment_cfg_for_exchange
        from backend.shared.helpers.date_time_utils import timestamp_indian
        if now is None:
            now = timestamp_indian()
        exch_upper = (exchange or "").upper()
        if segment_for_exchange(exch_upper) != "equity":
            return False
        if now.time() < NSE_PREOPEN:
            return False
        if not is_segment_pending_open(exch_upper, now):
            return False
        seg_cfg = segment_cfg_for_exchange(exch_upper)
        open_t = _segment_today_open_time(seg_cfg, now) if seg_cfg is not None else None
        return open_t is not None and open_t != _dtime.max
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"is_segment_preopen_estimate_window({exchange!r}) failed: {exc}")
        return False


def _preopen_estimate_mask(raw: pd.DataFrame, base_mask: "pd.Series", now=None) -> "pd.Series":
    """GAP-31: subset of *base_mask* (pending-open rows with a resolved
    prev_close) that sit in the NSE pre-open estimate window AND carry a
    live ``last_price`` that differs from ``prev_close``. These rows keep
    the live price as a best estimate (``price_estimated=True``) instead
    of being pinned. Never raises; all-False when nothing qualifies."""
    none = pd.Series(False, index=raw.index, dtype=bool)
    if raw.empty or not base_mask.any() or 'last_price' not in raw.columns:
        return none
    if now is None:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        now = timestamp_indian()
    ltp = pd.to_numeric(raw['last_price'], errors='coerce').fillna(0)
    pc = pd.to_numeric(raw['prev_close'], errors='coerce').fillna(0)
    in_window = raw['exchange'].astype(str).str.upper().map(
        lambda e: is_segment_preopen_estimate_window(e, now)).astype(bool)
    return base_mask & in_window & (ltp > 0) & ((ltp - pc).abs() > 1e-9)


def _split_preopen_estimates(raw: pd.DataFrame, mask: "pd.Series", now=None) -> "pd.Series":
    """Flag the GAP-31 estimate rows (``price_estimated`` column, False
    default) and return *mask* minus them, i.e. the rows still to be pinned."""
    est = _preopen_estimate_mask(raw, mask, now)
    if est.any():
        if 'price_estimated' not in raw.columns:
            raw['price_estimated'] = False
        raw.loc[est, 'price_estimated'] = True
    return mask & ~est


def _keep_estimated_price(r, _msc, pc: float):
    """Tag-pass helper: a flagged estimate row keeps its live price; None otherwise."""
    if not getattr(r, "price_estimated", False):
        return None
    return _msc.structs.replace(
        r, price_source="pending_open", is_animating=False,
        current_price=float(getattr(r, "last_price", 0.0) or pc))


def _tag_expiry_frozen_estimates(rows: list, frozen_keys: set) -> list:
    """GAP-30: an expiry-frozen row serves the last snapshot, not the
    exchange's final settlement price (never fetched) -> price_estimated."""
    if not frozen_keys:
        return rows
    import msgspec as _msc
    return [
        _msc.structs.replace(r, price_estimated=True)
        if (r.account, r.tradingsymbol) in frozen_keys else r
        for r in rows
    ]


def _apply_pending_open_tag(rows: list) -> list:
    """Final post-overlay pass (Item 1, 2026-10-22): re-tag any row whose
    exchange segment has not genuinely opened yet as
    ``price_source='pending_open'``, ``is_animating=False`` — overriding
    `_overlay_snapshot_for_closed_exchanges`'s "live" tag for broad-window
    -open rows. Numeric fields (last_price/current_price/pnl/day_change*)
    were already pinned upstream in `_pin_pending_open_rows`; this step
    only corrects the two tag fields the overlay sets independently of
    that pin.
    """
    if not rows:
        return rows
    import msgspec as _msc
    from backend.api.helpers.snapshot_gate import is_segment_pending_open
    from backend.shared.helpers.date_time_utils import timestamp_indian
    now = timestamp_indian()
    cache: dict = {}

    def _pending(exch: str) -> bool:
        e = (exch or "").upper()
        if e not in cache:
            cache[e] = is_segment_pending_open(e, now)
        return cache[e]

    out = []
    for r in rows:
        pc = getattr(r, "prev_close", 0.0) or 0.0
        if pc > 0 and _pending(getattr(r, "exchange", "")):
            _kept = _keep_estimated_price(r, _msc, pc)  # GAP-31
            if _kept is not None:
                out.append(_kept)
                continue
            out.append(_msc.structs.replace(
                r, price_source="pending_open", is_animating=False,
                current_price=float(pc),
            ))
        else:
            out.append(r)
    return out


def _apply_pending_open_tag_holdings(rows: list) -> list:
    """Final post-overlay pass (Item 1, 2026-10-22): re-tag any holding row
    whose exchange segment has not genuinely opened yet as
    ``price_source='pending_open'``, ``is_animating=False`` — mirrors
    `positions.py:_apply_pending_open_tag`. Numeric fields were already
    pinned upstream in `_pin_pending_open_holdings`.
    """
    if not rows:
        return rows
    import msgspec as _msc
    from backend.api.helpers.snapshot_gate import is_segment_pending_open
    from backend.shared.helpers.date_time_utils import timestamp_indian
    now = timestamp_indian()
    cache: dict = {}

    def _pending(exch: str) -> bool:
        e = (exch or "").upper()
        if e not in cache:
            cache[e] = is_segment_pending_open(e, now)
        return cache[e]

    out = []
    for r in rows:
        pc = getattr(r, "prev_close", 0.0) or 0.0
        if pc > 0 and _pending(getattr(r, "exchange", "")):
            from backend.api.routes.positions_pending_open import _keep_estimated_price
            _kept = _keep_estimated_price(r, _msc, pc)  # GAP-31
            if _kept is not None:
                out.append(_kept)
                continue
            out.append(_msc.structs.replace(
                r, price_source="pending_open", is_animating=False,
                current_price=float(pc),
            ))
        else:
            out.append(r)
    return out


def tag_position_rows_price_source(
    position_rows: "list[dict]", raw: "pd.DataFrame", pending_exchanges: set,
) -> None:
    """In-place: stamp `price_source` on each dict in *position_rows* — a
    PLAIN `list[dict]` (e.g. `ctx.position_rows`, built via
    `raw.to_dict('records')`), NOT a msgspec `PositionRow` (which has its
    own tagging path via `_apply_pending_open_tag` / the closed-exchange
    overlay — this function is never applied to that path and must not
    be).

    Sprint 3 fix (auto-close-short-option plan) — closes the gap in
    `metric_gain_from_entry_pct`/`metric_short_option_gain_from_entry_
    pct`'s own degraded-`price_source` guard: the background agent-engine
    cycle (`background.py:_perf_run_agent_engine`) builds `ctx.
    position_rows` straight from the raw broker DataFrame, which never
    carries a `price_source` column at all — only the `/api/positions`
    HTTP response layer tags one. Without this, a pending-open or
    already-flat/settled row was silently evaluated by those metrics at
    a pinned/frozen price with no signal that it was degraded.

    Two cases, in priority order (matching `_process_overlay_row`'s own
    precedence — a flat row is "settled" regardless of exchange state,
    checked FIRST):
      1. `quantity == 0` (flat) -> `'snapshot_settled'`, same predicate as
         `_row_is_settled_flat`.
      2. Else, a row selected by `_pending_open_mask` (same predicate
         `_pin_pending_open_rows` numerically pins) -> `'pending_open'`.

    Deliberately scoped NO FURTHER than this: the third degraded tag,
    `'snapshot_unsettled'`, is produced by `_overlay_snapshot_for_closed_
    exchanges`'s daily_book-backed lookup, which has no equivalent call
    anywhere in the background cycle — reproducing it here would mean
    duplicating that whole async DB-snapshot pipeline inside the
    hot agent-engine tick, a materially larger change than "stamp a tag
    onto rows already in hand". A non-flat position on a currently
    CLOSED (not merely pending-open) exchange is therefore left
    untouched by this function (no `price_source` key at all, read as
    "live" by both metrics' own convention for an absent key) — a known,
    deliberate limitation, not a silent gap.

    `position_rows` and `raw` MUST align 1:1 by row order (true for any
    caller using `raw.to_dict('records')` with no intervening reindex/
    filter — exactly how `_perf_run_agent_engine` builds `position_rows`
    today).
    """
    if not position_rows or raw is None or raw.empty:
        return
    pending_mask = _pending_open_mask(raw, pending_exchanges)
    pending_list = pending_mask.tolist()
    n = min(len(position_rows), len(pending_list))
    for i in range(n):
        row = position_rows[i]
        try:
            qty = float(row.get('quantity', 0) or 0)
        except (TypeError, ValueError):
            qty = 0.0
        if qty == 0:
            row['price_source'] = 'snapshot_settled'
        elif pending_list[i]:
            row['price_source'] = 'pending_open'
