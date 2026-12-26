"""Day change from a broker quote's ``ohlc.close`` (#74, DRV-17).

One spelling of the computation that the quote batch, the LKG payload and the
watchlist quote row each carried as an identical copy. Display-only quote
surfaces: this is NOT the position/holding Day P&L reference price, which is
``daily_book.ltp`` (see docs/reference/nav-pnl.md).

Null vs 0 is deliberately NOT unified; each caller keeps what it had:

* ``close_or_none``: quote batch, LKG payload, watchlist quote. No close
  (missing, None, 0, "0") is ``None``; a non-numeric value raises.
* ``close_or_zero``: movers. No close is ``0.0`` and the caller skips the row.
* ``day_change``: change and change % are ``0.0`` (never null) when either
  price is missing. The frontend shows a blank for the same case from its own
  derivation; the wire value stays 0.0.
* Not migrated: ``options_quote_helpers._prev_close_from_quote`` returns
  ``0.0`` for the string "0" and ``None`` for a non-numeric close, so it is
  not the same function. ``watchlist.py`` session movers price off the price
  resolver, not the raw quote. Broker-layer copies belong to that layer.
"""
from __future__ import annotations

from typing import Mapping, Optional


def close_or_none(ohlc: Mapping) -> Optional[float]:
    """Previous close from an ``ohlc`` block; ``None`` when absent or zero."""
    return float(ohlc.get("close") or 0.0) or None


def close_or_zero(ohlc: Mapping) -> float:
    """Previous close from an ``ohlc`` block; ``0.0`` when absent or zero."""
    return float(ohlc.get("close") or 0.0)


def day_change(ltp: float, close: Optional[float]) -> tuple[float, float]:
    """``(change, change_pct)`` of ``ltp`` against ``close``; ``(0.0, 0.0)``
    when the close is missing, ``change`` 0.0 when the ltp is missing."""
    change = (ltp - close) if (close and ltp) else 0.0
    chg_pct = (change / close * 100.0) if close else 0.0
    return change, chg_pct
