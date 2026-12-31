"""Watchlist quote-row building helpers (EOD fallback, depth, OHLC).
Extracted verbatim from `routes/watchlist.py` (no behaviour change); the
facade re-exports every name and keeps `_fetch_quotes`."""

from typing import Optional

from backend.api.database import async_session
from backend.api.helpers.day_change import close_or_none, day_change
from backend.api.models import WatchlistItem
from backend.api.routes.watchlist_schemas import WatchlistQuote
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

def _eod_rows_to_map(
    rows: list,
    want: set,
) -> dict[tuple[str, str], dict]:
    """Convert raw SQL rows from ohlcv_daily into a ``{(sym, exch): {...}}``
    dict, filtering to only the ``(sym, exch)`` pairs in ``want``."""
    out: dict[tuple[str, str], dict] = {}
    for r in rows:
        key = (str(r[0]), str(r[1]))
        if key not in want:
            continue
        out[key] = {
            "open":   float(r[2]) if r[2] is not None else None,
            "high":   float(r[3]) if r[3] is not None else None,
            "low":    float(r[4]) if r[4] is not None else None,
            "close":  float(r[5]) if r[5] is not None else None,
            "volume": int(r[6])   if r[6] is not None else 0,
        }
    return out

async def _eod_fallback_map(
    pairs: list[tuple[str, str]],
) -> dict[tuple[str, str], dict]:
    """Read most-recent OHLCV bar per (symbol, exchange) from the
    ohlcv_daily store/table. Returns {(sym, exch): {ltp, close, open,
    high, low, volume}} where ltp = the last available close (a
    sensible cold-mount placeholder until a live quote lands).

    Used by `_fetch_quotes` to fill in zero/stale broker responses so
    the Pulse Pinned + Watch grids paint with yesterday's EOD prices
    on cold mount instead of an empty 0. Operator goal: "every
    relevant truth should go through the cycle".
    """
    if not pairs:
        return {}
    # Use two flat-array params instead of a composite-row ANY (which
    # asyncpg can't bind). We fetch by symbol IN-list then filter by
    # exchange in Python — over-fetches a bit when symbols span
    # exchanges but keeps the SQL portable + the asyncpg codec happy.
    # Slice AQ caught the prior version silently returning {} for every
    # call because ANY((symbol, exchange) = ANY(:pairs)) raised on
    # parameter bind.
    from sqlalchemy import text as _sql_text
    sql = _sql_text("""
        SELECT DISTINCT ON (symbol, exchange)
               symbol, exchange, open, high, low, close, volume
        FROM ohlcv_daily
        WHERE symbol = ANY(:syms)
        ORDER BY symbol, exchange, date DESC
    """)
    syms = sorted({p[0] for p in pairs})
    want = set(pairs)
    try:
        async with async_session() as session:
            result = await session.execute(sql, {"syms": syms})
            rows = result.fetchall()
    except Exception as exc:
        logger.warning(f"watchlist EOD fallback query failed: {exc}")
        return {}
    return _eod_rows_to_map(rows, want)

async def _batch_broker_quotes(distinct_keys: list[str]) -> dict:
    """At most one `broker.quote()` call for every distinct key. Returns `{}` on
    broker failure so the caller can fall back to EOD data."""
    from backend.api.helpers.quote_gateway import gateway_quote
    from backend.brokers.registry import get_market_data_broker

    if not distinct_keys:
        return {}
    try:
        return await gateway_quote(get_market_data_broker(), distinct_keys, None, "watchlist",
                                   strict=True, max_age_s=2.0)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Watchlist quote fetch failed: {exc}")
        return {}

def _collect_watchlist_eod_pairs(
    items: list[WatchlistItem],
    key_map: dict[int, tuple[str, str]],
    quote_data: dict,
) -> list[tuple[str, str]]:
    """Return `(sym, exchange)` pairs that the broker missed so the caller
    can look up prior-close data from `ohlcv_daily`."""
    eod_pairs: list[tuple[str, str]] = []
    for it in items:
        broker_key, quote_sym = key_map[it.id]
        q = quote_data.get(broker_key) or {}
        if not q or not float(q.get("last_price") or 0.0):
            eod_pairs.append((quote_sym.upper().strip(), it.exchange.upper().strip()))
    return eod_pairs

def _extract_depth_bid_ask(
    depth: dict,
) -> tuple[Optional[float], Optional[float]]:
    """Pull best bid / best ask from a Kite-style depth block. Returns
    `(None, None)` when the book is empty or the top-of-book price is 0."""
    buys  = depth.get("buy") or []
    sells = depth.get("sell") or []
    bid   = float(buys[0]["price"])  if buys  and (buys[0].get("price") or 0)  else None
    ask   = float(sells[0]["price"]) if sells and (sells[0].get("price") or 0) else None
    return bid, ask

def _apply_watchlist_eod_substitution(
    ltp: float,
    close: Optional[float],
    ohlc: dict,
    eod: Optional[dict],
) -> tuple[float, Optional[float]]:
    """Fill missing LTP / close / OHLC from ohlcv_daily's most recent bar.
    The stale flag stays TRUE upstream — the frontend marks the row
    accordingly. Returns the potentially-updated `(ltp, close)`."""
    if not eod:
        return ltp, close
    if not ltp:   ltp   = float(eod.get("close") or 0.0)
    if not close: close = eod.get("close")
    if not ohlc.get("open"):  ohlc.setdefault("open",  eod.get("open"))
    if not ohlc.get("high"):  ohlc.setdefault("high",  eod.get("high"))
    if not ohlc.get("low"):   ohlc.setdefault("low",   eod.get("low"))
    return ltp, close

def _watchlist_quote_ohlc(
    ohlc: dict,
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Unpack open/high/low from an OHLC dict, returning ``None`` for missing
    or zero values so the frontend knows to leave the cell blank."""
    open_ = float(ohlc["open"]) if ohlc.get("open") else None
    high  = float(ohlc["high"]) if ohlc.get("high") else None
    low   = float(ohlc["low"])  if ohlc.get("low")  else None
    return open_, high, low

def _resolve_watchlist_quote_prices(
    quote_sym: str,
    it_exchange: str,
    q: dict,
    eod_map: dict,
) -> tuple[float, Optional[float], dict, Optional[float], Optional[float], bool]:
    """Parse broker quote and apply EOD fallback when the broker returned
    nothing. Returns ``(ltp, close, ohlc, bid, ask, is_stale)``."""
    ltp   = float(q.get("last_price") or 0.0)
    ohlc  = q.get("ohlc") or {}
    close = close_or_none(ohlc)
    bid, ask = _extract_depth_bid_ask(q.get("depth") or {})
    is_stale = not q or not ltp
    eod = eod_map.get((quote_sym.upper().strip(), it_exchange.upper().strip())) if is_stale else None
    ltp, close = _apply_watchlist_eod_substitution(ltp, close, ohlc, eod)
    return ltp, close, ohlc, bid, ask, is_stale

def _build_watchlist_quote_row(
    it: WatchlistItem,
    broker_key: str,
    quote_sym: str,
    quote_data: dict,
    eod_map: dict,
) -> WatchlistQuote:
    """Per-item WatchlistQuote build. Mirrors the row-shape used by the
    frontend grid; EOD data substitutes for a cold-mount / broker miss."""
    q = quote_data.get(broker_key) or {}
    ltp, close, ohlc, bid, ask, is_stale = _resolve_watchlist_quote_prices(
        quote_sym, it.exchange, q, eod_map,
    )
    change, chg_pct = day_change(ltp, close)
    open_, high, low = _watchlist_quote_ohlc(ohlc)
    return WatchlistQuote(
        item_id=it.id,
        tradingsymbol=it.tradingsymbol,
        quote_symbol=quote_sym,
        exchange=it.exchange,
        ltp=ltp,
        bid=bid, ask=ask,
        open=open_, high=high, low=low,
        close=close,
        change=change, change_pct=chg_pct,
        volume=int(q.get("volume") or 0),
        stale=is_stale,
    )
