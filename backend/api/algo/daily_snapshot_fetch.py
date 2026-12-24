"""Per-account broker fetch and market-data backfill helpers for the daily_book snapshot.

Extracted verbatim from backend/api/algo/daily_snapshot.py (no behaviour change);
the facade re-exports every name below.
"""

from typing import Any as _Any
from typing import Callable as _Callable
from datetime import date
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.daily_snapshot")


def _safe_fetch(label: str, fn: _Callable[..., _Any], *args: _Any, default: _Any = None,
                errors: "list | None" = None) -> _Any:
    """Call *fn* with *args*, log a warning and return *default* on any exception.

    Used for per-kind broker fetches in ``_fetch_account_data`` where a failure
    in one kind must not abort the others. The ``label`` is embedded in the
    warning message so the operator can grep by kind (e.g. "holdings", "trades").
    """
    try:
        return fn(*args)
    except Exception as e:
        logger.warning("Snapshot %s fetch failed: %s", label, e)
        if errors is not None:
            errors.append(f"{label} fetch failed: {e}")  # GAP-03
        return default if default is not None else []

def _backfill_build_df(rows: list[dict], qty_col: str):
    """Build a pandas DataFrame from *rows*, ensuring all columns that
    ``backfill_market_data`` inspects are present.  Returns ``(df, _bf)``
    where *_bf* is the broker patcher callable, or ``None`` on import error.
    """
    try:
        import pandas as _pd
        from backend.brokers.broker_apis import backfill_market_data as _bf
    except Exception:
        return None, None
    df = _pd.DataFrame(rows)
    if df.empty:
        return None, None
    for _col in ("last_price", "close_price", "tradingsymbol", "exchange"):
        if _col not in df.columns:
            df[_col] = 0 if _col in ("last_price", "close_price") else ""
    if qty_col == "quantity" and "opening_quantity" not in df.columns:
        df["opening_quantity"] = df["quantity"] if "quantity" in df.columns else 0
    return df, _bf

def _backfill_patch_prices(rows: list[dict], df, qty_col: str) -> int:
    """Write ``last_price`` / ``close_price`` from *df* back onto *rows*
    and recompute ``pnl`` / ``day_change`` for rows where the broker shipped
    zeros.  Returns the number of rows where ``last_price`` was patched.
    """
    patched = 0
    for i, r in enumerate(rows):
        patched += _snap_patch_single_price_row(r, df, i, qty_col)
    return patched

def _snap_patch_single_price_row(r: dict, df, i: int, qty_col: str) -> int:
    """Patch last_price/close_price on one dict from the df row at index i.
    Returns 1 if last_price was updated, 0 otherwise.
    """
    try:
        _new_ltp = float(df.iloc[i]["last_price"] or 0)
        _new_cls = float(df.iloc[i]["close_price"] or 0)
    except (KeyError, IndexError, ValueError, TypeError):
        return 0
    changed = 0
    _old_ltp = float(r.get("last_price") or 0)
    _old_cls = float(r.get("close_price") or 0)
    close_was_missing = _old_cls <= 0  # broker (e.g. Dhan) shipped close=0
    if _new_ltp > 0 and _new_ltp != _old_ltp:
        r["last_price"] = _new_ltp
        changed = 1
    if _new_cls > 0 and _new_cls != _old_cls:
        r["close_price"] = _new_cls
    _backfill_recompute_derived(r, qty_col, close_was_missing=close_was_missing)
    return changed

def _snap_safe_avg_qty(r: dict, qty_col: str) -> tuple[float, int]:
    """Return (avg_price, qty) from `r`, defaulting to 0 on parse error."""
    try:
        avg = float(r.get("average_price") or 0)
        qty = int(r.get(qty_col) or r.get("quantity") or r.get("opening_quantity") or 0)
        return avg, qty
    except (ValueError, TypeError):
        return 0.0, 0

def _backfill_recompute_derived(
    r: dict, qty_col: str, *, close_was_missing: bool = False
) -> None:
    """Recompute ``pnl`` / ``day_change`` on a single row after price patch.

    Fills in Groww-shape rows where the normaliser derived these from
    ``(ltp - close)`` when both were zero at snapshot time.  Mutates
    *r* in-place; does not affect the caller's ``patched`` count.

    ``close_was_missing`` must be True when the broker (e.g. Dhan)
    originally shipped ``close_price=0``.  In that case the broker's
    existing ``day_change`` equals ``ltp - 0 = ltp`` (e.g. 3952) which
    is wrong; we must recompute it now that we have the real close.
    """
    _avg, _qty = _snap_safe_avg_qty(r, qty_col)
    _cur_ltp = float(r.get("last_price") or 0)
    _cur_cls = float(r.get("close_price") or 0)
    if _cur_ltp > 0 and _avg > 0 and _qty and not r.get("pnl"):
        r["pnl"] = (_cur_ltp - _avg) * _qty
    # Recompute day_change when not set, OR when close was originally 0
    # (meaning broker's existing day_change = ltp - 0 = ltp, which is wrong).
    if _cur_ltp > 0 and _cur_cls > 0 and (not r.get("day_change") or close_was_missing):
        r["day_change"] = _cur_ltp - _cur_cls

def _backfill_market_data_dicts(rows: list[dict], *, qty_col: str = "opening_quantity") -> int:
    """Groww / Dhan often ship holdings + positions with `last_price=0`
    and `close_price=0` when their own market-data cache is cold. The
    live routes (`/api/holdings`, `/api/positions`) run
    `broker_apis.backfill_market_data(df)` after `pd.concat` so Kite
    quote() patches the missing fields before the P&L math runs.

    The snapshot writer used to skip that step, so Groww holdings +
    positions rows landed at the `_is_zero_payload_row` guard (avg_cost
    > 0 AND ltp=0 AND day_pnl=0 AND total_pnl=0 — a token-failure
    fingerprint) and were dropped from `daily_book`. Public
    `/performance` reads from the snapshot during closed hours and
    therefore lost the entire Groww breakdown (GR87DF row absent from
    Holdings grid + NAV grid).

    This helper mirrors `backfill_market_data` for a list-of-dicts
    payload. Builds a temporary pandas DataFrame, delegates to the
    canonical patcher (same PriceBroker.quote fan-out, same last-good
    fallback), then writes `last_price` + `close_price` back onto each
    dict by positional index. In-place mutation matches the live route
    convention.

    Returns the number of rows patched (informational; the caller
    doesn't need to react).
    """
    if not rows:
        return 0
    df, _bf = _backfill_build_df(rows, qty_col)
    if df is None:
        return 0
    try:
        _bf(df)
    except Exception as e:
        logger.debug(f"snapshot backfill_market_data failed: {e}")
        return 0
    return _backfill_patch_prices(rows, df, qty_col)


def _snap_fetch_funds(broker, account: str, out_funds: list) -> None:
    """Fetch per-segment margin balances and append rows to `out_funds`.

    Kite-shape: { equity: {available: {...}, utilised: {...}, net: X}, commodity: {...} }.
    Dhan / Groww broker adapters synthesise the same envelope.
    """
    try:
        m = broker.margins() or {}
        if isinstance(m, dict):
            for seg_key in ("equity", "commodity"):
                seg = m.get(seg_key)
                if isinstance(seg, dict):
                    out_funds.append({
                        "segment_label": seg_key,
                        "available":     (seg.get("available") or {}),
                        "utilised":      (seg.get("utilised")  or {}),
                        "net":           seg.get("net", 0),
                    })
    except Exception as e:
        logger.warning(f"Snapshot [{account}] margins fetch failed: {e}")


def _fetch_account_data(broker, account: str, target_date: date) -> dict:
    """
    Fetch holdings, positions, and (if target_date == today) trades for one
    account. Returns a dict with keys 'holdings', 'positions', 'trades', each
    being a list of raw row dicts.

    Takes a `Broker` adapter from the registry — broker-agnostic path,
    so a Groww/Dhan account snapshots the same way.

    Errors are caught per-kind; a failure in one kind does NOT abort the
    others.
    """
    from backend.shared.helpers.date_time_utils import timestamp_indian
    today_ist = timestamp_indian().date()
    is_today = (target_date == today_ist)

    out: dict = {
        "holdings": [], "positions": None, "trades": [], "funds": [],
        # True only when broker.positions() returned a real dict that
        # itself carries a 'net' key — i.e. a CONFIRMED response, not a
        # failure papered over by `or {}` / `.get(..., [])` defaults.
        # Gates `_write_confirmed_empty_marker` below (missing-vs-zero
        # convention, CLAUDE.md "Alert evaluation and latching" — a
        # coerced/defaulted empty must never be treated the same as a
        # broker-confirmed real empty).
        "positions_confirmed": False,
        # GAP-03: holdings/positions fetch failures, surfaced to the caller
        # (a swallowed failure must not look like a clean empty account).
        "fetch_errors": [],
    }

    out["holdings"] = _safe_fetch(f"[{account}] holdings", broker.holdings,
                                  errors=out["fetch_errors"]) or []

    try:
        raw_pos = broker.positions()
        if isinstance(raw_pos, dict) and "net" in raw_pos:
            # Real, well-shaped response — even an empty `net: []` here is a
            # CONFIRMED "the broker checked and there are genuinely zero
            # open positions today", not a fetch failure disguised as empty.
            out["positions"] = list(raw_pos.get("net") or [])
            out["positions_confirmed"] = True
        else:
            # `broker.positions()` returned None / {} / a dict without a
            # 'net' key — an ambiguous, non-confirming shape. Preserve the
            # historical `or {}` / `.get("net", [])` fallback behaviour
            # (an empty list) so every existing downstream consumer keeps
            # working unchanged, but leave `positions_confirmed=False` so
            # the confirmed-empty marker is NEVER written for this
            # ambiguous case — writing it here would assert "we checked
            # and there is genuinely nothing" for a response that never
            # actually confirmed that, reintroducing exactly the kind of
            # masked-failure-treated-as-empty bug this fix exists to close.
            raw_pos_dict = raw_pos if isinstance(raw_pos, dict) else {}
            out["positions"] = list(raw_pos_dict.get("net") or [])
    except Exception as e:
        logger.warning(f"Snapshot [{account}] positions fetch failed: {e}")
        out["fetch_errors"].append(f"[{account}] positions fetch failed: {e}")

    # Market-data backfill — critical for Groww + Dhan where holdings /
    # positions rows ship with `last_price=0` + `close_price=0` when
    # the broker's own market-data cache is cold. Without this, the
    # `_is_zero_payload_row` guard downstream drops every Groww row
    # (avg_cost > 0 AND ltp=0 AND pnl=0 = token-failure fingerprint),
    # which manifests operator-visibly as "Groww account breakdown
    # missing from public /performance page". Mirrors the live routes
    # (`/api/holdings`, `/api/positions`) which run the same backfill
    # right after `pd.concat`.
    try:
        n_h = _backfill_market_data_dicts(out["holdings"], qty_col="quantity")
        n_p = _backfill_market_data_dicts(out["positions"] or [], qty_col="quantity")
        if n_h or n_p:
            logger.info(
                f"Snapshot [{account}] backfilled market data — "
                f"holdings={n_h} positions={n_p} rows patched"
            )
    except Exception as e:
        logger.warning(f"Snapshot [{account}] backfill failed (non-fatal): {e}")

    if is_today:
        out["trades"] = _safe_fetch(f"[{account}] trades", broker.trades) or []
        _snap_fetch_funds(broker, account, out["funds"])
    else:
        logger.debug(f"Snapshot [{account}] skipping trades for past date {target_date}")

    return out
