"""msgspec request/response schemas for the quote, batch-quote and sparkline routes.

Extracted verbatim from backend/api/routes/quote.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations

from typing import Optional
import msgspec


class DepthLevel(msgspec.Struct):
    price: float
    quantity: int
    orders: int = 0

class QuoteResponse(msgspec.Struct):
    tradingsymbol: str
    exchange: str
    ltp: float
    tick_size: float
    bid: Optional[float] = None
    ask: Optional[float] = None
    depth_buy: list[DepthLevel] = []
    depth_sell: list[DepthLevel] = []
    volume: int = 0
    # 2026-12-16: a failed/empty broker read must never look like data.
    # `stale=True` + `error` tell the caller "ltp/depth here are NOT a live
    # read — keep your last good quote". Defaults keep old clients working.
    error: Optional[str] = None
    stale: bool = False

class BatchQuoteRow(msgspec.Struct):
    exchange: str
    tradingsymbol: str
    ltp: float = 0.0
    bid: Optional[float] = None
    ask: Optional[float] = None
    open: Optional[float] = None   # Today's open (first traded price)
    close: Optional[float] = None  # Yesterday's close (used to compute day_change)
    change: float = 0.0
    change_pct: float = 0.0
    volume: int = 0
    # Open interest — only meaningful for F&O symbols. Kite's quote()
    # returns `oi` on futures + options responses (0 / absent on cash
    # equities). Surfaced on /pulse so the operator can read liquidity
    # alongside LTP without opening a separate chain view.
    oi: int = 0
    stale: bool = False
    price_estimated: bool = False  # #141: older stored price / pre-open indicative

class BatchQuoteRequest(msgspec.Struct):
    """Body: {keys: ["NSE:NIFTY 50", "MCX:GOLD26JUNFUT", ...]}"""
    keys: list[str]

class BatchQuoteResponse(msgspec.Struct):
    refreshed_at: str
    items: list[BatchQuoteRow]
    # ISO-8601 UTC timestamp of the snapshot that was returned.
    # Non-null only when serving a persisted off-hours snapshot so the
    # frontend can show a staleness hint instead of a live label.
    as_of: Optional[str] = None

class SparklineSymbol(msgspec.Struct):
    tradingsymbol: str
    exchange: str

class SparklineRequest(msgspec.Struct):
    symbols: list[SparklineSymbol]
    days: int = 5

class SparklineResponse(msgspec.Struct):
    data: dict[str, list[float]]   # tradingsymbol → [close1, …, closeN] oldest first
    refreshed_at: str
    # ISO-8601 UTC timestamp of the snapshot that was returned.
    # Non-null only when all requested exchanges were closed and no
    # live LTP was appended — so the frontend can label the data
    # "as of <time>" instead of showing a live indicator.
    as_of: Optional[str] = None
