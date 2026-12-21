"""Sparkline helpers: series composition, symbol resolution, self-heal, daily_book fill, LTP fill, warm-cache pieces.

Extracted verbatim from backend/api/routes/quote.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations

from typing import Optional
import asyncio
import json
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.quote")


def _qt_empty_reason(
    past: list[float],
    today_bars: list[float],
    market_closed: bool,
) -> str:
    """Return the failure reason label when no sparkline series can be built."""
    if len(past) == 0 and len(today_bars) == 0:
        return "warm_universe_empty" if market_closed else "historical_fetch_fail"
    if len(past) == 0:
        return "spark_past_cache_miss"
    if len(today_bars) == 0:
        return "spark_today_cache_miss"
    return "unknown"

def _qt_build_spark_series(
    past: list[float],
    today_bars: list[float],
    ltp_val: "Optional[float]",
    market_closed: bool,
) -> "tuple[list[float], str] | None":
    """Build primary sparkline series when historical data is available.

    Appends the LTP tail when positive. Returns (series, reason) when at
    least one of past/today_bars is non-empty; else None.
    """
    tail_ltp = ltp_val if (ltp_val and ltp_val > 0) else None
    series: list[float] = list(past) + list(today_bars)
    if tail_ltp is not None:
        series = series + [tail_ltp]
    if series and (past or today_bars):
        reason = "snapshot" if market_closed else "live"
        if len(series) == 1:
            series = series + series
            reason = "single_point_pad"
        return series, reason
    return None

def compose_sparkline_series(
    past: list[float],
    today_bars: list[float],
    ltp_val: Optional[float],
    market_closed: bool,
) -> tuple[list[float], str]:
    """Compose the final sparkline series for a single symbol + return the
    reason label attributing the outcome.

    Pure function so unit tests can hand it fixture inputs (no I/O, no
    logger, no cache lookups). The batch endpoint is responsible for
    populating the three input slots via ohlcv_store / intraday_store /
    ticker respectively; this helper owns the fallback ladder that turns
    them into a renderable series.

    Ladder (top wins):
      past >= 1 AND (today_bars >= 1 OR ltp_val > 0):
        → past + today_bars + [ltp_val], reason='live' (open) or 'snapshot' (closed)
      past >= 1 AND market closed AND ltp_val is None:
        → past + today_bars, reason='snapshot'
      past == 0 AND ltp_val > 0:
        → [ltp_val, ltp_val] flat baseline, reason='ltp_only_flat_pad'
      len(series) == 1:
        → [x, x] pad, reason='single_point_pad'
      empty everywhere:
        → [], reason attributes to which tier failed:
          - warm_universe_empty (market closed, no cache, no LTP)
          - historical_fetch_fail (market open, no cache, no LTP)
          - spark_past_cache_miss (today ok, past empty)
          - spark_today_cache_miss (past ok, today empty, no LTP)

    Reason 'live' == "actually rendered from live-ish data (market open)".
    Reason 'snapshot' == "rendered from frozen data (market closed)" — still
    displayable but the frontend can label it "as of <time>".

    When market_closed=True and ltp_val is provided (sourced from daily_book.ltp
    or 24h LKG cache), it IS appended as the final data point. This is the last
    known price from when the market closed — valid frozen data that prevents
    the frontend from rejecting the series as "too short" and falling back to
    yesterday's cached curve shape.
    """
    primary = _qt_build_spark_series(past, today_bars, ltp_val, market_closed)
    if primary is not None:
        return primary

    tail_ltp = ltp_val if (ltp_val and ltp_val > 0) else None
    series: list[float] = list(past) + list(today_bars)
    if tail_ltp is not None:
        series = series + [tail_ltp]

    if not series and ltp_val and ltp_val > 0:
        return [ltp_val, ltp_val], "ltp_only_flat_pad"

    if len(series) == 1:
        return series + series, "single_point_pad"

    return [], _qt_empty_reason(past, today_bars, market_closed)

async def _qt_resolve_mcx_sym(sym: str, root: str, is_next: bool) -> str:
    """Resolve an MCX bare root or _NEXT symbol to its front-month contract."""
    from backend.api.routes.watchlist import _resolve_mcx_commodity
    from backend.api.algo.symbol_resolver import resolve_symbol
    if is_next:
        resolved = await resolve_symbol(sym, "MCX")
        if resolved and resolved != sym:
            return resolved.upper().strip()
    else:
        resolved = await _resolve_mcx_commodity(root)
        if resolved:
            return resolved.upper().strip()
    return sym

async def _qt_resolve_cds_sym(sym: str, root: str, is_next: bool) -> str:
    """Resolve a CDS bare root or _NEXT symbol to its front-month contract."""
    from backend.api.routes.watchlist import _resolve_cds_currency
    from backend.api.algo.symbol_resolver import resolve_symbol
    if is_next:
        resolved = await resolve_symbol(sym, "CDS")
        if resolved and resolved != sym:
            return resolved.upper().strip()
    else:
        resolved = await _resolve_cds_currency(root)
        if resolved:
            return resolved.upper().strip()
    return sym

async def _qt_heal_daily_one(
    sym_obj: "SparklineSymbol",
    ohlcv_store,
    from_daily: "date",
    yesterday: "date",
    days: int,
) -> "tuple[str, list[float]]":
    """Fetch self-heal OHLCV daily closes for one symbol (bypass cache)."""
    try:
        bars = await ohlcv_store.get_or_fetch_daily(
            sym_obj.tradingsymbol, sym_obj.exchange,
            from_d=from_daily, to_d=yesterday,
            bypass_cache=True,
        )
        closes = [b["close"] for b in bars]
        if len(closes) > (days - 1):
            closes = closes[-(days - 1):]
        return sym_obj.tradingsymbol, closes
    except Exception as exc:
        logger.debug(f"sparkline self-heal: ohlcv miss for {sym_obj.tradingsymbol}: {exc}")
        return sym_obj.tradingsymbol, []

async def _qt_heal_intraday_one(
    sym_obj: "SparklineSymbol",
    intraday_store,
    today_date: "date",
) -> "tuple[str, list[float]]":
    """Fetch self-heal intraday 30-min closes for one symbol (bypass cache)."""
    try:
        bars = await intraday_store.get_or_fetch_intraday(
            sym_obj.tradingsymbol, sym_obj.exchange,
            on_date=today_date, interval="30minute",
            bypass_cache=True,
        )
        closes = [b["close"] for b in bars]
        return sym_obj.tradingsymbol, closes
    except Exception as exc:
        logger.debug(f"sparkline self-heal: intraday miss for {sym_obj.tradingsymbol}: {exc}")
        return sym_obj.tradingsymbol, []

async def _qt_run_heal_tasks(
    heal_syms: "list[SparklineSymbol]",
    past_result: dict,
    today_result: dict,
    ohlcv_store,
    intraday_store,
    from_daily: "date",
    yesterday: "date",
    today_date: "date",
    days: int,
) -> None:
    """Run throttled self-heal OHLCV + intraday fetches and apply results in-place."""
    _heal_sem = asyncio.Semaphore(2)

    async def _throttled_daily(s: "SparklineSymbol") -> "tuple[str, list[float]]":
        async with _heal_sem:
            return await _qt_heal_daily_one(s, ohlcv_store, from_daily, yesterday, days)

    async def _throttled_intraday(s: "SparklineSymbol") -> "tuple[str, list[float]]":
        async with _heal_sem:
            return await _qt_heal_intraday_one(s, intraday_store, today_date)

    daily_res, intraday_res = await asyncio.gather(
        asyncio.gather(*[_throttled_daily(s) for s in heal_syms]),
        asyncio.gather(*[_throttled_intraday(s) for s in heal_syms]),
    )
    for sym_str, closes in daily_res:
        if closes:
            past_result[sym_str] = closes
    for sym_str, closes in intraday_res:
        if closes:
            today_result[sym_str] = closes

def _build_sparkline_candidate_syms(
    miss_tradingsymbols: list[str],
    orig_to_resolved: dict[str, str],
) -> set[str]:
    """Build the set of DB candidate symbols for the Tier 4 daily_book query.

    Includes the normalised (resolved) tradingsymbol for each miss plus any
    bare-root / contract-name variants so we can match when daily_book holds
    the contract name (CRUDEOIL26JULFUT) but the request used the virtual
    bare root (CRUDEOIL), or vice-versa.

    Args:
        miss_tradingsymbols: tradingsymbol strings for symbols missing after Tiers 1-3.
        orig_to_resolved:    bare-root → resolved-contract mapping from Step 1.

    Returns a set[str] ready for SQL ``ANY(:symbols)`` (caller wraps in list()).
    """
    resolved_to_bare: dict[str, str] = {v: k for k, v in orig_to_resolved.items()}
    candidates: set[str] = set(miss_tradingsymbols)
    for sym in miss_tradingsymbols:
        bare = resolved_to_bare.get(sym)
        if bare:
            candidates.add(bare)
        resolved = orig_to_resolved.get(sym)
        if resolved:
            candidates.add(resolved)
    return candidates

def _resolve_sparkline_db_key(
    db_sym: str,
    miss_syms_set: set[str],
    orig_to_resolved: dict[str, str],
    resolved_to_bare: dict[str, str],
) -> str | None:
    """Map a DB row's symbol back to the key used in ``past_result``.

    Three possible directions (in priority order):
    1. Direct hit   — ``db_sym`` is itself a requested symbol.
    2. Bare→resolved — ``db_sym`` is a bare root; its resolved contract is requested.
    3. Resolved→bare — ``db_sym`` is a resolved contract; its bare root is requested.

    Returns the matching key (a tradingsymbol from ``miss_syms_set``), or ``None``
    if no mapping exists.  In practice ``None`` is unreachable because the SQL
    ``WHERE symbol = ANY(:symbols)`` constrains ``db_sym`` to be a value derived
    from ``miss_syms_set`` via ``_build_sparkline_candidate_syms``; ``None`` is
    returned as a safety net rather than a silent write to an unrecognised key.
    """
    if db_sym in miss_syms_set:
        return db_sym
    resolved = orig_to_resolved.get(db_sym)
    if resolved and resolved in miss_syms_set:
        return resolved
    bare = resolved_to_bare.get(db_sym)
    if bare and bare in miss_syms_set:
        return bare
    return None

def _qt_parse_sparkline_payload(payload_raw) -> "list[float]":
    """Parse a raw daily_book sparkline payload into LTP floats."""
    try:
        payload = json.loads(payload_raw) if isinstance(payload_raw, str) else payload_raw
        points: list[dict] = payload.get("points") or []
        return [float(p["ltp"]) for p in points if p.get("ltp") is not None]
    except Exception:
        return []

def _qt_apply_db_sparkline_rows(
    db_rows: list,
    miss_syms_set: set,
    orig_to_resolved: dict,
    resolved_to_bare: dict,
    past_result: dict,
) -> None:
    """Write daily_book sparkline rows into past_result where data is missing."""
    for (db_sym, payload_raw) in db_rows:
        if not payload_raw:
            continue
        ltp_series = _qt_parse_sparkline_payload(payload_raw)
        if not ltp_series:
            continue
        target_key = _resolve_sparkline_db_key(
            db_sym, miss_syms_set, orig_to_resolved, resolved_to_bare
        )
        if target_key is None:
            continue
        if not past_result.get(target_key):
            past_result[target_key] = ltp_series
            logger.debug(
                f"sparkline tier4: daily_book fallback hit "
                f"sym={db_sym} → key={target_key} points={len(ltp_series)}"
            )

async def _qt_query_daily_book_sparkline(candidate_syms: list) -> list:
    """Run the daily_book sparkline DISTINCT-ON query and return raw rows."""
    from backend.api.database import async_session
    from sqlalchemy import text as sa_text

    async with async_session() as sess:
        q = sa_text("""
            SELECT DISTINCT ON (symbol)
                symbol, payload_json
            FROM daily_book
            WHERE kind    = 'sparkline'
              AND account = '__firm__'
              AND symbol  = ANY(:symbols)
            ORDER BY symbol,
                     date DESC,
                     (CASE WHEN payload_json::jsonb->>'settled' = 'true'
                           THEN 1 ELSE 0 END) DESC
        """)
        return (await sess.execute(q, {"symbols": candidate_syms})).all()

def _qt_apply_ltp_val(key: str, val, ltp_map: dict, record_ltp) -> None:
    """Parse one raw broker.ltp() entry and store into *ltp_map*. Swallows bad values."""
    lp = val.get("last_price") if isinstance(val, dict) else val
    try:
        lp_f = float(lp) if lp is not None else 0.0
        ltp_map[key] = lp_f
        if lp_f > 0:
            record_ltp(key, lp_f)  # scoped "EXCH:SYM" key
    except (TypeError, ValueError):
        pass

async def _fill_ltp_from_broker(
    miss_keys: list[str],
    spark_market_closed: bool,
    ltp_map: dict[str, float],
) -> None:
    """Step 3 Pass 2: broker.ltp() for tick-map misses.

    Mutates ltp_map in-place. Skipped when market is closed.
    """
    from backend.brokers.broker_apis import record_good_ltp as _record_ltp

    if not miss_keys or spark_market_closed:
        if miss_keys and spark_market_closed:
            logger.debug(
                f"sparkline: market closed — skipping broker.ltp() for {len(miss_keys)} misses"
            )
        return
    try:
        from backend.brokers.registry import get_sparkline_broker as _get_sp_broker
        ltp_broker = _get_sp_broker()
        raw_ltp = await asyncio.to_thread(ltp_broker.ltp, miss_keys) or {}
        for key, val in raw_ltp.items():
            _qt_apply_ltp_val(key, val, ltp_map, _record_ltp)
    except Exception as exc:
        logger.warning(f"sparkline: ltp fallback batch failed: {exc}")

def _qt_resolve_ltp_val(sym: str, ltp_key: str, ltp_map: dict, spark_market_closed: bool, get_last_ltp) -> "float | None":
    """Return LTP for *sym*: ltp_map entry or LKG cache when closed and map is empty/zero."""
    ltp_val = ltp_map.get(ltp_key)
    if (ltp_val is None or ltp_val == 0) and spark_market_closed:
        _cached_ltp = get_last_ltp(ltp_key if ":" in ltp_key else sym, max_age_s=86400.0)
        if _cached_ltp and _cached_ltp > 0:
            return _cached_ltp
    return ltp_val

def _qt_try_start_ticker_deferred(ticker) -> None:
    """Attempt a deferred KiteTicker start by walking the sparkline broker pool.

    Called when the ticker wasn't started on initial startup (Connections may
    not have restored the access_token yet). Silently swallows errors.
    """
    try:
        from backend.brokers.registry import get_sparkline_broker
        from backend.brokers.client import is_cutover_on
        spark_bk = get_sparkline_broker()
        for b in getattr(spark_bk, "_brokers", []):
            api_key: str | None = None
            access_token: str | None = None
            if is_cutover_on() and b.broker_id in ("zerodha_kite", "kite"):
                from backend.brokers.client.remote_broker import fetch_access_token
                api_key, access_token = fetch_access_token(b.account)
            else:
                kc = getattr(b, "_conn", None) or getattr(b, "kite", None)
                api_key = getattr(kc, "api_key", None)
                access_token = (
                    getattr(kc, "_access_token", None)
                    or getattr(kc, "access_token", None)
                )
            if api_key and access_token:
                if ticker.ensure_started(api_key, access_token):
                    logger.info(
                        f"sparkline warm: KiteTicker started "
                        f"(deferred retry, account={getattr(b, 'account', '?')})"
                    )
                break
    except Exception as exc:
        logger.warning(f"sparkline warm: deferred ticker start failed: {exc}")

async def _ticker_seed_early(token_map: dict[str, int]) -> None:
    """Seed KiteTicker subscriptions BEFORE the historical-data warm fetches.

    Errors swallowed silently — historical fetches still proceed without WS push.
    """
    if not token_map:
        return
    try:
        from backend.brokers.kite_ticker import get_ticker
        ticker = get_ticker()
        if not (await asyncio.to_thread(ticker.status)).get("started"):
            _qt_try_start_ticker_deferred(ticker)
        await ticker.subscribe_with_sym_async(
            [(tok, sym) for sym, tok in token_map.items()])
        logger.info(
            f"sparkline warm: pushed {len(token_map)} token(s) to TickerManager (pre-fetch)"
        )
    except Exception as exc:
        logger.warning(f"sparkline warm: ticker subscribe failed: {exc}")

async def _qt_warm_run_stores(
    norm: list[tuple[str, str]],
    ohlcv_store,
    intraday_store,
    from_daily: "date",
    yesterday: "date",
    today_date: "date",
) -> "tuple[int, int]":
    """Run daily + intraday store fetches with a rate-limiting semaphore.

    Uses concurrency=2 + 0.4s sleep to stay within the Kite 3 req/s budget.
    Runs daily gather first, then intraday — halves peak broker load.
    Returns (daily_count, intraday_count).
    """
    _warm_sem = asyncio.Semaphore(2)

    async def _fetch_daily(sym: str, exch: str) -> bool:
        async with _warm_sem:
            try:
                return bool(await ohlcv_store.get_or_fetch_daily(
                    sym, exch, from_d=from_daily, to_d=yesterday,
                ))
            except Exception:
                return False
            finally:
                await asyncio.sleep(0.4)

    async def _fetch_intraday(sym: str, exch: str) -> bool:
        async with _warm_sem:
            try:
                return bool(await intraday_store.get_or_fetch_intraday(
                    sym, exch, on_date=today_date, interval="30minute",
                ))
            except Exception:
                return False
            finally:
                await asyncio.sleep(0.4)

    daily_res = await asyncio.gather(*[_fetch_daily(s, e) for s, e in norm])
    intraday_res = await asyncio.gather(*[_fetch_intraday(s, e) for s, e in norm])
    return sum(1 for ok in daily_res if ok), sum(1 for ok in intraday_res if ok)
