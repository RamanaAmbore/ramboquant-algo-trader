"""Market-context snapshot for `trade_fills.context` (JSONB) — CACHED data only.

Built at insert time by `trade_fills.attribute_and_store`. NO broker call and no
live fetch anywhere in this module: every field comes from a cache that already
exists in-process (ticker tick buffer, the route-level `positions` cache, the DB
`ohlcv_daily` store read `db_only`, `market_report`, `news_headlines`). A source
that is cold, stale or absent contributes `null`, never a guess.

Shape (v1), all keys always present:
  v                 1
  captured_at       ISO UTC — when this snapshot was assembled
  fill_lag_s        capture time minus the fill's own time (>= 0)
  quality           'live' | 'delayed' — copied from the fill (delayed once the
                    lag exceeds `DELAYED_AFTER_S`, or the broker gave no time)
  as_of             'fill' | 'capture' — 'capture' means every market quote
                    below was read AFTER the fill and is NOT the fill-time quote
  indices           {NIFTY|BANKNIFTY|SENSEX: {ltp, day_change_pct}} (null each)
  vix               {ltp, day_change_pct}
  underlying        {root, ltp, day_change_pct, source} | null
  instrument        {ltp, day_change_pct, oi, iv} | null
  position          {before, after, snapshot_age_s} | null (see `_position_block`)
  market_report_date  IST date of the newest stored market report | null
  news_ids          newest `NEWS_N` headline ids (the headline link) | []

No raw account id, and no masked account either, is ever written here: the row
already carries the masked `account_key`. The position block is derived from the
account's cached positions and is not keyed by account.

A failure anywhere degrades only that block (null). A failure of the whole
builder returns `None` contexts; the caller still writes the fill row.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

CONTEXT_VERSION = 1
DELAYED_AFTER_S = 60.0          # fill older than this at capture -> 'delayed' / as_of 'capture'
NEWS_N = 5
TICK_MAX_AGE_S = 120.0          # a cached tick older than this is stale -> null
_POSITIONS_MAX_AGE_S = 120.0    # a cached positions frame older than this is not used
_POSITIONS_TTL_S = 30           # positions route cache TTL (positions._TTL)

# (context key, ticker symbol, ohlcv exchange)
_INDICES = (("NIFTY", "NIFTY 50", "NSE"), ("BANKNIFTY", "NIFTY BANK", "NSE"),
            ("SENSEX", "SENSEX", "BSE"))
_VIX = ("INDIA VIX", "NSE")
# option/future root -> (ticker symbol, exchange) of its index spot
_ROOT_SPOT = {"NIFTY": ("NIFTY 50", "NSE"), "BANKNIFTY": ("NIFTY BANK", "NSE"),
              "FINNIFTY": ("NIFTY FIN SERVICE", "NSE"), "SENSEX": ("SENSEX", "BSE")}


def cache_age_s(key: str, ttl_seconds: int) -> Optional[float]:
    """Age of an in-process cache entry (seconds since it was stored), or None when
    the key was never cached. An expired entry is older than its TTL by an unknown
    amount: reported as `ttl + 1` so callers see "at least stale"."""
    from backend.api import cache as _cache
    entry = _cache._store.get(key)
    if not entry:
        return None
    remaining = entry[0] - time.monotonic()
    if remaining < 0:
        return float(ttl_seconds) + 1.0 - remaining
    return max(0.0, float(ttl_seconds) - remaining)


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f > 0 else None


def _fnum(v: Any) -> Optional[float]:
    """Signed float (day-change percentages can be negative), None when unusable."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _tick_age_s(ticker: Any, token: Optional[int]) -> Optional[float]:
    """Seconds since this token last ticked (wall clock on both ticker flavours), or
    None when unknown. Read-only: the in-process `_tick_age` map or the mmap slot table."""
    if token is None:
        return None
    ages = getattr(ticker, "_tick_age", None)
    if isinstance(ages, dict):
        ts = ages.get(int(token))
        return max(0.0, time.time() - ts) if ts else None
    opener = getattr(ticker, "_open_reader", None)
    reader = opener() if callable(opener) else None
    if reader is None:
        return None
    for tok, _lp, _pc, _av, ts_ns in reader.iter_active():
        if tok == int(token):
            return max(0.0, (time.time_ns() - ts_ns) / 1e9) if ts_ns else None
    return None


def _tick_ltp(sym: str) -> Optional[float]:
    """Latest cached tick for a tradingsymbol, or None when absent OR older than
    `TICK_MAX_AGE_S` (a dead ticker, or a closed segment's last tick, is not a quote of
    now: null, never presented as a market level). Never raises, never fetches."""
    try:
        from backend.brokers.kite_ticker import get_ticker
        ticker = get_ticker()
        ltp = _num(ticker.get_ltp_by_sym(sym))
        if ltp is None:
            return None
        age = _tick_age_s(ticker, ticker.get_token_for_sym(sym))
        return ltp if age is not None and age <= TICK_MAX_AGE_S else None
    except Exception:
        return None


async def _prev_close(sym: str, exchange: str, session_date: date) -> Optional[float]:
    """Last stored daily close strictly before `session_date` (DB `ohlcv_daily`,
    `db_only` — never a broker call)."""
    try:
        from backend.api.persistence.ohlcv_store import get_or_fetch_daily
        bars = await get_or_fetch_daily(sym, exchange, session_date - timedelta(days=14),
                                        session_date, db_only=True)
        prior = [b for b in (bars or []) if b.get("close") and str(b.get("date"))[:10] < session_date.isoformat()]
        return _num(prior[-1]["close"]) if prior else None
    except Exception:
        return None


def _pct(ltp: Optional[float], prev: Optional[float]) -> Optional[float]:
    return round((ltp / prev - 1.0) * 100.0, 3) if ltp and prev else None


async def _quote_block(sym: str, exchange: str, session_date: date) -> dict:
    ltp = _tick_ltp(sym)
    prev = await _prev_close(sym, exchange, session_date) if ltp else None
    return {"ltp": ltp, "day_change_pct": _pct(ltp, prev)}


async def _market_block(session_date: date) -> dict:
    """Index levels + VIX, once per batch."""
    indices = {k: await _quote_block(s, e, session_date) for k, s, e in _INDICES}
    return {"indices": indices, "vix": await _quote_block(_VIX[0], _VIX[1], session_date)}


async def _report_and_news(session) -> tuple[Optional[str], list[str]]:
    """(IST date of the newest market report, newest NEWS_N headline ids). Own short
    session on the same engine, so a failed SELECT can never poison the caller's
    transaction."""
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession
    from backend.api.models import MarketReport, NewsHeadline
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE
    rdate: Optional[str] = None
    news: list[str] = []
    try:
        async with AsyncSession(session.bind) as s:
            row = await s.get(MarketReport, 1)
            if row is not None and row.generated_at is not None:
                rdate = row.generated_at.astimezone(INDIAN_TIMEZONE).date().isoformat()
            news = [str(x) for x in (await s.execute(
                select(NewsHeadline.link).order_by(NewsHeadline.published_at.desc()).limit(NEWS_N)
            )).scalars().all()]
    except Exception as e:
        logger.warning("[TRADE-FILLS] context report/news unavailable (%s)", type(e).__name__)
    return rdate, news


def _positions_index(raw_account: str) -> tuple[dict[tuple, dict], Optional[float]]:
    """({(SYMBOL, product): {qty, last_price, day_change_pct, underlying_ltp}} for this account,
    snapshot age in s) from the cached positions frame; ({}, None) when cold/old."""
    from backend.api.cache import peek_stale
    from backend.shared.helpers.utils import mask_account
    age = cache_age_s("positions", _POSITIONS_TTL_S)
    resp = peek_stale("positions")
    if resp is None or age is None or age > _POSITIONS_MAX_AGE_S:
        return {}, None
    mine = {raw_account, mask_account(raw_account)}
    out: dict[str, dict] = {}
    for r in getattr(resp, "rows", None) or []:
        if getattr(r, "account", None) in mine:
            key = (str(r.tradingsymbol).upper(), str(getattr(r, "product", "")))
            cur = out.setdefault(key, {"qty": 0, "last_price": _num(r.last_price),
                                          "day_change_pct": getattr(r, "day_change_percentage", None),
                                          "underlying_ltp": _num(getattr(r, "underlying_ltp", None))})
            cur["qty"] += int(r.quantity or 0)
    return out, age


def _pkey(f: dict) -> tuple:
    return (f["symbol"].upper(), f.get("product") or "")


def _signed(f: dict) -> int:
    return int(f["quantity"]) * (1 if f["side"] == "BUY" else -1)


def _position_block(f: dict, snap: dict, age: Optional[float], pending: list[dict],
                    captured_at: datetime) -> Optional[dict]:
    """Position before/after this fill for its symbol.

    The cached frame was built `age` s before capture and reflects every fill up to
    that moment. Fills of this (account, symbol) newer than the frame (the ones in
    `pending`, i.e. this batch plus already-stored rows) are not in it, so the qty
    AT a fill = frame qty + signed qty of pending fills up to and including it.
    `after` is None-safe: returns None when no usable frame exists."""
    if age is None:
        return None
    built = captured_at - timedelta(seconds=age)
    base = (snap.get(_pkey(f)) or {}).get("qty")
    if base is None:
        base = 0 if snap else None
    if base is None:
        return None
    newer = [p for p in pending if p["filled_at"] > built]
    upto = sum(_signed(p) for p in newer if (p["filled_at"], p["trade_id"]) <= (f["filled_at"], f["trade_id"]))
    after = base + upto
    return {"before": after - _signed(f), "after": after, "snapshot_age_s": round(age, 1)}


def _instrument_block(f: dict, snap: dict) -> dict:
    from backend.api.cache import peek
    row = snap.get(_pkey(f)) or {}
    ltp = _tick_ltp(f["symbol"]) or row.get("last_price")
    q = peek(f"quote_single:{f['exchange'].upper()}:{f['symbol'].upper()}")
    q = q if isinstance(q, dict) else {}
    return {"ltp": ltp, "day_change_pct": _fnum(row.get("day_change_pct")),
            "oi": _num(q.get("oi")), "iv": _num(q.get("iv"))}


async def _underlying_block(f: dict, snap: dict, session_date: date) -> Optional[dict]:
    from backend.api.algo.derivatives import parse_tradingsymbol
    parsed = parse_tradingsymbol(f["symbol"])
    if not parsed:
        return None
    root = str(parsed.get("root") or "")
    spot = _ROOT_SPOT.get(root)
    if spot:
        q = await _quote_block(spot[0], spot[1], session_date)
        return {"root": root, **q, "source": "index_tick"}
    ul = (snap.get(_pkey(f)) or {}).get("underlying_ltp")
    return {"root": root, "ltp": ul, "day_change_pct": None, "source": "positions_cache"} if ul else None


async def _stored_pending(session, broker: str, masked: str, symbols: set[str], since: datetime) -> list[dict]:
    """Already-stored fills of these symbols newer than the positions frame."""
    from sqlalchemy import select
    from backend.api.models_trade_fills import TradeFill
    try:
        rows = (await session.execute(select(TradeFill).where(
            TradeFill.broker == broker, TradeFill.account_key == masked,
            TradeFill.symbol.in_(sorted(symbols)), TradeFill.filled_at > since))).scalars().all()
    except Exception:
        return []
    return [{"symbol": r.symbol, "product": r.product, "side": r.side, "quantity": int(r.quantity),
             "trade_id": r.trade_id,
             "filled_at": r.filled_at if r.filled_at.tzinfo else r.filled_at.replace(tzinfo=timezone.utc)}
            for r in rows]


async def build_contexts(session, broker: str, raw_account: str, masked: str,
                         fills: list[dict]) -> list[Optional[dict]]:
    """One context per fill (same order). Never raises: any failure yields None
    contexts and a masked WARNING."""
    if not fills:
        return []
    try:
        captured_at = datetime.now(timezone.utc)
        sdate = fills[-1]["session_date"]
        market = await _market_block(sdate)
        rdate, news = await _report_and_news(session)
        snap, age = _positions_index(raw_account)
        stored: list[dict] = []
        if age is not None:
            built = captured_at - timedelta(seconds=age)
            stored = await _stored_pending(session, broker, masked, {f["symbol"] for f in fills}, built)
        out: list[Optional[dict]] = []
        for f in fills:
            out.append(await _one(f, captured_at, market, rdate, news, snap, age, stored, fills))
        return out
    except Exception as e:
        logger.warning("[TRADE-FILLS] context build failed for %s (%s)", masked, type(e).__name__)
        return [None] * len(fills)


async def _one(f: dict, captured_at: datetime, market: dict, rdate: Optional[str], news: list[str],
               snap: dict, age: Optional[float], stored: list[dict], batch: list[dict]) -> Optional[dict]:
    try:
        lag = max(0.0, (captured_at - f["filled_at"]).total_seconds())
        delayed = f.get("quality") == "delayed" or lag > DELAYED_AFTER_S
        pending = [p for p in (*stored, *batch) if _pkey(p) == _pkey(f)]
        return {
            "v": CONTEXT_VERSION, "captured_at": captured_at.isoformat(), "fill_lag_s": round(lag, 1),
            "quality": "delayed" if delayed else "live", "as_of": "capture" if delayed else "fill",
            **market,
            "underlying": await _underlying_block(f, snap, f["session_date"]),
            "instrument": _instrument_block(f, snap),
            "position": _position_block(f, snap, age, pending, captured_at),
            "market_report_date": rdate, "news_ids": news,
        }
    except Exception as e:
        logger.warning("[TRADE-FILLS] context for one fill failed (%s)", type(e).__name__)
        return None
