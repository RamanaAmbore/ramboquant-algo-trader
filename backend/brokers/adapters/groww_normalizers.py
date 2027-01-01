"""Groww response normalisers and tolerant field coercers.

Extracted verbatim from ``groww.py`` (no behaviour change): holdings, positions,
margins, orders, quote, instrument, candle and market-status row translators into
the Kite-shape the rest of the codebase consumes. Pure functions only (no SDK
calls, no module state); ``groww.py`` re-exports every name so existing imports
and ``patch("backend.brokers.adapters.groww.X")`` call sites keep resolving.

Postback (order-status webhook) URL, set in the Groww developer dashboard:
  https://ramboq.com/api/orders/groww_postback?token=<secret>
`<secret>` is `groww_postback_token` in secrets.yaml (never commit the value).
Groww does not sign postbacks: with no token configured the endpoint accepts
any caller; setting `orders.postback_require_token` refuses that. Setup steps:
docs/guides/ADMIN_GUIDE.md, "Dhan and Groww postback tokens". Without a
delivered postback the order poll picks up fills (up to about 20 s later).
"""
from __future__ import annotations

from typing import Any

from backend.brokers.adapters import _adapter_common as _ac
from backend.brokers.adapters.groww_symbols import _GROWW_STATUS_TO_KITE


def _first(d: dict, *keys: str, default: Any = "") -> Any:
    """Return the first non-falsy value for `keys` from dict `d`, or `default`."""
    for k in keys:
        v = d.get(k)
        if v:
            return v
    return default


def _groww_status_row_for_code(data: dict, code: str) -> dict | None:
    """Build one status row for a segment code from a flat-dict response."""
    return _ac.flat_status_row(data, code, "segment")


def _extract_groww_status_rows(resp: Any, target_codes: tuple[str, ...]) -> list[dict] | None:
    """Coerce Groww's market-status response into a flat list of rows.

    Accepts the documented list envelope AND the flat-dict-by-segment
    alternate observed across SDK versions. Returns None when the shape
    is unparseable so the caller can fall through to the next probe."""
    if not isinstance(resp, dict):
        return None
    data = resp.get("data") or resp.get("payload") or resp
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict):
        return [row for code in target_codes
                if (row := _groww_status_row_for_code(data, code)) is not None]
    return None


def _groww_row_indicates_open(row: dict, target_codes: tuple[str, ...]) -> bool:
    """Return True when this row's segment matches AND its status
    reads as open (boolean True or one of the accepted strings)."""
    return _ac.status_row_indicates_open(
        row, target_codes, ("segment", "exchange"), ("status", "trading_status"))


def _groww_coerce_date(d: Any) -> str:
    """Coerce a date/datetime/string to Groww's expected 'YYYY-MM-DD HH:MM:SS' format."""
    if hasattr(d, "strftime"):
        return d.strftime("%Y-%m-%d %H:%M:%S")
    return str(d)


def _groww_hist_candle_row(row: Any) -> dict | None:
    """Convert a Groww OHLCV candle list/tuple to a Kite-shape dict.
    Returns None when the row is too short to be valid."""
    if not isinstance(row, (list, tuple)) or len(row) < 6:
        return None
    return {
        "date":   row[0],
        "open":   float(row[1] or 0),
        "high":   float(row[2] or 0),
        "low":    float(row[3] or 0),
        "close":  float(row[4] or 0),
        "volume": int(row[5] or 0),
    }


def _groww_instrument_row(r: dict) -> dict:
    """Map a single Groww instrument record to Kite-shape instrument dict."""
    return {
        "instrument_token": _first(r, "exchange_token", "instrument_token"),
        "tradingsymbol":    _first(r, "trading_symbol", "tradingsymbol"),
        "name":             r.get("name") or r.get("groww_symbol", ""),
        "exchange":         r.get("exchange") or "",
        "segment":          r.get("segment") or "",
        "instrument_type":  r.get("instrument_type") or "",
        "expiry":           r.get("expiry") or "",
        "strike":           float(r.get("strike", 0) or 0),
        "lot_size":         int(r.get("lot_size", 0) or 0),
        "tick_size":        float(r.get("tick_size", 0) or 0),
        "_raw":             r,
    }


def _groww_build_gtt_order_leg(r: dict, order_inner: dict) -> dict:
    """Build the single-leg orders list entry for a Groww GTT row."""
    return {
        "transaction_type": order_inner.get("transaction_type") or "SELL",
        "quantity":         int(r.get("quantity") or 0),
        "price":            float(order_inner.get("price") or 0),
        "order_type":       order_inner.get("order_type") or "LIMIT",
        "product":          r.get("product_type") or "NRML",
    }


def _groww_margin_available(data: dict) -> dict:
    """Build the `available` sub-dict from Groww margin data.

    Field names confirmed against a real Groww `get_available_margin_
    details()` response (prod raw-key log, GR87DF, 2026-09):
    ``['adhoc_margin', 'brokerage_and_charges', 'clear_cash',
    'collateral_available', 'collateral_used', 'commodity_margin_details',
    'equity_margin_details', 'fno_margin_details', 'net_margin_used']``.
    The PRE-fix mapping (`available_balance`, `cash`, `opening_balance`,
    `collateral`, `utilised`, `exposure_margin`, `realised_pnl`,
    `unrealised_pnl`, `option_premium`, `payout`, `span_margin`,
    `stock_collateral`) matched NONE of these real keys except
    `adhoc_margin` — every other field was permanently defaulting to
    0.0 on every real account, not just on a rare missing-field edge
    case. `clear_cash` is Groww's free/withdrawable cash balance — the
    best available proxy for both "cash" and "opening_balance" (Groww's
    endpoint does not expose a distinct start-of-day figure the way
    Dhan's `sodLimit` does). `collateral_available` is the clear
    counterpart to `collateral_used` (mapped in `_groww_margin_utilised`
    below as `stock_collateral`). The old guessed keys are kept as a
    secondary fallback in case a different Groww account type/SDK
    version ever ships that shape. `_gf_or_none` returns None (not a
    coerced 0.0) only when NONE of a field's candidate keys is present,
    so a genuinely missing value stays distinguishable from Groww
    reporting a real zero. `intraday_payin` has no confirmed Groww
    source field at all — honestly None rather than a fabricated 0.0.

    Semantic-mapping caveat (flagged, not fully broker-doc-verified):
    `clear_cash` as "net available margin for new trades" is a
    best-effort reading grounded in the confirmed real field NAMES, not
    a documented Groww API contract — the segment-broken-down detail
    dicts (`equity_margin_details` / `commodity_margin_details` /
    `fno_margin_details`) are not parsed (nested, unconfirmed inner
    shape) and may carry a more precise "available for new trades"
    figure than the flat `clear_cash` used here."""
    return {
        "adhoc_margin":    _gf_or_none(data, "adhoc_margin"),
        "cash":            _gf_or_none(data, "clear_cash", "available_balance", "cash"),
        "opening_balance": _gf_or_none(data, "clear_cash", "opening_balance"),
        "live_balance":    _gf_or_none(data, "clear_cash", "available_balance"),
        "collateral":      _gf_or_none(data, "collateral_available", "collateral"),
        "intraday_payin":  _gf_or_none(data, "intraday_payin"),
    }


def _groww_margin_utilised(data: dict) -> dict:
    """Build the `utilised` sub-dict from Groww margin data.

    Field names confirmed against a real Groww response (see
    `_groww_margin_available` docstring for the full raw-key list and
    the finding that the pre-fix guessed keys matched none of them).
    `net_margin_used` is the confirmed real field for total margin
    utilised (`debits`); `collateral_used` is the confirmed real field
    for `stock_collateral`. `exposure`, `m2m_realised`,
    `m2m_unrealised`, `option_premium`, `payout`, `span`,
    `holding_sales`, `turnover`, and `liquid_collateral` have no
    confirmed Groww source field on this endpoint at all (the old
    guessed keys — `exposure_margin`, `realised_pnl`, `unrealised_pnl`,
    `option_premium`, `payout`, `span_margin` — are kept as a secondary
    fallback in case a different account/SDK version ships them) —
    reported as None instead of a hardcoded 0.0 placeholder, honestly
    reflecting "not supported/not confirmed on this endpoint" rather
    than a fabricated value."""
    return {
        "debits":            _gf_or_none(data, "net_margin_used", "utilised"),
        "exposure":          _gf_or_none(data, "exposure_margin"),
        "m2m_realised":      _gf_or_none(data, "realised_pnl"),
        "m2m_unrealised":    _gf_or_none(data, "unrealised_pnl"),
        "option_premium":    _gf_or_none(data, "option_premium"),
        "payout":            _gf_or_none(data, "payout"),
        "span":              _gf_or_none(data, "span_margin"),
        "holding_sales":     None,
        "turnover":          None,
        "liquid_collateral": None,
        "stock_collateral":  _gf_or_none(data, "collateral_used", "stock_collateral"),
    }


def _groww_order_row(o: dict) -> dict:
    """Normalise one Groww order record to Kite-shape."""
    return {
        "order_id":           str(_first(o, "groww_order_id", "order_id")),
        "tradingsymbol":      _first(o, "trading_symbol", "tradingsymbol"),
        "exchange":           o.get("exchange") or "",
        "status":             _order_status(o),
        "transaction_type":   o.get("transaction_type") or "BUY",
        "order_type":         o.get("order_type") or "MARKET",
        "product":            o.get("product") or "NRML",
        "quantity":           _gi(o, "quantity"),
        "filled_quantity":    _gi(o, "filled_quantity"),
        "pending_quantity":   _gi(o, "remaining_quantity", "pending_quantity"),
        "price":              _gf(o, "price"),
        "trigger_price":      _gf(o, "trigger_price"),
        "average_price":      _gf(o, "average_price", "filled_avg_price"),
        "order_timestamp":    _first(o, "created_at", "order_timestamp"),
        "exchange_timestamp": o.get("exchange_time") or "",
        "status_message":     _first(o, "remark", "status_message"),
        "_raw":               o,
    }


def _gi(row: dict, *keys: str, default: int = 0) -> int:
    """Tolerant int coercion — tries each key in order, falls back to default.
    Equivalent to ``int(row.get(k1, row.get(k2, default)) or default)`` for
    any number of fallback keys. Eliminates repeated ``or 0`` guard patterns
    in per-field normalisation branches.
    """
    for k in keys:
        v = row.get(k)
        if v is not None:
            try:
                return int(v) or default
            except (TypeError, ValueError):
                pass
    return default


def _gf(row: dict, *keys: str, default: float = 0.0) -> float:
    """Tolerant float coercion — same as _gi but returns float."""
    for k in keys:
        v = row.get(k)
        if v is not None:
            try:
                result = float(v)
                return result if result else default
            except (TypeError, ValueError):
                pass
    return default


def _gf_native_or_none(row: dict, key: str) -> float | None:
    """Like `_gf` but with NO fallback key and NO default-on-absent —
    returns None when `key` is genuinely absent/null on the raw broker
    row, instead of collapsing to a default float.

    Used for fields where "present vs absent" is itself the signal a
    downstream consumer needs (e.g. `backend/brokers/broker_apis.py`'s
    `_positions_total_pnl_expr` trusts Groww's native `pnl` only when
    non-null, else falls back to `realised_pnl + unrealised_pnl`).
    `_gf(row, "pnl", "unrealised_pnl")` would silently fold the "absent"
    case into a float value, making that distinction unrecoverable by
    the time the row reaches broker_apis's `is_not_null()` check.
    """
    v = row.get(key)
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _gf_or_none(row: dict, *keys: str) -> float | None:
    """Like `_gf` but returns None (not a coerced default) when NONE of
    `keys` is present on `row` — a multi-key-fallback sibling of
    `_gf_native_or_none`. Unlike `_first`/`_gf` (which use truthiness,
    so a genuine 0 on an earlier key is skipped in favour of a later
    one), this checks `is not None` — a real 0 on the first present key
    is returned as-is, not treated as absent.

    Used for margins/funds fields where "genuinely missing from Groww's
    response" must stay distinguishable from "Groww reported a real
    0" — collapsing both to a default 0.0 made several accounts
    permanently show avail_margin=0.00 and fired false loss-margin-low
    alerts on nothing but an unmapped field. See `grammar.py`'s
    None-means-missing metric-resolver convention.
    """
    return _ac.first_float_or_none(*(row.get(k) for k in keys))


def _unwrap(resp: Any, key: str = "data") -> Any:
    """Most Groww responses look like {"status": "SUCCESS", "data": ...}.
    Unwrap the inner payload; return [] if it's not a list/dict we can
    iterate."""
    if isinstance(resp, dict):
        return resp.get(key, resp)
    return resp


def _iter_rows(payload: Any, *candidate_keys: str) -> list[dict]:
    """Tolerant row-iterator. Tries multiple field names since Groww
    nests the row list under different keys per endpoint
    (`holdings`, `positions`, `order_list`, etc.)."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for k in candidate_keys:
            v = payload.get(k)
            if isinstance(v, list):
                return v
    return []


def _holding_derive_pnl(h: dict, ltp: float, avg: float, qty: int) -> float:
    """Broker pnl when present, otherwise (ltp − avg) × qty."""
    pnl = _gf(h, "pnl")
    if not pnl and ltp > 0 and avg > 0 and qty:
        return (ltp - avg) * qty
    return pnl


def _holding_derive_day_change(h: dict, ltp: float, close: float) -> float:
    """Broker day_change when present, otherwise ltp − close."""
    day_change = _gf(h, "day_change")
    if not day_change and ltp > 0 and close > 0:
        return ltp - close
    return day_change


def _holding_derive_day_change_pct(h: dict, day_change: float, close: float) -> float:
    """Broker day_change_percentage when present, else derive from day_change/close."""
    pct = _gf(h, "day_change_percentage")
    if not pct and close > 0:
        return (day_change / close) * 100
    return pct


def _normalise_holdings(resp: Any) -> list[dict]:
    payload = _unwrap(resp)
    rows = _iter_rows(payload, "holdings")
    out: list[dict] = []
    for h in rows:
        qty    = _gi(h, "quantity")
        t1_qty = _gi(h, "t1_quantity")
        avg    = _gf(h, "average_price", "avg_price")
        ltp    = _gf(h, "last_price", "ltp")
        close  = _gf(h, "close_price", "previous_close")
        # opening_quantity is REQUIRED by the holdings API model — rows
        # missing it get dropped at serialisation, which is why a Groww
        # holding (HFCL / NATIONALUM …) would silently disappear from
        # /api/holdings even though the broker layer returned it.
        # Mirror Kite's convention: opening_quantity is the deliverable
        # count (qty minus any T1 not-yet-settled). Groww carries the
        # field under `quantity` for delivered, `t1_quantity` for in-flight.
        opening_qty = max(qty - t1_qty, 0)
        # Derive missing pnl / day_change from the values Groww does
        # send. Some Groww account shapes omit these and rely on the
        # consumer (e.g. our /performance UI) to compute them.
        #
        # Honest prev_close (slice P4): pre-fix `close = ltp` when
        # Groww omitted previous_close. That made day_change = 0 →
        # silently masked these rows from broker_apis.backfill_market_data
        # (which patches a real prior close via PriceBroker.quote()),
        # so the operator-facing Day P&L column read 0 (looks flat)
        # instead of waiting for the backfill (looks unknown). Now
        # we leave close=0 like Dhan does — backfill picks them up.
        pnl = _holding_derive_pnl(h, ltp, avg, qty)
        day_change = _holding_derive_day_change(h, ltp, close)
        day_change_pct = _holding_derive_day_change_pct(h, day_change, close)
        out.append({
            "tradingsymbol":   h.get("trading_symbol") or h.get("tradingsymbol") or "",
            "exchange":        h.get("exchange") or "NSE",
            "instrument_token": h.get("exchange_token") or h.get("instrument_token"),
            "isin":            h.get("isin"),
            "quantity":        qty,
            "opening_quantity": opening_qty,
            "t1_quantity":     t1_qty,
            "average_price":   avg,
            "last_price":      ltp,
            "prev_close":      close,
            "pnl":             pnl,
            "day_change":      day_change,
            "day_change_percentage": day_change_pct,
            "product":         h.get("product", "CNC"),
            "_raw":            h,
        })
    return out


def _position_day_buy_value(p: dict) -> float:
    """day_buy_value: prefer the direct field, fall back to price × qty."""
    direct = _gf(p, "day_buy_value")
    if direct:
        return direct
    return _gf(p, "day_buy_price") * _gi(p, "day_buy_quantity")


def _position_day_sell_value(p: dict) -> float:
    """day_sell_value: prefer the direct field, fall back to price × qty."""
    direct = _gf(p, "day_sell_value")
    if direct:
        return direct
    return _gf(p, "day_sell_price") * _gi(p, "day_sell_quantity")


def _normalise_positions(resp: Any) -> dict:
    payload = _unwrap(resp)
    rows = _iter_rows(payload, "positions")
    net: list[dict] = []
    day: list[dict] = []
    for p in rows:
        _ltp_g   = _gf(p, "last_price", "ltp")
        _close_g = _gf(p, "close_price", "previous_close")
        _qty_g   = _gi(p, "quantity")
        row = {
            "tradingsymbol":   p.get("trading_symbol") or p.get("tradingsymbol") or "",
            "exchange":        p.get("exchange") or "",
            "instrument_token": p.get("exchange_token") or p.get("instrument_token"),
            "product":         p.get("product", "NRML"),
            "quantity":        _qty_g,
            "overnight_quantity": _gi(p, "net_carry_forward_quantity", "overnight_quantity"),
            "day_buy_quantity":   _gi(p, "day_buy_quantity"),
            "day_sell_quantity":  _gi(p, "day_sell_quantity"),
            # Day-trade cash values — forwarded to the /admin/derivatives
            # Candidates panel where `splitClosedReopened` splits a
            # closed-and-reopened leg into two display rows. Derive from
            # price × qty when Groww doesn't return value directly.
            # ₹ cash to match Kite convention.
            "day_buy_value":      _position_day_buy_value(p),
            "day_sell_value":     _position_day_sell_value(p),
            # Hard-coded to 1 (mirrors Dhan adapter at brokers/dhan.py:1654).
            # Groww ships quantity + value fields in CONTRACTS across
            # all segments including MCX — no lot→contract conversion
            # needed. If Groww's positions row carried `lot_size` /
            # `multiplier` from the instruments cache and that field
            # leaked into the output (e.g. lot_size=100 for GOLDM),
            # the post-fetch normaliser in broker_apis.py:165-185
            # would multiply quantity, day_buy/sell qty AND (after the
            # Jun 26 2026 fix) day_buy/sell value all by 100 — a 100×
            # double-count on every field. Pinning multiplier=1 here
            # makes the broker_apis multiply a safe no-op for Groww
            # regardless of what's in Groww's positions payload.
            "multiplier":      1,
            "prev_close":      _close_g,
            "average_price":   _gf(p, "average_price", "net_price"),
            "last_price":      _ltp_g,
            "buy_price":       _gf(p, "buy_price", "buy_avg_price"),
            "sell_price":      _gf(p, "sell_price", "sell_avg_price"),
            "buy_quantity":    _gi(p, "buy_quantity"),
            "sell_quantity":   _gi(p, "sell_quantity"),
            # `pnl` is deliberately left as a genuine None (not a
            # default 0.0) when Groww's raw payload has no native "pnl"
            # key — broker_apis._positions_total_pnl_expr reads that
            # nullness to decide whether to trust native pnl or fall
            # back to realised_pnl + unrealised_pnl. Do NOT reintroduce
            # a `_gf(p, "pnl", "unrealised_pnl")`-style fallback here;
            # it collapses "absent" into a value and makes the
            # broker_apis fallback branch permanently unreachable for
            # live Groww data (self-audit finding, see broker_apis.py).
            "pnl":             _gf_native_or_none(p, "pnl"),
            "realised":        _gf(p, "realised_pnl"),
            "unrealised":      _gf(p, "unrealised_pnl"),
            # Mirrors Dhan adapter (dhan.py:1876). Groww uses multiplier=1 so
            # qty_contracts == qty — no lot-size adjustment needed. Guards ltp>0
            # and close>0 so a cold LTP cache or missing previous_close does not
            # produce a spurious non-zero value that overwrites the backend's
            # polars enrichment formula result.
            "day_change_val":  (_ltp_g - _close_g) * _qty_g
                               if _ltp_g > 0 and _close_g > 0 and _qty_g != 0
                               else 0.0,
            "_raw":            p,
        }
        # Groww splits intraday vs CF via product/quantity context — for
        # now route everything to `net`. day-only positions surface as
        # net rows with overnight_quantity=0 which downstream summarise
        # already handles.
        net.append(row)
    return {"net": net, "day": day}



def _normalise_margins(resp: Any, segment: str | None) -> dict:
    payload = _unwrap(resp)
    if not isinstance(payload, dict):
        payload = {}
    if "equity" in payload and isinstance(payload["equity"], dict):
        seg = "commodity" if segment == "commodity" else "equity"
        data = payload.get(seg, payload.get("equity", {}))
    else:
        data = payload
    # Missing-vs-zero fix (audit cycle 8 follow-up): `net` (the
    # avail_margin alert metric's direct source) now resolves to None
    # via `_gf_or_none` only when none of the candidate keys is present
    # on the response, instead of the old `_first(..., default=0)`
    # collapsing an unmapped field to a real-looking 0.00 — the exact
    # cause of the false `loss-margin-low` fires this fix addresses.
    # `clear_cash` is the confirmed real top-level field on Groww's
    # actual response (prod raw-key log, see `_groww_margin_available`
    # docstring) — `net`/`available_balance` were never-observed guessed
    # names, kept only as a defensive fallback.
    net = _gf_or_none(data, "clear_cash", "net", "available_balance")
    return {
        "enabled":   True,
        "net":       net,
        "available": _groww_margin_available(data),
        "utilised":  _groww_margin_utilised(data),
        "_raw":      data,
    }


def _order_status(o: dict) -> str:
    """Map raw Groww order status string to Kite canonical value."""
    raw = (o.get("order_status") or o.get("status") or "").upper()
    return _GROWW_STATUS_TO_KITE.get(raw, raw)


def _normalise_orders(resp: Any) -> list[dict]:
    payload = _unwrap(resp)
    rows = _iter_rows(payload, "order_list", "orders")
    return [_groww_order_row(o) for o in rows]


def _normalise_quote_row(data: dict) -> dict:
    """Map a Groww quote row to Kite's quote-row shape."""
    depth = data.get("depth") or {}
    return {
        "instrument_token": _first(data, "exchange_token", "instrument_token"),
        "last_price":       float(_first(data, "last_price", "ltp", default=0)),
        "volume":           int(data.get("volume", 0) or 0),
        "average_price":    float(_first(data, "average_price", "vwap", default=0)),
        "oi":               int(data.get("open_interest", 0) or 0),
        "ohlc": {
            "open":  float(data.get("open",  0) or 0),
            "high":  float(data.get("high",  0) or 0),
            "low":   float(data.get("low",   0) or 0),
            "close": float(_first(data, "close", "previous_close", default=0)),
        },
        "depth": {
            "buy":  depth.get("buy")  or [],
            "sell": depth.get("sell") or [],
        },
        "_raw": data,
    }
