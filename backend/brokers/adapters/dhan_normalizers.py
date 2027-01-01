"""Dhan response normalisers (Dhan REST payload -> Kite shape).

Extracted verbatim from ``dhan.py`` (no behaviour change). Pure functions only: no
module-level caches, no logging, no broker calls. ``dhan.py`` re-exports every name.

Postback (order-status webhook) URL, set in the Dhan developer dashboard:
  https://ramboq.com/api/orders/dhan_postback?token=<secret>
`<secret>` is `dhan_postback_token` in secrets.yaml (never commit the value).
Dhan does not sign postbacks: with no token configured the endpoint accepts
any caller; setting `orders.postback_require_token` refuses that. Setup steps:
docs/guides/ADMIN_GUIDE.md, "Dhan and Groww postback tokens". Without a
delivered postback the order poll picks up fills (up to about 20 s later).
"""
from __future__ import annotations

from typing import Any

from backend.brokers.adapters import _adapter_common as _ac
from backend.brokers.adapters.dhan_symbols import (
    _DHAN_SEGMENT_TO_EXCHANGE,
    _dhan_to_kite_symbol,
)


# ── Response normalisers ──────────────────────────────────────────────
#
# Each helper converts Dhan's REST response (lists of camelCase dicts)
# into the Kite shape callers expect (snake_case + Kite field names).
# Unknown/extra Dhan fields pass through so an operator inspecting the
# raw payload still sees the full picture.


def _unwrap(resp: Any) -> list[dict]:
    """Dhan responses wrap the payload in {status, data} envelopes —
    unwrap to the list inside `data`.

    Raises ``RuntimeError`` when the response explicitly signals a
    non-auth API failure (``status=="failure"`` with non-list ``data``).
    Auth failures are already caught upstream by ``_DhanSDKProxy`` before
    this function is reached, so the raise here targets non-auth errors
    that slip through (e.g. ``data=""`` with remarks about invalid params).

    Returns ``[]`` on any other shape mismatch (missing ``data`` key, or
    a non-dict response) to keep the callers that do their own fallback
    (e.g. ``_extract_dhan_status_rows``) working unchanged.
    """
    if isinstance(resp, dict):
        data = resp.get("data")
        if isinstance(data, list):
            return data
        if resp.get("status") == "failure":
            remarks = resp.get("remarks", "")
            raise RuntimeError(
                f"Dhan API failure: status=failure data={data!r} remarks={remarks!r}"
            )
    return []


# ── Thin coercion helpers (CC-reduction) ─────────────────────────────
# Every `float(x or 0)` / `int(x or 0)` in a dict-building expression
# costs +1 CC. These helpers absorb None / "" / invalid gracefully and
# carry the cost in their own bodies (CC ≤ 3 each) rather than at the
# call site.

def _dhan_num(v: Any, default: float = 0.0) -> float:
    """Coerce any value to float; empty/None/invalid → default."""
    if v is None or v == "":
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _dhan_num_or_none(*values: Any) -> float | None:
    """Coerce the first genuinely-present value in `values` to float;
    returns None (not a coerced 0.0) when every candidate is absent/None/"".

    Used for margins/funds fields where "field genuinely missing from
    Dhan's fund_limits response" must stay distinguishable from "Dhan
    reported an actual 0 balance" — collapsing both to 0.0 (the old
    `_dhan_num(... , default=0.0)` behaviour) made several accounts
    permanently show avail_margin=0.00 and fired false loss-margin-low
    alerts on nothing but an unmapped field, not a real risk event. The
    None this returns flows through pandas/json_normalize as NaN and is
    read by `grammar.py`/`agent_engine.py`'s metric resolvers, which skip
    a leaf when its metric is None rather than treating it as a real 0.
    Mirrors `groww.py`'s `_gf_native_or_none` convention.
    """
    return _ac.first_float_or_none(*values)


def _dhan_int(v: Any, default: int = 0) -> int:
    """Coerce any value to int; empty/None/invalid → default."""
    if v is None or v == "":
        return default
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _dhan_first(d: dict, *keys: str, default: str = "") -> str:
    """Return the first truthy string value for any key in *keys."""
    for k in keys:
        v = d.get(k)
        if v:
            return str(v)
    return default


def _dhan_ohlc_last_price(row: Any) -> float:
    """Extract last_price from a Dhan ohlc_data row dict."""
    if not isinstance(row, dict):
        return 0.0
    return _dhan_num(
        row.get("last_price")
        or _dhan_num((row.get("ohlc") or {}).get("close"))
        or row.get("close")
    )


def _dhan_gtt_trigger_type(r: dict) -> str:
    """Map Dhan orderFlag to Kite trigger_type string."""
    flag = (r.get("orderFlag") or "SINGLE").upper()
    return "single" if flag == "SINGLE" else "two-leg"


def _dhan_gtt_trigger_values(r: dict, ttype: str) -> list[float]:
    """Build the trigger_values list for a Dhan Forever Order row."""
    t0 = float(r.get("triggerPrice") or r.get("trigger_Price") or 0)
    if ttype == "two-leg":
        t1 = float(r.get("triggerPrice1") or r.get("trigger_Price1") or 0)
        return [t0, t1]
    return [t0]


def _dhan_gtt_order_leg(r: dict) -> dict:
    """Build the single-element `orders` list item for a Dhan GTT row."""
    return {
        "transaction_type": r.get("transactionType") or "SELL",
        "quantity":         int(r.get("quantity") or 0),
        "price":            float(r.get("price") or 0),
        "order_type":       r.get("orderType") or "LIMIT",
        "product":          r.get("productType") or "NRML",
    }


def _normalise_dhan_gtt_row(r: dict) -> dict:
    """Normalise a single Dhan Forever Order row to Kite GTT shape."""
    ttype = _dhan_gtt_trigger_type(r)
    seg = r.get("exchangeSegment") or ""
    return {
        "gtt_id":         str(r.get("orderId") or r.get("order_id") or ""),
        "status":         (r.get("orderStatus") or r.get("status") or "").lower(),
        "trigger_type":   ttype,
        "tradingsymbol":  r.get("tradingSymbol") or r.get("symbol") or "",
        "exchange":       _DHAN_SEGMENT_TO_EXCHANGE.get(seg, seg),
        "trigger_values": _dhan_gtt_trigger_values(r, ttype),
        "last_price":     float(r.get("lastTradedPrice") or 0),
        "orders":         [_dhan_gtt_order_leg(r)],
        "created_at":     r.get("createTime") or "",
        "_raw":           r,
    }


def _dhan_holding_exchange(h: dict) -> str:
    """Resolve the Kite exchange string for a Dhan holdings row."""
    seg_h     = str(h.get("exchangeSegment") or "").upper()
    exch_raw  = str(h.get("exchange") or "").upper()
    return (
        _DHAN_SEGMENT_TO_EXCHANGE.get(seg_h)
        or (_DHAN_SEGMENT_TO_EXCHANGE.get(exch_raw, exch_raw)
            if exch_raw and exch_raw != "ALL"
            else "NSE")
    )


def _dhan_holding_pnl(h: dict, last_price: float, avg_price: float, qty: int) -> float:
    """Compute P&L: use broker value if available, else derive."""
    pnl_raw = h.get("unrealisedProfit")
    if pnl_raw in (None, 0, "0", 0.0):
        return (last_price - avg_price) * qty
    return float(pnl_raw)


def _dhan_holding_day_change_pct(h: dict, last_price: float, close_price: float) -> float:
    """Compute day-change %: use broker value if available, else derive."""
    raw = h.get("dayChangePerc")
    if raw in (None, 0, "0", 0.0):
        return ((last_price - close_price) / close_price * 100.0) if close_price > 0 else 0.0
    return float(raw)


def _dhan_normalise_one_holding(h: dict) -> dict:
    """Normalise a single Dhan holdings row to Kite-shape."""
    qty         = max(_dhan_int(h.get("totalQty")), _dhan_int(h.get("t1Qty")))
    inst_tok    = _dhan_int(h.get("securityId"))
    avg_price   = _dhan_num(h.get("avgCostPrice"))
    last_price  = _dhan_num(h.get("lastTradedPrice"))
    close_price = _dhan_num(h.get("previousClosePrice") or h.get("closePrice"))
    day_change  = last_price - close_price
    pnl         = _dhan_holding_pnl(h, last_price, avg_price, qty)
    day_chg_pct = _dhan_holding_day_change_pct(h, last_price, close_price)
    return {
        "tradingsymbol":         _dhan_to_kite_symbol(_dhan_first(h, "tradingSymbol", "symbol")),
        "exchange":              _dhan_holding_exchange(h),
        "instrument_token":      inst_tok,
        "isin":                  h.get("isin"),
        "quantity":              qty,
        "opening_quantity":      qty,
        "t1_quantity":           _dhan_int(h.get("t1Qty")),
        "average_price":         avg_price,
        "last_price":            last_price,
        "prev_close":            close_price,
        "pnl":                   pnl,
        "day_change":            day_change,
        "day_change_percentage": day_chg_pct,
        "product":               "CNC",
        "_raw":                  h,
    }


def _normalise_holdings(resp: Any) -> list[dict]:
    """Dhan holdings field map → Kite. Delegates per-row work to
    `_dhan_normalise_one_holding` to keep CC ≤ 1 here.

    Type-match Kite carefully — pandas+polars downstream is strict about
    column dtypes. instrument_token MUST be int; opening_quantity MUST be
    present (uses totalQty as proxy — Dhan doesn't expose an SOD count).
    qty semantics: max(totalQty, t1Qty) — both fields carry the SAME N
    shares once T+1 settles, so they're NOT additive.
    """
    return [_dhan_normalise_one_holding(h) for h in _unwrap(resp)]


def _normalise_positions(resp: Any) -> dict:
    """Dhan positions → Kite-shape {net: [...], day: [...]}. Dhan
    returns one flat list; we map each row to a `net` entry. `day`
    is empty until Dhan exposes intraday-only positions separately."""
    net: list[dict] = []
    for p in _unwrap(resp):
        net.append(_normalise_position_row(p))
    return {"net": net, "day": []}


def _normalise_position_row(p: dict) -> dict:
    """Map one Dhan position row to the Kite-shape dict.

    Split from the loop body to keep _normalise_positions readable;
    the per-row work is what pushes CC — separates translation from
    iteration."""
    try:
        inst_tok = int(p.get("securityId") or 0)
    except (TypeError, ValueError):
        inst_tok = 0
    # Translate Dhan's F&O tradingsymbol to Kite-style canonical
    # form via `_dhan_to_kite_symbol` (e.g. "CRUDEOIL-16JUL2026-8500-CE"
    # → "CRUDEOIL26JUL8500CE"). Without this every downstream parser
    # (decomposeSymbol on the frontend, parse_tradingsymbol in the
    # strategy endpoint, the instruments-cache lookup, etc.) rejects
    # Dhan-format symbols and the Legs grid shows "isn't a recognised
    # option or futures contract" above the payoff chart.
    raw_ts = str(p.get("tradingSymbol") or "")
    ts = _dhan_to_kite_symbol(raw_ts)

    _mult, qty_contracts, ovn_contracts, dbq_contracts, dsq_contracts = \
        _normalise_position_quantities(p)

    avg, ltp, close, pnl_calc, dcv_calc, realised = \
        _normalise_position_prices_and_pnl(p, qty_contracts)

    _kite_exch_p = _normalise_position_exchange(p)

    return {
        "tradingsymbol":   ts,
        "exchange":        _kite_exch_p,
        "instrument_token": inst_tok,
        "product":         {"INTRADAY": "MIS",
                            "MARGIN":   "NRML",
                            "CNC":      "CNC"}.get(p.get("productType", ""),
                                                    "NRML"),
        "quantity":           qty_contracts,
        "overnight_quantity": ovn_contracts,
        "day_buy_quantity":   dbq_contracts,
        "day_sell_quantity":  dsq_contracts,
        # Day-trade cash values — forwarded to the /admin/derivatives
        # Candidates panel where `splitClosedReopened` uses them to
        # split a closed-and-reopened leg into two display rows, and
        # read by the broker_apis day_change_val formula
        # (`_bq x LTP - _bv`).
        #
        # Dhan's real keys are `dayBuyValue` / `daySellValue`
        # (verified against daily_book payload_json._raw, Dec 2026):
        # ABSOLUTE rupees for every segment, including MCX where the
        # qty is in lots (CRUDEOIL option: multiplier=100, dayBuyQty=1,
        # dayBuyValue=72500.0 = 725.0 x 100). Matches the contracts-
        # unit quantities above and Kite's absolute-rupee convention,
        # so NO multiplier is applied. A key Dhan did not send stays
        # None (never 0) so downstream gap detection can tell
        # "absent" from "zero".
        "day_buy_value":      _dhan_num_or_none(p.get("dayBuyValue")),
        "day_sell_value":     _dhan_num_or_none(p.get("daySellValue")),
        # Multiplier=1 on the normalised row — qty is now in contracts
        # so the broker_apis day_change_val formula treats it the same
        # as Kite's contract-qty (no extra multiplication needed).
        "multiplier":      1,
        "prev_close":      close,
        "average_price":   avg,
        "last_price":      ltp,
        "buy_price":       float(p.get("buyAvg",       0) or 0),
        "sell_price":      float(p.get("sellAvg",      0) or 0),
        "buy_quantity":    int(p.get("buyQty",         0) or 0) * _mult,
        "sell_quantity":   int(p.get("sellQty",        0) or 0) * _mult,
        # Pre-computed pnl + day_change_val from our own formulas.
        # broker_apis.fetch_positions recomputes both at the central
        # chokepoint (universal (LTP-avg)*qty / (LTP-close)*qty rule),
        # which overwrites these when LTP+avg > 0 and LTP+close > 0.
        # The pre-computed values survive as the pre-open / cold-LTP
        # fallback so routes that don't run the recompute (raw-broker
        # views, demo serialisation) still return a sensible number
        # rather than 0.
        "pnl":               pnl_calc,
        "realised":          realised,
        # Native `unrealizedProfit` when Dhan sent it, else the locally
        # derived figure (pnl total itself stays local — see
        # broker_apis._positions_total_pnl_expr).
        "unrealised":        _dhan_num_or_none(p.get("unrealizedProfit"), pnl_calc),
        "day_change_val":    dcv_calc,
        "_raw":              p,
    }


def _normalise_position_quantities(p: dict) -> tuple[int, int, "int | None", int, int]:
    """Convert Dhan's lot-based qty fields to contracts.

    Dhan returns netQty / dayBuy/SellQty in LOTS, not contracts.
    Kite returns positions already in CONTRACTS — and every
    downstream surface (Legs grid display qty, day_change_val
    formula in broker_apis.py, options strategy analytics, sim
    paper-trade engine, agent rules referring to qty) expects
    the CONTRACTS convention. Multiply by Dhan's `multiplier`
    (lot size for the contract) to align both adapters before
    the row hits broker_apis. Order placement re-divides via
    `DhanBroker.translate_qty` (contracts → lots) so the SDK call
    still sees Dhan's expected unit. `multiplier=1` in the output
    dict because the qty is now already in contracts — the
    broker_apis day-PnL formula doesn't need to re-multiply.

    overnight_qty is NET carry-forward: (carryForwardBuyQty -
    carryForwardSellQty) x multiplier (signed like netQty). It is None
    (never 0) when Dhan sent neither carry-forward key, so
    baseline-gap flagging can tell "unknown" from "flat overnight".

    Returns (multiplier, qty, overnight_qty, day_buy_qty, day_sell_qty).
    """
    _mult = int(p.get("multiplier", 1) or 1) or 1
    qty_contracts = int(p.get("netQty",      0) or 0) * _mult
    _cf_b = _dhan_num_or_none(p.get("carryForwardBuyQty"))
    _cf_s = _dhan_num_or_none(p.get("carryForwardSellQty"))
    ovn_contracts = (
        None if _cf_b is None and _cf_s is None
        else int((_cf_b or 0) - (_cf_s or 0)) * _mult
    )
    dbq_contracts = int(p.get("dayBuyQty",   0) or 0) * _mult
    dsq_contracts = int(p.get("daySellQty",  0) or 0) * _mult
    return _mult, qty_contracts, ovn_contracts, dbq_contracts, dsq_contracts


def _dhan_position_avg(p: dict, qty_contracts: int) -> float:
    """Resolve the net average price for a Dhan position row.

    Priority: costPrice → netAvgPrice (legacy) → sided buyAvg/sellAvg.
    costPrice is the authoritative v2 field; netAvgPrice was a guess
    that turned out not to be a real Dhan field (always 0 in prod)."""
    avg = _dhan_num(p.get("costPrice") or p.get("netAvgPrice"))
    if avg <= 0:
        avg = _dhan_num(p.get("buyAvg") if qty_contracts >= 0 else p.get("sellAvg"))
    return avg


def _normalise_position_prices_and_pnl(
    p: dict, qty_contracts: int
) -> tuple[float, float, float, float, float, "float | None"]:
    """Compute P&L ourselves — don't trust Dhan's pre-computed fields.

    Formulas (signed; long qty>0, short qty<0):
      pnl            = (LTP - avg_price)   × qty   (lifetime / unrealised)
      day_change_val = (LTP - close_price) × qty   (today's change)

    Returns (avg, ltp, close, pnl_calc, dcv_calc, realised)."""
    avg   = _dhan_position_avg(p, qty_contracts)
    ltp   = _dhan_num(p.get("lastTradedPrice") or p.get("ltp"))
    close = _dhan_num(
        p.get("previousClosePrice")
        or p.get("previousClose")
        or p.get("closePrice")
    )
    pnl_calc = (ltp - avg)   * qty_contracts if (ltp > 0 and avg > 0) else 0.0
    dcv_calc = (ltp - close) * qty_contracts if (ltp > 0 and close > 0) else 0.0
    # Real Dhan key is `realizedProfit` (z). Absent stays None, not 0.
    realised = _dhan_num_or_none(p.get("realizedProfit"))
    return avg, ltp, close, pnl_calc, dcv_calc, realised


def _normalise_position_exchange(p: dict) -> str:
    """Normalise the exchange field the same way holdings do: prefer
    the canonical exchangeSegment map ("NSE_FNO" → "NFO", "MCX_COMM"
    → "MCX") so CRUDEOIL on Dhan reads as MCX (matching Kite) rather
    than the bare "NFO" string Dhan's positions endpoint sometimes
    ships for commodity options. Fall through to p.get("exchange")
    when no segment is present, defaulting to NFO for derivatives."""
    _seg_p = str(p.get("exchangeSegment") or "").upper()
    _exch_raw_p = str(p.get("exchange") or "").upper()
    return (
        _DHAN_SEGMENT_TO_EXCHANGE.get(_seg_p)
        or (_DHAN_SEGMENT_TO_EXCHANGE.get(_exch_raw_p, _exch_raw_p)
            if _exch_raw_p and _exch_raw_p != "ALL"
            else "NFO")
    )


def _dhan_margins_available(data: dict, cash: float | None) -> dict:
    """Build the `available` sub-dict for a Dhan margins response.

    Missing-vs-zero fix (audit cycle 8 follow-up): `sodLimit` and
    `collateralAmount` are each sourced from a single Dhan key — when
    that key is absent from the response, the field now resolves to
    None (via `_dhan_num_or_none`), not a coerced 0.0, so a genuinely
    missing/unmapped value stays distinguishable downstream from Dhan
    actually reporting a real zero. `intraday_payin` has no Dhan
    fund_limits source field at all (Dhan does not expose this concept
    on this endpoint) — reported as None instead of a hardcoded
    placeholder 0.0, honestly reflecting "not supported by this broker"
    rather than a fabricated value."""
    sod = _dhan_num_or_none(data.get("sodLimit"))
    return {
        "adhoc_margin":    sod,
        "cash":            cash,
        "opening_balance": sod,
        "live_balance":    cash,
        "collateral":      _dhan_num_or_none(data.get("collateralAmount")),
        "intraday_payin":  None,
    }


def _dhan_margins_utilised(data: dict, realised: float | None, opt_prem: float | None) -> dict:
    """Build the `utilised` sub-dict for a Dhan margins response.

    Missing-vs-zero fix (audit cycle 8 follow-up): `utilizedAmount` and
    `withdrawableBalance`/`collateralAmount` are each sourced from a
    single Dhan key — absent key now resolves to None, not a coerced
    0.0. `exposure`, `m2m_unrealised`, `span`, `holding_sales`,
    `turnover`, and `liquid_collateral` have no Dhan fund_limits source
    field at all — reported as None (not a hardcoded 0.0 placeholder)
    since Dhan genuinely does not expose these concepts on this
    endpoint."""
    collateral = _dhan_num_or_none(data.get("collateralAmount"))
    return {
        "debits":            _dhan_num_or_none(data.get("utilizedAmount")),
        "exposure":          None,
        "m2m_realised":      realised,
        "m2m_unrealised":    None,
        "option_premium":    opt_prem,
        "payout":            _dhan_num_or_none(data.get("withdrawableBalance")),
        "span":              None,
        "holding_sales":     None,
        "turnover":          None,
        "liquid_collateral": None,
        "stock_collateral":  collateral,
    }


def _normalise_margins(resp: Any, segment: str | None) -> dict:
    """Dhan margins endpoint returns a single dict (not per-segment).
    Map to Kite's `equity` shape; if the caller passed segment='commodity'
    we still return the same payload (Dhan doesn't slice this way).

    Audit cycle 8: realized-P&L + option-premium fields resolve through
    a fallback chain across plausible Dhan v2 field names.

    Missing-vs-zero fix: every extraction below now uses
    `_dhan_num_or_none`, which returns None (not a coerced 0.0) only
    when NONE of the candidate keys is present on the raw response —
    and, unlike the previous `a or b or c` chaining, a genuine 0 on an
    earlier-priority key is no longer skipped in favour of a
    later-priority key. Pre-fix, an account whose response used neither
    `availabelBalance` nor `availableBalance` silently reported
    `net`/avail_margin as a real 0.00 — indistinguishable from Dhan
    actually reporting a wiped-out account — and fired false
    `loss-margin-low` alerts on nothing but an unmapped field.
    `grammar.py`/`agent_engine.py`'s metric resolvers treat a None
    metric as "skip this leaf", not "breach"."""
    data = resp.get("data") if isinstance(resp, dict) else {}
    if not isinstance(data, dict):
        data = {}

    # Available-cash: Dhan's typo `availabelBalance` + spelled-correctly variant.
    _cash = _dhan_num_or_none(data.get("availabelBalance"), data.get("availableBalance"))

    # Realised M2M: four spellings observed across SDK builds.
    _realised = _dhan_num_or_none(
        data.get("realizedProfit"),
        data.get("realisedProfit"),
        data.get("realizedPnl"),
        data.get("realisedPnl"),
    )

    # Option premium: three observed field names.
    _opt_prem = _dhan_num_or_none(
        data.get("optionPremium"),
        data.get("optionsPremium"),
        data.get("optionsTraded"),
    )

    payload = {
        "enabled":   True,
        "net":       _cash,
        "available": _dhan_margins_available(data, _cash),
        "utilised":  _dhan_margins_utilised(data, _realised, _opt_prem),
        "_raw":      data,
    }
    # No per-segment slice from Dhan today — return same payload regardless.
    return payload


# Audit fix — map Dhan terminal status strings to Kite canonical values.
# Pre-fix the chase loop checked `status == "COMPLETE"` (Kite's COMPLETE
# string) against Dhan's verbatim "TRADED", so every Dhan order chase
# stalled at chase_max_attempts and terminated UNFILLED, never firing
# the FILLED branch + template attach. PENDING/TRANSIT map to OPEN so
# the chase loop's mid-flight handling treats Dhan TRANSIT the same
# way it treats Kite OPEN.
_DHAN_STATUS_TO_KITE = {
    "TRADED":            "COMPLETE",
    "EXECUTED":          "COMPLETE",
    "FILLED":            "COMPLETE",
    "PENDING":           "OPEN",
    "TRANSIT":           "OPEN",
    "OPEN":              "OPEN",
    # PARTIALLY_TRADED — mid-fill state. Map to OPEN so the chase loop's
    # mid-flight handling treats it like a Kite OPEN order; the chase
    # engine will detect the partial fill via the filled_qty delta.
    "PARTIALLY_TRADED":  "OPEN",
    # AMO / GTT mid-flight states — treat as OPEN so the chase loop
    # continues monitoring until a terminal state arrives.
    "MODIFY_PENDING":              "OPEN",
    "AMENDED":                     "OPEN",
    "TRIGGER_PENDING":             "OPEN",
    "AFTER_MARKET_ORDER_REQ_RECEIVED": "OPEN",
    "CANCELLED":         "CANCELLED",
    "REJECTED":          "REJECTED",
    "EXPIRED":           "EXPIRED",
}


_DHAN_PRODUCT_TO_KITE = {"INTRADAY": "MIS", "MARGIN": "NRML", "CNC": "CNC"}


def _dhan_normalise_one_order(o: dict) -> dict:
    """Normalise a single Dhan order row to Kite-shape."""
    raw_status = (o.get("orderStatus") or "").upper()
    return {
        "order_id":           _dhan_first(o, "orderId"),
        "tradingsymbol":      _dhan_to_kite_symbol(_dhan_first(o, "tradingSymbol")),
        "exchange":           _dhan_first(o, "exchange"),
        "status":             _DHAN_STATUS_TO_KITE.get(raw_status, raw_status),
        "transaction_type":   _dhan_first(o, "transactionType", default="BUY"),
        "order_type":         _dhan_first(o, "orderType", default="MARKET"),
        "product":            _DHAN_PRODUCT_TO_KITE.get(o.get("productType", ""), "NRML"),
        "quantity":           _dhan_int(o.get("quantity")),
        "filled_quantity":    _dhan_int(o.get("filledQty")),
        "pending_quantity":   _dhan_int(o.get("remainingQty")),
        "price":              _dhan_num(o.get("price")),
        "trigger_price":      _dhan_num(o.get("triggerPrice")),
        "average_price":      _dhan_num(o.get("averageTradedPrice")),
        "order_timestamp":    _dhan_first(o, "createTime"),
        "exchange_timestamp": _dhan_first(o, "exchangeTime"),
        "status_message":     _dhan_first(o, "orderStatusMessage"),
        "_raw":               o,
    }


def _normalise_orders(resp: Any) -> list[dict]:
    return [_dhan_normalise_one_order(o) for o in _unwrap(resp)]
