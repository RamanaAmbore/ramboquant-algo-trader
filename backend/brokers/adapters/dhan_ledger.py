"""Dhan ledger aggregation and date/segment helpers.

Extracted verbatim from ``dhan.py`` (no behaviour change). ``dhan.py`` re-exports
every name.
"""
from __future__ import annotations

from typing import Any

from backend.brokers.adapters.dhan_normalizers import _dhan_num
from backend.brokers.adapters.dhan_symbols import _DHAN_SEGMENT_TO_EXCHANGE
from backend.shared.exchanges import segment_for_exchange


def _call_dhan_ledger_raw(sdk_handle: Any, method_name: str, from_date: str, to_date: str) -> Any:
    """Invoke the Dhan ledger SDK method on a live SDK handle or proxy.

    Accepts both the raw dhanhq SDK handle and a _DhanSDKProxy — both
    respond to __getattr__ and return a callable. Tries kwarg form first
    (documented v2 signature); falls back to positional if the SDK raises
    TypeError. Returns raw response or None."""
    fn = getattr(sdk_handle, method_name)
    try:
        return fn(from_date=from_date, to_date=to_date)
    except TypeError:
        return fn(from_date, to_date)


def _dhan_ledger_aggregate(entries: list) -> list:
    """Group ledger entries by (date, segment) and return summary rows."""
    from collections import defaultdict
    from datetime import date as _date  # noqa: F401 — used by _parse_dhan_date return type
    groups: dict = defaultdict(lambda: {
        "debits": 0.0, "credits": 0.0,
        "open_runbal": None, "close_runbal": None, "raw": [],
    })
    for e in entries:
        d = _parse_dhan_date(e.get("voucherdate"))
        if d is None:
            continue
        seg = _dhan_exchange_to_segment(e.get("exchange") or "")
        try:
            debit  = _dhan_num(e.get("debit"))
            credit = _dhan_num(e.get("credit"))
            runbal = _dhan_num(e.get("runbal"))
        except (TypeError, ValueError):
            continue
        g = groups[(d, seg)]
        g["debits"]  += debit
        g["credits"] += credit
        if g["open_runbal"] is None:
            g["open_runbal"] = runbal
        g["close_runbal"] = runbal
        g["raw"].append(e)

    out: list[dict] = []
    for (d, seg), g in groups.items():
        close_bal = g["close_runbal"]
        net_move  = g["credits"] - g["debits"]
        out.append({
            "date":            d,
            "segment":         seg,
            "cash_available":  close_bal,
            "opening_balance": (close_bal - net_move if close_bal is not None
                                else g["open_runbal"]),
            "debits":          g["debits"],
            "realised_m2m":    net_move,
            "net":             close_bal,
            "payload":         {"entries": g["raw"]},
        })
    out.sort(key=lambda r: r["date"], reverse=True)
    return out


def _parse_dhan_date(s: Any):
    """Parse a Dhan ledger `voucherdate` string into a `datetime.date`.

    Handles three formats, tried in this order:
    - DD/MM/YYYY — the documented Dhan v2 API format. Not actually seen
      on any real `ledger_entries_raw()` response as of 2026-11-30 (see
      below), but kept in case another Dhan date field, or a future
      SDK version, really does use it.
    - YYYY-MM-DD / ISO datetime.
    - "MMM DD, YYYY" (e.g. "Jun 25, 2026", "Jan 01, 1970") — the format
      CONFIRMED live on the real `ledger_entries_raw()` response,
      2026-11-30, via two live probes against prod Dhan accounts:
      DH3747 April 2026 (the "OPENING BALANCE"/"CLOSING BALANCE"
      sentinel rows, both dated the placeholder "Jan 01, 1970") and
      DH6847 June 2026 (real "Trades Executed" rows, e.g. "Jun 25,
      2026", "Jun 23, 2026"). Every real `voucherdate` value observed
      so far has used this format, not DD/MM/YYYY.

    Returns None on a shape mismatch — the caller skips that ledger
    entry rather than crashing the whole pull."""
    from datetime import date as _date, datetime as _dt
    if not s:
        return None
    s = str(s).strip()
    # DD/MM/YYYY
    if "/" in s:
        try:
            dd, mm, yy = s.split("/")
            return _date(int(yy), int(mm), int(dd))
        except (ValueError, IndexError):
            return None
    # ISO date or datetime
    try:
        return _dt.fromisoformat(s[:10]).date()
    except ValueError:
        pass
    # "MMM DD, YYYY" (e.g. "Jun 25, 2026") — confirmed live on
    # ledger_entries_raw(), 2026-11-30.
    try:
        return _dt.strptime(s, "%b %d, %Y").date()
    except ValueError:
        return None


# Map Dhan's per-exchange segment codes to our daily_book.segment
# vocabulary ('equity' / 'commodity'). Anything unrecognised collapses
# to 'equity' (the safest default — equity wallet covers NSE / BSE
# cash + F&O + CDS for almost every operator).
# Derived from the canonical exchange registry via `_DHAN_SEGMENT_TO_EXCHANGE`
# (Dhan segment code -> Kite exchange -> registry segment).
_DHAN_SEGMENT_MAP = {
    _seg: (segment_for_exchange(_ex) or "equity")
    for _seg, _ex in _DHAN_SEGMENT_TO_EXCHANGE.items()
    if not _seg.startswith("IDX")
}


def _dhan_exchange_to_segment(exchange: str) -> str:
    key = (exchange or "").upper()
    if key in _DHAN_SEGMENT_MAP:
        return _DHAN_SEGMENT_MAP[key]
    return segment_for_exchange(key) or "equity"
