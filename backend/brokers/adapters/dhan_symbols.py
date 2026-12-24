"""Dhan symbol / exchange translation tables and pure helpers.

Extracted verbatim from ``dhan.py`` (no behaviour change): the segment <-> exchange
tables, the Dhan -> Kite tradingsymbol converter and the order-field maps. Pure
data + pure functions only; ``dhan.py`` re-exports every name so existing imports
and ``patch("backend.brokers.adapters.dhan.X")`` call sites keep resolving.
"""
from __future__ import annotations

import re as _re

from backend.brokers.errors import BrokerInputError
from backend.shared.exchanges import CURRENCY_HOURS_EXCHANGES


# Legacy fallback: old CSV had SEM_EXM_EXCH_ID carrying segment-qualified
# strings. Kept so a future schema revert doesn't silently break things.
_DHAN_SEGMENT_TO_EXCHANGE: dict[str, str] = {
    "NSE_EQ":      "NSE",
    "BSE_EQ":      "BSE",
    "NSE_FNO":     "NFO",
    "BSE_FNO":     "BFO",
    "MCX_COMM":    "MCX",
    "NSE_CURRENCY":"CDS",
    "BSE_CURRENCY":"BCD",
    "IDX_I":       "NSE",
}


# Dhan F&O tradingsymbol format:
#
# Old format (api.dhan.co/v2/instruments-detailed, pre-Jun 2026):
#   Options:  ROOT-DDmonYYYY-STRIKE-CE|PE   e.g. "CRUDEOIL-16JUL2026-8500-CE"
#   Futures:  ROOT-DDmonYYYY-FUT            e.g. "CRUDEOIL-19JUN2026-FUT"
#
# New format (images.dhan.co/api-data/api-scrip-master.csv, Jun 2026+):
#   Options:  ROOT-MonYYYY-STRIKE-CE|PE     e.g. "CGPOWER-Jun2026-840-PE"
#             (no DD day prefix for equity options)
#   Futures:  ROOT-DDMonYYYY-FUT            e.g. "SILVER-03Jul2026-FUT"
#             (day prefix retained for futures)
#
# Kite F&O tradingsymbol format (what every downstream parser expects):
#   Options:  ROOTYYmmmSTRIKECE|PE          e.g. "CRUDEOIL26JUL8500CE"
#   Futures:  ROOTYYmmmFUT                  e.g. "CRUDEOIL26JULFUT"
#
# Without translation, decomposeSymbol / parse_tradingsymbol / the
# instruments-cache lookup all reject Dhan-format symbols and the
# /admin/derivatives page shows "isn't a recognised option or
# futures contract" above the Legs grid, killing the payoff chart.
#
# The regexes below handle BOTH old (with DD) and new (without DD) formats
# for options; futures still carry the day number in the new CSV.
#   _DHAN_OPT_RE_DAY  — "ROOT-DDMonYYYY-STRIKE-CE|PE" (old + some new)
#   _DHAN_OPT_RE_NDAY — "ROOT-MonYYYY-STRIKE-CE|PE"   (new equity options)
#   _DHAN_FUT_RE      — "ROOT-DDMonYYYY-FUT"           (both old and new)
_DHAN_OPT_RE = _re.compile(
    r"^([A-Z]+)-(\d{1,2})([A-Z]{3})(\d{4})-(\d+(?:\.\d+)?)-(CE|PE)$"
)
_DHAN_OPT_RE_NDAY = _re.compile(
    r"^([A-Z]+)-([A-Z]{3})(\d{4})-(\d+(?:\.\d+)?)-(CE|PE)$"
)
_DHAN_FUT_RE = _re.compile(r"^([A-Z]+)-(\d{1,2})([A-Z]{3})(\d{4})-FUT$")
# Futures without day prefix (defensive; not observed but safe to handle)
_DHAN_FUT_RE_NDAY = _re.compile(r"^([A-Z]+)-([A-Z]{3})(\d{4})-FUT$")

# Matches the ROOT prefix of an already-Kite-form F&O symbol
# ("CRUDEOIL26DECFUT", "GOLDM26DEC72000CE") — everything before the
# 2-digit year. Used only for `_DHAN_LOT_BY_MCX_ROOT` resolution; see
# that dict's own comment for why this is the root-fallback key, not
# `_MCX_LOT_OVERRIDES`.
_MCX_ROOT_RE = _re.compile(r"^([A-Z]+)\d")


def _mcx_root_symbol(kite_tradingsymbol: str) -> str:
    """Extract the MCX commodity root from an already-Kite-form F&O
    tradingsymbol. Returns "" when the string doesn't match the
    expected ROOT+digit shape (e.g. empty, or a non-F&O symbol) —
    callers must treat an empty root as unresolved, never a wildcard."""
    m = _MCX_ROOT_RE.match((kite_tradingsymbol or "").upper())
    return m.group(1) if m else ""


def _dhan_format_strike(strike: str) -> str:
    """Normalise a strike string: drop trailing .0, keep halves."""
    try:
        f = float(strike)
        return str(int(f)) if f.is_integer() else str(f)
    except ValueError:
        return strike


def _dhan_to_kite_symbol(raw: str) -> str:
    """Convert a Dhan F&O tradingsymbol to the Kite-style canonical form.

    Handles both the old format (DD prefix, from /v2/instruments-detailed) and
    the new format (no DD prefix on equity options, from /api-scrip-master.csv).
    Equity / index / unknown shapes fall through unchanged with dashes
    + spaces stripped — same conservative fallback the rest of the
    codebase already uses for non-derivative symbols.
    """
    s = (raw or "").upper().strip()
    if not s:
        return ""
    m = _DHAN_OPT_RE.match(s)
    if m:
        root, _dd, mon, yyyy, strike, opt_type = m.groups()
        return f"{root}{yyyy[2:]}{mon}{_dhan_format_strike(strike)}{opt_type}"
    m = _DHAN_OPT_RE_NDAY.match(s)
    if m:
        root, mon, yyyy, strike, opt_type = m.groups()
        return f"{root}{yyyy[2:]}{mon}{_dhan_format_strike(strike)}{opt_type}"
    m = _DHAN_FUT_RE.match(s)
    if m:
        root, _dd, mon, yyyy = m.groups()
        return f"{root}{yyyy[2:]}{mon}FUT"
    m = _DHAN_FUT_RE_NDAY.match(s)
    if m:
        root, mon, yyyy = m.groups()
        return f"{root}{yyyy[2:]}{mon}FUT"
    return s.replace("-", "").replace(" ", "").strip()




# Dhan exchange-segment constants. The SDK uses opaque integer codes;
# we accept the Kite-style exchange string (e.g. NSE, NFO, MCX) at the
# Broker boundary and translate here. Kite's "BSE" and "BFO" map to
# Dhan's BSE_EQ / BSE_FNO. CDS / BCD don't have direct Dhan counterparts
# (currency derivatives) — left out until needed.
# Derived from `_DHAN_SEGMENT_TO_EXCHANGE` (index pseudo-segment excluded);
# currency exchanges (CDS/BCD) are deliberately NOT routable for orders and
# NCO has no Dhan segment at all — `_dhan_exchange()` raises BrokerInputError
# for any exchange missing here.
_EXCHANGE_TO_DHAN: dict[str, str] = {
    _ex: _seg
    for _seg, _ex in _DHAN_SEGMENT_TO_EXCHANGE.items()
    if not _seg.startswith("IDX") and _ex not in CURRENCY_HOURS_EXCHANGES
}

# Kite transaction_type ("BUY" / "SELL") is identical to Dhan; no map needed.
# Kite product ("CNC" / "MIS" / "NRML") → Dhan product type.
_PRODUCT_TO_DHAN: dict[str, str] = {
    "CNC":  "CNC",     # Cash and carry (delivery)
    "MIS":  "INTRADAY",
    "NRML": "MARGIN",  # F&O carry-forward
}

# Kite order_type → Dhan order_type. Same strings.
_ORDER_TYPE_TO_DHAN: dict[str, str] = {
    "MARKET": "MARKET",
    "LIMIT":  "LIMIT",
    "SL":     "STOP_LOSS",
    "SL-M":   "STOP_LOSS_MARKET",
}


def _dhan_exchange(kite_exchange: str) -> str:
    """Translate a Kite-style exchange string to Dhan's exchange-segment."""
    seg = _EXCHANGE_TO_DHAN.get(kite_exchange)
    if not seg:
        raise BrokerInputError(
            f"No Dhan exchange-segment mapping for {kite_exchange!r} "
            f"(Dhan adapter does not route this exchange)",
            broker="dhan",
        )
    return seg
