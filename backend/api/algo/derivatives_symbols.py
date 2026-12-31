"""Trading-symbol parsing, expiry-calendar helpers, underlying classification and quote-key helpers.

Extracted verbatim from backend/api/algo/derivatives.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations

from typing import Optional
from datetime import date
import re


# Monthly options:  NIFTY25APR22000CE, BANKNIFTY25APR48000PE, RELIANCE25APR2800CE
_OPT_MONTHLY = re.compile(r"^([A-Z&]+?)(\d{2})([A-Z]{3})(\d+(?:\.\d+)?)(CE|PE)$")

# Weekly options (Kite uses single-digit month + 2-digit day): NIFTY25424CE = 24-Apr-25
# Format: NIFTY YY M DD STRIKE CE/PE  where M is 1-9 / O / N / D
_OPT_WEEKLY = re.compile(
    r"^([A-Z&]+?)(\d{2})([1-9OND])(\d{2})(\d+(?:\.\d+)?)(CE|PE)$"
)

# Monthly futures: NIFTY25APRFUT
_FUT_MONTHLY = re.compile(r"^([A-Z&]+?)(\d{2})([A-Z]{3})FUT$")

_MONTH_BY_CODE_LONG = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}

_MONTH_BY_CODE_SHORT = {
    "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8, "9": 9,
    "O": 10, "N": 11, "D": 12,
}

def fo_root(symbol: str) -> Optional[str]:
    """Underlying root of an F&O tradingsymbol (``M&M26DECFUT`` -> ``M&M``),
    or None for cash equity / unparseable symbols.

    The ONE backend root parser (#66): agent/alert per-underlying P&L,
    NFO spot-anchor subscription and the genai summary all call this so
    they agree with the UI's ``decomposeSymbol`` (which also accepts ``&``).
    """
    parsed = parse_tradingsymbol(symbol or "")
    return (parsed.get("root") or None) if parsed else None


def fut_root(symbol: str) -> Optional[str]:
    """Root of a MONTHLY futures tradingsymbol (``CRUDEOIL26JUNFUT`` ->
    ``CRUDEOIL``), else None. Options, weeklies (``USDINR26710FUT``) and
    cash symbols return None. Same grammar as ``_FUT_MONTHLY`` (#81/#93)."""
    m = _FUT_MONTHLY.match((symbol or "").upper())
    return m.group(1) if m else None


# Name prefix: may start with digits (360ONE) and carry hyphens (BAJAJ-AUTO);
# NSE trading-series suffixes (INFY-BE) are not part of the name.
_LEADING_ROOT = re.compile(r"^\d*[A-Z&]+(?:-(?!(?:BE|BZ|BL|SM|ST|IL)$)[A-Z&]+)*")


def symbol_root(symbol: str) -> str:
    """Root for any symbol: the F&O root when it parses, else the leading
    name prefix (see ``_LEADING_ROOT``), else ''. Shared by MCX lot exemptions,
    spot anchors, hedge-proxy lookups and position pairing so none keep their
    own regex (#81/#93/#182)."""
    sym = (symbol or "").upper()
    root = fo_root(sym)
    if root:
        return root
    m = _LEADING_ROOT.match(sym)
    return m.group(0) if m else ""


def parse_tradingsymbol(symbol: str) -> Optional[dict]:
    """
    Parse a Kite-style F&O tradingsymbol. Returns a dict with:
        kind:        'opt' | 'fut'
        root:        symbol family prefix / root (e.g. 'NIFTY', 'GOLDM').
                     NOT the price-source underlying — for that, use
                     underlying_ltp_key(root) or option_underlying_quote_key().
        opt_type:    'CE' | 'PE'   (options only)
        strike:      float          (options only)
        expiry:      datetime.date  (best-effort for monthly — last Tuesday
                     for NSE/NFO equity from 2025-09 (last Thursday
                     before), last Thursday for BSE/BFO, last Friday for
                     MCX options (approximate for MCX futures); parsed
                     exactly for weekly)
    Returns None if the symbol doesn't match a known F&O shape (e.g.
    cash-equity holdings).
    """
    if not symbol:
        return None
    sym = symbol.upper()

    # Try monthly options first (longer match) before falling through to
    # weekly, since NIFTY25APR22000CE would otherwise back-track past the
    # 'A'/'P' boundary in the weekly pattern.
    m = _OPT_MONTHLY.match(sym)
    if m:
        und, yy, mon, strike, opt = m.groups()
        try:
            month  = _MONTH_BY_CODE_LONG[mon]
            year   = 2000 + int(yy)
            expiry = _monthly_expiry(und, year, month)
            return {"kind": "opt", "root": und,
                    "opt_type": opt, "strike": float(strike),
                    "expiry": expiry}
        except Exception:
            pass

    m = _OPT_WEEKLY.match(sym)
    if m:
        und, yy, mon_code, dd, strike, opt = m.groups()
        try:
            month  = _MONTH_BY_CODE_SHORT[mon_code]
            year   = 2000 + int(yy)
            day    = int(dd)
            expiry = date(year, month, day)
            return {"kind": "opt", "root": und,
                    "opt_type": opt, "strike": float(strike),
                    "expiry": expiry}
        except Exception:
            pass

    m = _FUT_MONTHLY.match(sym)
    if m:
        und, yy, mon = m.groups()
        try:
            month  = _MONTH_BY_CODE_LONG[mon]
            year   = 2000 + int(yy)
            if is_mcx_underlying(und):
                # MCX futures expiry varies per commodity (GOLDM ≈ 5th,
                # CRUDEOIL ≈ 19th, NATURALGAS ≈ 25th, base metals ≈ last
                # day). No single rule fits; the Kite instruments cache is
                # the only reliable source. Parser keeps the equity
                # last-Thursday fallback so callers that don't pass
                # `leg.expiry` get a consistent (if approximate) date.
                expiry = _last_thursday(year, month)
            elif is_bse_underlying(und):
                expiry = _last_thursday(year, month)
            else:
                # NSE/NFO index + stock futures: this IS the real rule
                # (not an approximation) — last Tuesday from 2025-09
                # onward, last Thursday before that. See
                # `_NSE_TUESDAY_EXPIRY_EFFECTIVE`.
                expiry = _nse_nfo_equity_monthly_expiry(year, month)
            return {"kind": "fut", "root": und, "expiry": expiry}
        except Exception:
            pass

    return None

def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Last date in (year, month) whose weekday() == `weekday`."""
    if month == 12:
        first_next = date(year + 1, 1, 1)
    else:
        first_next = date(year, month + 1, 1)
    from datetime import timedelta
    d = first_next
    while True:
        d = d - timedelta(days=1)
        if d.weekday() == weekday:
            return d

# NSE moved equity-derivatives (index + stock F&O on NFO) monthly expiry
# from the last Thursday to the last Tuesday of the month, effective
# 2025-09-01 (contracts expiring on/before 2025-08-31 kept Thursday). BSE/BFO
# (SENSEX, BANKEX) was NOT affected and stays on Thursday. A bare
# tradingsymbol carries no exchange, so `_BSE_UNDERLYINGS` is the only
# available signal to tell the two apart.
_NSE_TUESDAY_EXPIRY_EFFECTIVE = date(2025, 9, 1)

_BSE_UNDERLYINGS = frozenset({"SENSEX", "BANKEX"})

def is_bse_underlying(underlying: str) -> bool:
    """True for a BSE/BFO index underlying (SENSEX, BANKEX). These kept the
    equity-derivatives 'last Thursday' monthly expiry convention when NSE
    moved to Tuesday on 2025-09-01."""
    return (underlying or "").upper() in _BSE_UNDERLYINGS

def _last_thursday(year: int, month: int) -> date:
    """Last Thursday of the given month — BSE/BFO (SENSEX/BANKEX) equity
    options monthly expiry, and the pre-2025-09 NSE/NFO convention."""
    return _last_weekday(year, month, 3)

def _last_tuesday(year: int, month: int) -> date:
    """Last Tuesday of the given month — NSE/NFO equity derivatives monthly
    expiry, effective 2025-09-01 (SEBI-mandated shift off Thursday)."""
    return _last_weekday(year, month, 1)

def _last_friday(year: int, month: int) -> date:
    """Last Friday of the given month — MCX commodity options monthly expiry.
    Used by GOLDM / GOLD / SILVER / CRUDEOIL / etc — the exchange shifted off
    the equity 'last Thursday' convention some time back so equity-style fallback
    over-estimated MCX DTE by ~1-3 weeks."""
    return _last_weekday(year, month, 4)

def _nse_nfo_equity_monthly_expiry(year: int, month: int) -> date:
    """NSE/NFO equity-derivatives (index + stock F&O) monthly expiry: last
    Tuesday for a contract month on/after 2025-09, last Thursday before
    that. See `_NSE_TUESDAY_EXPIRY_EFFECTIVE`."""
    if date(year, month, 1) >= _NSE_TUESDAY_EXPIRY_EFFECTIVE:
        return _last_tuesday(year, month)
    return _last_thursday(year, month)

def _monthly_expiry(underlying: str, year: int, month: int) -> date:
    """Pick the monthly-expiry day appropriate for the underlying's exchange.
    MCX commodities (GOLDM, CRUDEOIL, SILVER, etc.) → last Friday.
    BSE/BFO indices (SENSEX, BANKEX) → last Thursday (unchanged).
    Everything else (NSE/NFO equity) → last Tuesday from 2025-09 onward,
    last Thursday before that."""
    if is_mcx_underlying(underlying):
        return _last_friday(year, month)
    if is_bse_underlying(underlying):
        return _last_thursday(year, month)
    return _nse_nfo_equity_monthly_expiry(year, month)

# Index-to-Kite-LTP-key mapping. Indian index spot tickers don't follow the
# tradingsymbol convention — NIFTY's spot is "NSE:NIFTY 50", not "NSE:NIFTY".
# Stock underlyings DO match (RELIANCE option underlying = "NSE:RELIANCE"),
# so anything not in this map falls through to "NSE:<NAME>".
_INDEX_LTP_KEY = {
    "NIFTY":      "NSE:NIFTY 50",
    "BANKNIFTY":  "NSE:NIFTY BANK",
    "FINNIFTY":   "NSE:NIFTY FIN SERVICE",
    "MIDCPNIFTY": "NSE:NIFTY MID SELECT",
    "SENSEX":     "BSE:SENSEX",
    "BANKEX":     "BSE:BANKEX",
}

def index_spot(root: str):
    """(exchange, tradingsymbol) of an index root's spot ticker, e.g.
    ``NIFTY`` -> ``("NSE", "NIFTY 50")``; None for non-index roots. Derived
    from ``_INDEX_LTP_KEY`` so no other module keeps its own index map (#95)."""
    key = _INDEX_LTP_KEY.get((root or "").upper())
    return tuple(key.split(":", 1)) if key else None


# MCX-traded commodity underlyings — these have NO NSE/BSE spot ticker.
# `underlying_ltp_key("CRUDEOIL")` would return "NSE:CRUDEOIL" which is
# bogus, so the spot resolver falls through to the median-strike fallback
# and the chart anchors at the wrong number (9000 instead of the actual
# 9106 May futures price). For commodities the option's underlying IS
# the matching monthly futures contract on MCX, so we re-route the spot
# lookup to the futures quote.
_MCX_COMMODITIES = frozenset({
    # Energy
    "CRUDEOIL", "CRUDEOILM", "NATURALGAS", "NATGASMINI", "NATURALGASM",
    # Bullion
    "GOLD", "GOLDM", "GOLDMINI", "GOLDPETAL", "GOLDGUINEA",
    "SILVER", "SILVERM", "SILVERMINI", "SILVERMIC", "SILVERMICRO",
    # Base metals
    "COPPER", "COPPERM", "ZINC", "ZINCMINI", "LEAD", "LEADMINI",
    "ALUMINIUM", "ALUMINI", "ALUMINIUMMINI", "NICKEL",
    # Agri
    "MENTHAOIL", "COTTON", "CASTORSEED", "KAPAS", "CARDAMOM",
    "CPO", "RBDPMOLEIN",
})

def is_mcx_underlying(underlying: str) -> bool:
    """True when the underlying is an MCX-traded commodity whose
    "spot" is the matching monthly futures contract, not an
    NSE/BSE index ticker."""
    return (underlying or "").upper() in _MCX_COMMODITIES

def underlying_ltp_key(underlying: str) -> str:
    """Kite quote/ltp key for an underlying's spot. Indices use their
    special tickers; stocks use NSE:<underlying>. Commodities have no
    spot key — callers should detect via `is_mcx_underlying()` and
    look up the matching futures contract instead.

    Most callers should prefer `option_underlying_quote_key(symbol)`
    which handles MCX commodities and per-expiry resolution in one
    call; this lower-level helper exists for the rare path where the
    caller already knows the underlying name in isolation."""
    name = (underlying or "").upper()
    return _INDEX_LTP_KEY.get(name, f"NSE:{name}")

_FUT_MONTH_CODES = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
                    "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

def futures_symbol_for_expiry(underlying: str, expiry: date) -> str:
    """Build the Kite monthly-futures tradingsymbol matching `expiry`'s
    month. CRUDEOIL + 2025-05-19 → CRUDEOIL25MAYFUT. Used as the
    underlying-spot proxy for commodities and as a sanity-check fallback
    for index/stock options when the spot ticker fails."""
    yy  = expiry.year % 100
    mon = _FUT_MONTH_CODES[expiry.month - 1]
    return f"{(underlying or '').upper()}{yy:02d}{mon}FUT"
