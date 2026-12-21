"""Groww symbol / exchange / status translation tables and pure helpers.

Extracted verbatim from ``groww.py`` (no behaviour change): the Kite -> Groww
exchange, segment, product, order-type, interval and market-status maps, the
Groww -> Kite order-status map and the exchange/segment resolver. Pure data +
pure functions only; ``groww.py`` re-exports every name so existing imports and
``patch("backend.brokers.adapters.groww.X")`` call sites keep resolving.
"""
from __future__ import annotations

from backend.brokers.adapters import _adapter_common as _ac


# Kite → Groww exchange string. Groww uses NSE / BSE / NFO directly so
# most of these are passthrough; the table makes intent explicit and
# keeps room for renames if Groww ever changes its constants.
_EXCHANGE_TO_GROWW: dict[str, str] = {
    "NSE": "NSE",
    "BSE": "BSE",
    "NFO": "NSE",  # Groww uses segment to distinguish F&O — exchange stays NSE
    "BFO": "BSE",
    "MCX": "MCX",
    "NCO": "MCX",  # National Commodity Options — same exchange tier as MCX
    "CDS": "NSE",
    "BCD": "BSE",
}

# Kite exchange → Groww segment. Groww splits CASH vs FNO vs COMMODITY
# vs CURRENCY at the segment level (the SDK's SEGMENT_* constants).
_SEGMENT_TO_GROWW: dict[str, str] = {
    "NSE": "CASH",
    "BSE": "CASH",
    "NFO": "FNO",
    "BFO": "FNO",
    "MCX": "COMMODITY",
    "NCO": "COMMODITY",  # National Commodity Options — same segment as MCX
    "CDS": "CURRENCY",
    "BCD": "CURRENCY",
}

# Kite product → Groww product. Same strings for CNC/MIS/NRML; MTF
# carried through for delivery-with-margin.
_PRODUCT_TO_GROWW: dict[str, str] = {
    "CNC":  "CNC",
    "MIS":  "MIS",
    "NRML": "NRML",
    "MTF":  "MTF",
}

# Our exchange vocabulary → Groww's segment codes for the market-status
# probe. Multiple Groww codes per our single code; ANY mapped segment
# reporting active means the exchange is open. Module-level constant
# (slice M6) — was previously a local inside `market_status()` and
# re-allocated per call.
_XCHG_TO_GROWW_MARKET_STATUS: dict[str, tuple[str, ...]] = {
    "NSE": ("NSE", "NSE_EQ"),
    "BSE": ("BSE", "BSE_EQ"),
    "NFO": ("NFO", "NSE_FO", "NSE_FNO"),
    "BFO": ("BFO", "BSE_FO", "BSE_FNO"),
    "CDS": ("CDS", "NSE_CURRENCY"),
    "MCX": ("MCX", "MCX_COMM"),
}

_GROWW_OPEN_STATUS_STRINGS = _ac.OPEN_STATUS_STRINGS


# Kite order_type → Groww order_type. Values match GrowwAPI constants:
#   GrowwAPI.ORDER_TYPE_MARKET             = "MARKET"
#   GrowwAPI.ORDER_TYPE_LIMIT              = "LIMIT"
#   GrowwAPI.ORDER_TYPE_STOP_LOSS          = "SL"        (NOT "STOP_LOSS")
#   GrowwAPI.ORDER_TYPE_STOP_LOSS_MARKET   = "SL_M"      (NOT "STOP_LOSS_MARKET")
# Earlier mapping used the constant *names* as values — Groww would
# reject any SL / SL-M order placed through this path.
_ORDER_TYPE_TO_GROWW: dict[str, str] = {
    "MARKET": "MARKET",
    "LIMIT":  "LIMIT",
    "SL":     "SL",
    "SL-M":   "SL_M",
}

# Kite-style candle interval → Groww `CANDLE_INTERVAL_*` value.
# Values match the SDK constants:
#   CANDLE_INTERVAL_DAY     = "1day"
#   CANDLE_INTERVAL_HOUR_1  = "1hour"
#   CANDLE_INTERVAL_MIN_5   = "5minute"   (and 1/2/3/10/15/30)
#   CANDLE_INTERVAL_WEEK    = "1week"
#   CANDLE_INTERVAL_MONTH   = "1month"
_INTERVAL_TO_GROWW: dict[str, str] = {
    "minute":         "1minute",
    "1minute":        "1minute",
    "2minute":        "2minute",
    "3minute":        "3minute",
    "5minute":        "5minute",
    "10minute":       "10minute",
    "15minute":       "15minute",
    "30minute":       "30minute",
    "hour":           "1hour",
    "60minute":       "1hour",
    "1hour":          "1hour",
    "4hour":          "4hour",
    "240minute":      "4hour",
    "day":            "1day",
    "1day":           "1day",
    "week":           "1week",
    "1week":          "1week",
    "month":          "1month",
    "1month":         "1month",
}


def _groww_exchange_and_segment(kite_exchange: str) -> tuple[str, str]:
    """Translate a Kite-style exchange to Groww's (exchange, segment) pair."""
    ex = _EXCHANGE_TO_GROWW.get(kite_exchange)
    seg = _SEGMENT_TO_GROWW.get(kite_exchange)
    if not ex or not seg:
        raise ValueError(f"No Groww exchange/segment mapping for {kite_exchange!r}")
    return ex, seg


# Audit fix (B-1) — translate Groww terminal status strings to Kite
# canonical values. Pre-fix _normalise_orders passed verbatim strings
# like "EXECUTED" / "TRADED" / "PARTIALLY_FILLED" through, and the
# chase loop (which checks `status == "COMPLETE"`) never detected
# Groww fills. Every Groww-placed order silently orphaned by the
# platform's lifecycle tracking — no template attach, no exit GTTs.
# Mirrors the _DHAN_STATUS_TO_KITE pattern. Covers documented Groww
# status strings + common variants observed across SDK versions.
_GROWW_STATUS_TO_KITE = {
    "EXECUTED":          "COMPLETE",
    "COMPLETED":         "COMPLETE",
    "TRADED":            "COMPLETE",
    "FILLED":            "COMPLETE",
    "PARTIALLY_FILLED":  "OPEN",
    "PARTIAL_FILL":      "OPEN",
    "PARTIAL":           "OPEN",
    "OPEN":              "OPEN",
    "NEW":               "OPEN",
    "PENDING":           "OPEN",
    "ACKNOWLEDGED":      "OPEN",
    "MODIFIED":          "OPEN",
    "CANCELLED":         "CANCELLED",
    "CANCELED":          "CANCELLED",
    "REJECTED":          "REJECTED",
    "FAILED":            "REJECTED",
    "EXPIRED":           "EXPIRED",
}
