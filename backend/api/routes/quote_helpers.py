"""Pure quote / batch-quote helpers: scalar parsing, depth levels, LKG row building, live row building, key normalisation.

Extracted verbatim from backend/api/routes/quote.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations

from typing import Optional
from backend.shared.exchanges import SPARKLINE_EXCHANGES as _SPARKLINE_EXCHANGES
import asyncio
from backend.shared.helpers.ramboq_logger import get_logger
from backend.api.helpers.day_change import close_or_none, day_change
from backend.api.routes.quote_schemas import BatchQuoteRow, DepthLevel

logger = get_logger("backend.api.routes.quote")


def _extract_top_price(side: list | None) -> float | None:
    """Extract the top-of-book price from one side of a depth payload.
    Returns None when the side is empty or the top row has no positive
    price. Wraps price coercion so callers can stay linear.
    """
    if not side:
        return None
    top = side[0] or {}
    price = top.get("price") or 0
    if not price:
        return None
    try:
        return float(price)
    except (TypeError, ValueError):
        return None

def _qt_parse_quote_scalars(q: dict) -> "tuple[float, float | None, float | None, int, int]":
    """Extract (ltp, close, open_, vol, oi) scalars from a raw broker quote dict."""
    ohlc = q.get("ohlc") or {}
    ltp   = float(q.get("last_price") or 0.0)
    close = close_or_none(ohlc)
    open_ = float(ohlc.get("open")  or 0.0) or None
    vol   = int(q.get("volume") or 0)
    oi    = int(q.get("oi") or 0)
    return ltp, close, open_, vol, oi

def _build_lkg_payload_from_quote(q: dict) -> dict:
    """Build the record_good_quote payload dict from a raw broker quote.
    Pure — no cache writes. Callers handle both LTP + quote persistence.
    """
    _ltp, _close, _open, _vol, _oi = _qt_parse_quote_scalars(q)
    _change, _chg_pct = day_change(_ltp, _close)
    depth = q.get("depth") or {}
    return {
        "last_price": _ltp,
        "open":       _open,
        "close":      _close,
        "volume":     _vol,
        "oi":         _oi,
        "change":     _change,
        "change_pct": _chg_pct,
        "bid":        _extract_top_price(depth.get("buy")),
        "ask":        _extract_top_price(depth.get("sell")),
    }

def _persist_one_closed_hours_quote(bkey: str, q: dict) -> bool:
    """Persist one broker quote payload into the LKG cache. Returns True
    on success, False when the payload was empty or malformed. Silently
    swallows per-symbol errors so a bad row can't derail the whole warm.
    """
    if not q:
        return False
    try:
        from backend.brokers.broker_apis import (
            record_good_ltp, record_good_quote, is_dead_quote,
        )
        exch_only, sym_only = bkey.split(":", 1) if ":" in bkey else ("", bkey)
        payload = _build_lkg_payload_from_quote(q)
        _ltp = payload.pop("last_price")
        if is_dead_quote(_ltp, payload.get("close"), payload.get("volume"),
                         payload.get("bid"), payload.get("ask")):
            return False  # never persist a dead (no-evidence) quote as LKG
        if _ltp > 0:
            record_good_ltp(sym_only, _ltp, exchange=exch_only or None)
        record_good_quote(sym_only, payload, exchange=exch_only or None)
        return True
    except Exception:
        return False

def _exchanges_from_keys(keys: list[str]) -> set[str]:
    """Extract the set of exchange codes from 'EXCHANGE:SYMBOL' keys."""
    out: set[str] = set()
    for k in keys:
        if ":" in k:
            out.add(k.split(":", 1)[0].upper())
    return out

def _qt_is_seg_open(seg_cfg: dict, exch_upper: str, now, fetch_holidays) -> "bool | None":
    """Check whether a single segment config covers *exch_upper* and is currently open.

    Returns True (open), False (segment matches but closed), or None (segment
    does not cover this exchange — caller should skip).

    2026-10-20 fix (Defect 2 unification) — the open-check itself now
    delegates to `_segment_is_open()` (same canonical helper
    `is_any_segment_open()` uses) instead of a direct `is_market_open()`
    call that never passed `sessions=`/`evening_open_on_holidays=`. The
    exchange-membership matching above (exclusive to this call site —
    `_segment_is_open` has no equivalent) is unchanged. The `fetch_holidays`
    parameter is kept for signature stability; `_segment_is_open` does its
    own (separately cached) fetch internally.
    """
    from backend.shared.helpers.date_time_utils import _segment_is_open

    seg_exch = (seg_cfg.get("holiday_exchange") or "NSE").upper()
    seg_exchanges = [e.upper() for e in (seg_cfg.get("exchanges") or [seg_exch])]
    if exch_upper not in seg_exchanges and exch_upper != seg_exch:
        return None  # not a match for this exchange
    from backend.api.helpers.segment_cfg import segment_cfg_for_exchange
    seg_cfg = segment_cfg_for_exchange(exch_upper) or seg_cfg  # CDS/BCD: currency_hours
    return _segment_is_open(seg_cfg, now, exchange=exch_upper)

async def _qt_slow_walk_token(broker, sym: str, order: list) -> "int | None":
    """Slow-path broker.instruments() walk across *order* exchange list.

    Called when the day-cached token map is cold or empty. Returns the first
    matching instrument_token or None when no match is found.
    """
    for ex in order:
        try:
            insts = await asyncio.to_thread(broker.instruments, ex) or []
        except Exception:
            continue
        for inst in insts:
            if str(inst.get("tradingsymbol") or "").upper() == sym:
                return int(inst["instrument_token"])
    return None

def _qt_fetch_full_quote(
    broker,
    broker_key: str,
) -> "tuple[float, int, list[DepthLevel], list[DepthLevel], float | None, float | None]":
    """Fetch full quote depth for one broker key.

    Returns (ltp, volume, depth_buy, depth_sell, bid, ask).
    Raises on any broker error — caller catches and falls back.
    """
    full = broker.quote([broker_key]).get(broker_key) or {}
    ltp    = float(full.get("last_price") or 0.0)
    volume = int(full.get("volume") or 0)
    depth  = full.get("depth") or {}
    db     = _parse_depth_levels(depth.get("buy"))
    ds     = _parse_depth_levels(depth.get("sell"))
    bid    = db[0].price if db else None
    ask    = ds[0].price if ds else None
    return ltp, volume, db, ds, bid, ask

def _normalize_batch_keys(raw_keys: list[str]) -> list[str]:
    """Deduplicate, strip, filter to 'EXCHANGE:SYMBOL' shape, cap at 300."""
    seen: set[str] = set()
    out: list[str] = []
    for k in (raw_keys or []):
        k = k.strip()
        if k and ":" in k and k not in seen:
            seen.add(k)
            out.append(k)
    return out[:300]

def _qt_lkg_ltp_snap(
    sym: str, resolved_sym: str, get_last_good_ltp_ts, get_last_good_quote_ts,
    exch: "Optional[str]" = None, resolved_exch: "Optional[str]" = None,
) -> "tuple[float, dict, Optional[float]]":
    """Fetch LKG ltp + snapshot dict + real capture timestamp for *sym*,
    trying *resolved_sym* first.

    *get_last_good_ltp_ts* / *get_last_good_quote_ts* are expected to be
    the `_with_ts` cache accessors (`broker_apis.get_last_good_ltp_with_ts`
    / `get_last_good_quote_with_ts`), returning `(value, unix_ts) | None`.

    The returned `captured_at` (unix seconds, UTC) is the OLDER of the
    ltp cache entry's and the snapshot cache entry's own capture times —
    same "never claim fresher than the stalest contributing source" rule
    applied at the batch level in `_serve_closed_hours_batch`, since the
    row's close/change/volume/oi fields can have been captured at a
    different moment than its ltp. Falls back to whichever single source
    actually has data when only one of the two was found. It is `None`
    only when neither `sym` nor `resolved_sym` has ever been recorded in
    either cache (cold cache) — a timestamp is never fabricated.
    """
    # LKG entries are keyed "EXCH:SYM" so an NCO shadow contract can never
    # serve (or be served as) the MCX contract of the same tradingsymbol.
    def _scoped(s_: str, e_: "Optional[str]") -> str:
        return f"{e_.upper()}:{s_}" if e_ else s_

    candidates = (_scoped(resolved_sym, resolved_exch or exch), _scoped(sym, exch))
    ltp = 0.0
    ltp_ts: Optional[float] = None
    for candidate in candidates:
        hit = get_last_good_ltp_ts(candidate, max_age_s=86400.0)
        if hit is not None:
            ltp, ltp_ts = hit
            break

    snap: dict = {}
    snap_ts: Optional[float] = None
    for candidate in candidates:
        hit = get_last_good_quote_ts(candidate, max_age_s=86400.0)
        if hit is not None:
            snap, snap_ts = hit
            break

    if ltp_ts is not None and snap_ts is not None:
        captured_at = min(ltp_ts, snap_ts)
    else:
        captured_at = ltp_ts if ltp_ts is not None else snap_ts
    return ltp, snap, captured_at

def _qt_build_lkg_row(
    k: str, key_map, get_last_good_ltp_ts, get_last_good_quote_ts
) -> "tuple[BatchQuoteRow, Optional[float]] | None":
    """Build a stale BatchQuoteRow from LKG cache for key *k*.

    Returns `(row, captured_at)` — `captured_at` is the real unix
    timestamp the row's data was captured at (`None` on a cold cache,
    never fabricated). Returns `None` (not a tuple) when *k* cannot be
    split into exchange:symbol.
    """
    try:
        exch, sym = k.split(":", 1)
    except ValueError:
        return None
    broker_key = key_map.input_to_broker.get(k, k)
    resolved_exch, resolved_sym = broker_key.split(":", 1) if ":" in broker_key else (exch, sym)
    ltp, snap, captured_at = _qt_lkg_ltp_snap(
        sym, resolved_sym, get_last_good_ltp_ts, get_last_good_quote_ts,
        exch=exch, resolved_exch=resolved_exch,
    )
    row = BatchQuoteRow(
        exchange=exch, tradingsymbol=sym,
        ltp=ltp,
        bid=snap.get("bid"),
        ask=snap.get("ask"),
        open=snap.get("open"),
        close=snap.get("close"),
        change=float(snap.get("change") or 0.0),
        change_pct=float(snap.get("change_pct") or 0.0),
        volume=int(snap.get("volume") or 0),
        oi=int(snap.get("oi") or 0),
        stale=True,
    )
    return row, captured_at

def _extract_bid_ask(q: dict) -> tuple["Optional[float]", "Optional[float]"]:
    """Extract best bid and ask from a broker.quote() response dict.

    Returns (bid, ask) — both None when depth is absent or has zero price.
    """
    depth = q.get("depth") or {}
    buys  = depth.get("buy") or []
    sells = depth.get("sell") or []
    bid = float(buys[0]["price"])  if buys  and (buys[0].get("price") or 0)  else None
    ask = float(sells[0]["price"]) if sells and (sells[0].get("price") or 0) else None
    return bid, ask

def _qt_live_change(ltp: float, close: "float | None") -> "tuple[float, float]":
    """Compute absolute change and change-pct from ltp and previous close."""
    return day_change(ltp, close)

def _qt_is_dead_live_quote(ltp, close, vol, bid, ask) -> bool:
    """Dead-quote rule for the LIVE batch path (only reached when at least
    one requested segment is open; the all-closed case is served from LKG
    before this runs, so pre-open / closed-segment rows keep today's
    behaviour).

    Dead = ltp == close AND volume == 0 AND no bid AND no ask. Deliberately
    the full conjunction: illiquid-but-live options legitimately have volume
    0 and one-sided (or no-trade-yet) depth, but they either show a bid/ask
    or have an ltp that differs from close. Requiring ltp==close with empty
    depth matches the NCO shadow-contract shape without blanking real
    far-month options. Delegates to `broker_apis.is_dead_quote`."""
    try:
        from backend.brokers.broker_apis import is_dead_quote
        return is_dead_quote(ltp, close, vol, bid, ask)
    except Exception:
        return False

def _build_live_batch_row(k: str, quote_data: dict, key_map) -> "BatchQuoteRow":
    """Build one BatchQuoteRow from the broker.quote() response dict.

    Returns a stale=True row with ltp=0 when the broker had no data for the key.
    """
    exch, sym = k.split(":", 1)
    broker_key = key_map.input_to_broker.get(k, k)
    q = quote_data.get(broker_key) or {}
    ltp, close, open_, vol, oi = _qt_parse_quote_scalars(q)
    bid, ask = _extract_bid_ask(q)
    change, chg_pct = _qt_live_change(ltp, close)
    return BatchQuoteRow(
        exchange=exch, tradingsymbol=sym,
        ltp=ltp, bid=bid, ask=ask, open=open_, close=close,
        change=change, change_pct=chg_pct,
        volume=vol,
        oi=oi,
        stale=(not q) or _qt_is_dead_live_quote(ltp, close, vol, bid, ask),
    )

def _qt_broker_token_map(broker) -> "dict[tuple[str, str], int]":  # type: ignore[no-untyped-def]
    """Fetch {(tradingsymbol, exchange) → token} from broker.instruments.

    Walks all sparkline exchanges. Called by _get_today_token_map on cache miss.
    Build outside any lock — broker.instruments calls are slow (~500 kB each).
    """
    new_map: dict[tuple[str, str], int] = {}
    for exch in _SPARKLINE_EXCHANGES:
        try:
            rows = broker.instruments(exch) or []
            if not rows:
                logger.warning(
                    f"_get_today_token_map: {exch} returned 0 instruments from broker "
                    "(BSE-only symbols on this exchange will not get live LTP)"
                )
                continue
            for row in rows:
                ts  = row.get("tradingsymbol")
                tok = row.get("instrument_token")
                if ts and tok:
                    new_map[(str(ts).upper(), exch)] = int(tok)
        except Exception as _exc:
            logger.warning(f"_get_today_token_map: {exch} instruments fetch failed: {_exc}")
    return new_map

def _exchange_walk_order(exch: str) -> list[str]:
    """Priority-ordered exchange walk for token resolution.

    Equity (NSE/BSE): pair the companion exchange immediately so a BSE-only
    symbol is found on the first fallback without walking derivatives exchanges.
    All others: start with the requested exchange then walk the remaining list.
    """
    from backend.shared.exchanges import SPARKLINE_EXCHANGES as _SPK
    if exch in ("NSE", "BSE"):
        companion = "BSE" if exch == "NSE" else "NSE"
        return [exch, companion] + [e for e in _SPK if e not in (exch, companion)]
    # A lower-priority commodity exchange (NCO) lists the SAME tradingsymbols
    # as MCX with dead quotes. Walk the higher-priority listing first so the
    # token registered via subscribe_with_sym(tok, sym) for a collided symbol
    # is always the MCX one, never the NCO shadow contract.
    from backend.shared.exchanges import COMMODITY_EXCHANGES, exchange_priority_rank
    ahead: list[str] = []
    if exch in COMMODITY_EXCHANGES:
        ahead = sorted(
            (e for e in COMMODITY_EXCHANGES
             if e != exch and exchange_priority_rank(e) < exchange_priority_rank(exch)),
            key=exchange_priority_rank,
        )
    return ahead + [exch] + [
        e for e in _SPK if e != exch and e not in ahead
    ]

def _parse_depth_levels(side: list | None) -> list["DepthLevel"]:
    """Parse one side of a broker depth payload into a list of DepthLevel structs.

    Iterates up to 5 levels, coercing price/quantity/orders to the correct types.
    Levels with zero or missing price are excluded. Pure function — no I/O.
    """
    out: list[DepthLevel] = []
    for level in (side or [])[:5]:
        p = float(level.get("price") or 0)
        q = int(level.get("quantity") or 0)
        o = int(level.get("orders") or 0)
        if p > 0:
            out.append(DepthLevel(price=p, quantity=q, orders=o))
    return out
