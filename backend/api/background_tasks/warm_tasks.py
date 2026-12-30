"""warm_tasks: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
import weakref
from datetime import timedelta
import pandas as pd
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.api.background_tasks._common import logger
from backend.shared.exchanges import exch_or_default


async def _snapshot_book_symbols(days: int = 7) -> list[tuple[str, str]]:
    """Return (tradingsymbol, exchange) pairs from recent daily_book rows.

    Queried from DB — survives conn_service restart, Dhan circuit-breaker
    open at boot, or any account being unhealthy. Acts as a cold-start
    backstop so Kite ticker subscriptions are seeded even when all live
    broker fetches return empty.

    ``days`` controls how far back to look. 7 days (the default) covers
    weekends + public holidays so a Monday-morning restart after a long
    weekend still picks up Friday's positions.  Symbols whose most recent
    row is older than ``days`` days are excluded — they represent stale
    closed/expired positions not worth subscribing.

    Exchange fallback per kind:
      * 'holdings'  → NSE  (equity default, matches broker_apis.fetch_holdings)
      * 'positions' → NFO  (F&O/commodity default, matches broker_apis.fetch_positions)
    """
    from backend.api.database import async_session
    from backend.api.models import DailyBook
    from sqlalchemy import select as _sa_select

    cutoff = (timestamp_indian().date() - timedelta(days=days))
    try:
        async with async_session() as session:
            stmt = (
                _sa_select(DailyBook.symbol, DailyBook.exchange, DailyBook.kind)
                .where(
                    DailyBook.kind.in_(["positions", "holdings"]),
                    DailyBook.date >= cutoff,
                )
                .distinct()
            )
            result = await session.execute(stmt)
            rows = result.fetchall()

        pairs: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for row in rows:
            sym  = str(row.symbol or "").upper().strip()
            exch = str(row.exchange or "").upper().strip()
            kind = str(row.kind or "").lower().strip()
            if not sym:
                continue
            if not exch:
                exch = "NSE" if kind == "holdings" else "NFO"
            key = (sym, exch)
            if key not in seen:
                seen.add(key)
                pairs.append(key)
        return pairs
    except Exception as e:
        logger.warning(f"snapshot book symbols: DB query failed: {e}")
        return []


async def _sparkline_collect_watchlist(seen: set, pairs: list) -> None:
    """Collect (symbol, exchange) pairs from watchlist DB rows into *pairs*."""
    try:
        from backend.api.database import async_session
        from backend.api.models import WatchlistItem
        from sqlalchemy import select as sa_select
        from backend.api.routes.watchlist import (
            _resolve_mcx_commodity,
            _resolve_cds_currency,
        )
        async with async_session() as sess:
            rows = (await sess.execute(
                sa_select(WatchlistItem.tradingsymbol, WatchlistItem.exchange)
            )).all()
        for row in rows:
            sym  = (row.tradingsymbol or "").upper().strip()
            exch = (row.exchange or "NSE").upper().strip()
            if not sym:
                continue
            if exch == "MCX" and sym.isalpha() and len(sym) <= 12:
                resolved = await _resolve_mcx_commodity(sym)
                if resolved:
                    sym = resolved.upper().strip()
            elif exch == "CDS" and sym.isalpha() and len(sym) <= 12:
                resolved = await _resolve_cds_currency(sym)
                if resolved:
                    sym = resolved.upper().strip()
            key = (sym, exch)
            if key not in seen:
                seen.add(key)
                pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: watchlist query failed: {e}")


def _sparkline_collect_holdings_cached(seen: set, pairs: list, cache_hit) -> None:
    """Collect holdings symbols from the in-process cache (fast path)."""
    try:
        cached_h = cache_hit("holdings")
        if cached_h is not None and getattr(cached_h, "rows", None):
            for row in cached_h.rows:
                sym  = str(getattr(row, "tradingsymbol", "") or "").upper().strip()
                exch = str(getattr(row, "exchange", "") or "NSE").upper().strip()
                if sym:
                    key = (sym, exch)
                    if key not in seen:
                        seen.add(key)
                        pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: holdings (cached) collect failed: {e}")


def _sparkline_collect_holdings_live(seen: set, pairs: list) -> None:
    """Collect holdings symbols via live broker fetch (cold-start fallback)."""
    try:
        from backend.brokers import broker_apis
        import pandas as pd
        dfs = broker_apis.fetch_holdings()
        df_h = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()
        if not df_h.empty and "tradingsymbol" in df_h.columns:
            _h_exch = df_h["exchange"] if "exchange" in df_h.columns else pd.Series(["NSE"] * len(df_h))
            for sym_raw, exch_raw in zip(df_h["tradingsymbol"], _h_exch):
                sym  = str(sym_raw or "").upper().strip()
                exch = str(exch_raw or "NSE").upper().strip()
                if sym:
                    key = (sym, exch)
                    if key not in seen:
                        seen.add(key)
                        pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: holdings (live) collect failed: {e}")


def _sparkline_collect_positions(seen: set, pairs: list, cache_hit) -> None:
    """Collect positions symbols — cached first, then live broker fallback."""
    try:
        cached_p = cache_hit("positions")
        if cached_p is not None and getattr(cached_p, "rows", None):
            for row in cached_p.rows:
                sym  = str(getattr(row, "tradingsymbol", "") or "").upper().strip()
                exch = exch_or_default(getattr(row, "exchange", "")).upper().strip()
                if sym:
                    key = (sym, exch)
                    if key not in seen:
                        seen.add(key)
                        pairs.append(key)
        else:
            from backend.brokers import broker_apis
            import pandas as pd
            dfs = broker_apis.fetch_positions()
            df_p = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()
            if not df_p.empty and "tradingsymbol" in df_p.columns:
                _p_exch = df_p["exchange"] if "exchange" in df_p.columns else pd.Series(["NFO"] * len(df_p))
                for sym_raw, exch_raw in zip(df_p["tradingsymbol"], _p_exch):
                    sym  = str(sym_raw or "").upper().strip()
                    exch = exch_or_default(exch_raw).upper().strip()
                    if sym:
                        key = (sym, exch)
                        if key not in seen:
                            seen.add(key)
                            pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: positions collect failed: {e}")


async def _sparkline_collect_snapshot(seen: set, pairs: list) -> None:
    """Collect symbols from daily_book DB backstop (7-day window)."""
    try:
        snap_pairs = await _snapshot_book_symbols(days=7)
        for key in snap_pairs:
            if key not in seen:
                seen.add(key)
                pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: snapshot book symbols failed: {e}")


def _sparkline_collect_movers(seen: set, pairs: list) -> None:
    """Collect the mover universe (indices + F&O largecap) into *pairs*."""
    try:
        from backend.shared.helpers.mover_universe import mover_warm_pairs
        for key in mover_warm_pairs():
            if key not in seen:
                seen.add(key)
                pairs.append(key)
    except Exception as e:
        logger.warning(f"sparkline warm: mover universe collect failed: {e}")


_SPARKLINE_LOCKS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()   # per loop


def _sparkline_lock() -> asyncio.Lock:
    return _SPARKLINE_LOCKS.setdefault(asyncio.get_running_loop(), asyncio.Lock())


async def _sparkline_warm_once(label: str) -> int:
    """
    Pre-populate the sparkline past-close cache so the operator's first Pulse
    load is free of historical_data calls; returns the symbols cached. Run by the
    market cycle's `sparkline_warm_*` tasks: at 00:30 IST and at each gate open.

    Symbol universe (capped at 300, deduped):
      1. All distinct tradingsymbols in watchlist_items (DB query).
      2. Live holdings tradingsymbols (one broker fetch; equity symbols
         for which sparklines are most commonly shown).
      3. Live positions tradingsymbols (F&O + commodities in the open book).
      4. Backstop: last-known symbols from daily_book (7-day window).
         Ensures Dhan / unhealthy-account symbols subscribe to Kite ticker
         even when the broker circuit-breaker is open at cold-start.

    Positions and holdings come from the same in-process broker call used
    by _task_performance — no extra Kite session or rate-limit budget is
    consumed. Errors (DB unavailable, broker unloaded) skip silently.
    """
    from backend.api.routes.quote import warm_sparkline_cache

    async def _collect_symbols() -> list[tuple[str, str]]:
        """Return deduplicated (tradingsymbol, exchange) pairs from watchlist + book."""
        pairs: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()

        # 1. Watchlist — resolves bare MCX/CDS virtual roots to front-month futures.
        await _sparkline_collect_watchlist(seen, pairs)

        # 2. + 3. Holdings + Positions — prefer the in-process cache populated by
        # _task_performance + the /api/holdings, /api/positions endpoints. Falls
        # through to a direct broker_apis call only when the cache is cold.
        from backend.api.cache import _store as _cache_store
        import time as _t

        def _cache_hit(key: str):
            entry = _cache_store.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at > _t.monotonic() and value is not None:
                return value
            return None

        cached_h = _cache_hit("holdings")
        if cached_h is not None and getattr(cached_h, "rows", None):
            _sparkline_collect_holdings_cached(seen, pairs, _cache_hit)
        else:
            # Run in a thread so the blocking broker.holdings() call doesn't
            # freeze the event loop and block on_startup from completing.
            # When Dhan accounts are rate-limited, this can block 60-120 s
            # and prevent uvicorn from binding port 8000 (seen 2026-07-25).
            await asyncio.to_thread(_sparkline_collect_holdings_live, seen, pairs)

        await asyncio.to_thread(_sparkline_collect_positions, seen, pairs, _cache_hit)

        # 4. Backstop: DB snapshot from daily_book (7-day window).
        await _sparkline_collect_snapshot(seen, pairs)

        # 5. Mover universe — indices + F&O largecap + NIFTY midcap + smallcap.
        _sparkline_collect_movers(seen, pairs)

        # Hard cap: operator's book is never truncated. Movers fill remaining
        # capacity up to the 300-symbol ceiling.
        from backend.shared.helpers.mover_universe import mover_warm_pairs as _mwp
        _mover_set = set(_mwp())
        book_pairs  = [p for p in pairs if p not in _mover_set]
        mover_pairs = [p for p in pairs if p in _mover_set]
        cap         = 300
        remaining   = max(0, cap - len(book_pairs))
        return book_pairs + mover_pairs[:remaining]

    async def _register_universe_with_ticker(
        symbols: list[tuple[str, str]],
        label: str,
    ) -> int:
        """Resolve tokens for all universe symbols and register them in the
        ticker's local sym→token map.  This ensures `_token_to_sym.get(tok)`
        returns a valid sym string in `_poll_loop`, so SSE tick payloads carry
        a non-empty `sym` field and the frontend never drops them.

        Processes all symbols in chunks of 50 (matching the per-tick cap) but
        runs ALL chunks sequentially at startup — no budget concern here since
        this is a one-time registration, not a hot path.

        Returns the count of newly-registered symbols."""
        try:
            from backend.brokers.kite_ticker import get_ticker as _gt
            from backend.api.routes.quote import _resolve_token_for_sym as _rts
            _tk = _gt()
            need = [
                (sym, exch) for sym, exch in symbols
                if not _tk.has_sym(sym)
            ]
            if not need:
                logger.info(
                    f"sparkline warm: ticker universe registration ({label}) — "
                    f"all {len(symbols)} symbols already registered"
                )
                return 0
            registered = 0
            chunk_size = 50
            for i in range(0, len(need), chunk_size):
                chunk = need[i : i + chunk_size]
                try:
                    toks = await asyncio.gather(
                        *(_rts(s, e) for s, e in chunk),
                        return_exceptions=True,
                    )
                    batch = [
                        (tok, sym)
                        for (sym, _exch), tok in zip(chunk, toks)
                        if tok is not None and not isinstance(tok, BaseException)
                    ]
                    if batch:
                        await _tk.subscribe_with_sym_async(batch)
                        registered += len(batch)
                except Exception as _ce:
                    logger.debug(
                        f"sparkline warm: ticker register chunk {i} failed: {_ce}"
                    )
            logger.info(
                f"sparkline warm: ticker universe registration ({label}) — "
                f"{registered}/{len(need)} newly registered "
                f"(universe={len(symbols)})"
            )
            return registered
        except Exception as e:
            logger.warning(f"sparkline warm: ticker universe registration failed: {e}")
            return 0

    logger.info(f"sparkline warm: starting ({label})")
    # OOM guard: instruments_store Tier 1 must be warm before calling
    # warm_sparkline_cache. When Tier 1 is cold, _qt_warm_build_token_map
    # falls through to _qt_broker_token_map (Tier 3: 6-exchange sequential
    # broker download, 5-6GB peak RSS) → OOM kill. Skip the warm; Tier 1 is
    # populated when a user visits the options chain or when instruments_store
    # is seeded from DB after a prior-run write-back.
    try:
        from backend.api.routes.quote import _qt_read_instr_store_tier1
        today_str = timestamp_indian().strftime("%Y-%m-%d")
        if _qt_read_instr_store_tier1(today_str) is None:
            logger.info(
                f"sparkline warm: {label} — instruments_store Tier 1 cold, "
                "deferring to avoid OOM"
            )
            return 0
    except Exception:
        pass
    # one at a time: both gates open at the same minute
    async with _sparkline_lock():
        try:
            symbols = await _collect_symbols()
            # Register all universe symbols in the ticker's sym→token map
            # BEFORE warming the sparkline cache.  This closes the gap where
            # the mmap poller ships `sym: ""` for tokens not yet known to the
            # main API process, causing the frontend to drop tick payloads and
            # cells to flicker between live and close_price.
            await _register_universe_with_ticker(symbols, label)
            count = await warm_sparkline_cache(symbols, days=5)
            logger.info(f"sparkline warm: {label} complete — {count} symbols cached")
            return count
        except Exception as e:
            logger.error(f"sparkline warm: {label} failed: {e}")
            return 0


async def _bg_resolve_watchlist_sym(
    sym: str,
    exch: str,
    resolve_mcx,
    resolve_cds,
) -> str:
    """Resolve a virtual MCX/CDS root to its front-month contract symbol."""
    if exch == "MCX" and sym.isalpha() and len(sym) <= 12:
        resolved = await resolve_mcx(sym)
        if resolved:
            return resolved.upper().strip()
    elif exch == "CDS" and sym.isalpha() and len(sym) <= 12:
        resolved = await resolve_cds(sym)
        if resolved:
            return resolved.upper().strip()
    return sym


async def _backfill_collect_watchlist(
    symbols: list[tuple[str, str]],
    seen: set[tuple[str, str]],
) -> None:
    """Append watchlist symbols (with MCX/CDS resolution) into symbols/seen in place."""
    try:
        from backend.api.database import async_session
        from backend.api.models import WatchlistItem
        from sqlalchemy import select as sa_select
        from backend.api.routes.watchlist import _resolve_mcx_commodity, _resolve_cds_currency

        async with async_session() as sess:
            rows = (await sess.execute(
                sa_select(WatchlistItem.tradingsymbol, WatchlistItem.exchange)
            )).all()
        for row in rows:
            sym  = (row.tradingsymbol or "").upper().strip()
            exch = (row.exchange or "NSE").upper().strip()
            if not sym:
                continue
            sym = await _bg_resolve_watchlist_sym(sym, exch, _resolve_mcx_commodity, _resolve_cds_currency)
            key = (sym, exch)
            if key not in seen:
                seen.add(key)
                symbols.append(key)
    except Exception as exc:
        logger.warning(f"backfill warm: watchlist collect failed: {exc}")


def _bg_append_book_symbols(
    df: "pd.DataFrame",
    symbols: list[tuple[str, str]],
    seen: set[tuple[str, str]],
    default_exch: str,
) -> None:
    """Drain a broker DataFrame into symbols/seen in place (no IO)."""
    if df.empty or "tradingsymbol" not in df.columns:
        return
    exchanges = (
        df["exchange"] if "exchange" in df.columns
        else pd.Series([default_exch] * len(df))
    )
    for sym_raw, exch_raw in zip(df["tradingsymbol"], exchanges):
        sym  = str(sym_raw or "").upper().strip()
        exch = str(exch_raw or default_exch).upper().strip()
        if sym:
            key = (sym, exch)
            if key not in seen:
                seen.add(key)
                symbols.append(key)


async def _backfill_collect_holdings(
    symbols: list[tuple[str, str]],
    seen: set[tuple[str, str]],
) -> None:
    """Append holding symbols from broker API into symbols/seen in place."""
    try:
        import pandas as pd
        from backend.brokers import broker_apis
        dfs = await asyncio.to_thread(broker_apis.fetch_holdings)
        df_h = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()
        _bg_append_book_symbols(df_h, symbols, seen, "NSE")
    except Exception as exc:
        logger.warning(f"backfill warm: holdings collect failed: {exc}")


async def _backfill_collect_positions(
    symbols: list[tuple[str, str]],
    seen: set[tuple[str, str]],
) -> None:
    """Append position symbols from broker API into symbols/seen in place."""
    try:
        import pandas as pd
        from backend.brokers import broker_apis
        dfs = await asyncio.to_thread(broker_apis.fetch_positions)
        df_p = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()
        _bg_append_book_symbols(df_p, symbols, seen, "NFO")
    except Exception as exc:
        logger.warning(f"backfill warm: positions collect failed: {exc}")


def _backfill_collect_movers(
    symbols: list[tuple[str, str]],
    seen: set[tuple[str, str]],
) -> None:
    """Append mover-universe symbols into symbols/seen in place."""
    try:
        from backend.shared.helpers.mover_universe import mover_warm_pairs
        for key in mover_warm_pairs():
            if key not in seen:
                seen.add(key)
                symbols.append(key)
    except Exception as exc:
        logger.warning(f"backfill warm: mover universe collect failed: {exc}")


def _backfill_apply_cap(symbols: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Apply the 300-symbol cap (book pairs first, then movers)."""
    try:
        from backend.shared.helpers.mover_universe import mover_warm_pairs as _mwp
        _mover_set  = set(_mwp())
        book_pairs  = [p for p in symbols if p not in _mover_set]
        mover_pairs = [p for p in symbols if p in _mover_set]
        cap         = 300
        remaining   = max(0, cap - len(book_pairs))
        return book_pairs + mover_pairs[:remaining]
    except Exception:
        return symbols[:300]


async def _backfill_run_ohlcv(symbols: list[tuple[str, str]]) -> None:
    """Run the OHLCV daily backfill and log the result."""
    from backend.api.persistence.backfill import backfill_ohlcv_daily
    try:
        result = await backfill_ohlcv_daily(symbols, target_days=365, max_concurrent=3)
        logger.info(
            f"backfill warm: ohlcv_daily done — "
            f"filled={result['filled']}, skipped_cooloff={result['skipped_cooloff']}, "
            f"errors={len(result['errors'])}"
        )
    except Exception as exc:
        logger.error(f"backfill warm: ohlcv_daily failed: {exc}")


async def _backfill_run_intraday(symbols: list[tuple[str, str]]) -> None:
    """Run today's intraday backfill (deferred when no segment is open)."""
    from backend.api.persistence.backfill import backfill_intraday_today
    from backend.shared.helpers.date_time_utils import is_any_segment_open
    try:
        now_ist = timestamp_indian()
        if await asyncio.to_thread(is_any_segment_open, now_ist):
            result2 = await backfill_intraday_today(symbols, interval="30minute", max_concurrent=3)
            logger.info(
                f"backfill warm: intraday_today done — "
                f"filled={result2['filled']}, skipped_cooloff={result2['skipped_cooloff']}, "
                f"errors={len(result2['errors'])}"
            )
        else:
            logger.info(
                "backfill warm: intraday_today deferred — no segment open "
                "(today's bars already in DB from prior session write-back)"
            )
    except Exception as exc:
        logger.error(f"backfill warm: intraday_today failed: {exc}")


async def _task_warm_backfill() -> None:
    """One-shot startup backfill for ohlcv_daily and intraday_bars.

    Fires 60 s after process start to give the conn_service time to mint
    fresh broker tokens.  Runs exactly once per process lifetime.

    OHLCV backfill (historical — broker serves even when markets closed):
    always runs on startup regardless of market hours.  Checks coverage for
    every symbol in the warm universe (watchlist + holdings + positions +
    movers, 300-symbol cap) and force-fetches any symbol with fewer than
    target_days × 0.7 bars.

    Intraday backfill (today's bars — broker only during open hours):
    deferred when no segment is open because today's intraday bars are still
    accumulating during the session.  When markets are closed the intraday
    bars from the prior session are already in intraday_bars via the
    persistence pipeline's regular write-back.
    """
    # Guard: only fire once per process (idempotent against module reloads).
    if getattr(_task_warm_backfill, "_fired", False):
        # Park indefinitely — _supervised restarts any returning coroutine with
        # zero delay, creating a tight loop that starves the event loop.
        await asyncio.sleep(86400)
        return

    # Startup settle — wait for conn_service token mint.
    await asyncio.sleep(60)

    # OOM guard: backfill_ohlcv_daily calls ohlcv_store.get_or_fetch_daily →
    # _get_today_token_map. When instruments_store Tier 1 is cold this falls
    # through to Tier 3 (6-exchange broker download, 5-6GB peak) → OOM kill.
    # Skip the backfill if Tier 1 is not yet warm; historical bars are already
    # in DB from prior-session writes, so skipping causes no data loss.
    try:
        from backend.api.routes.quote import _qt_read_instr_store_tier1
        today_str = timestamp_indian().strftime("%Y-%m-%d")
        if _qt_read_instr_store_tier1(today_str) is None:
            logger.info(
                "backfill warm: instruments_store Tier 1 cold — "
                "skipping to prevent OOM (bars already in DB from prior session)"
            )
            await asyncio.sleep(86400)
            return
    except Exception:
        pass

    # Build the same symbol universe as _sparkline_warm_once (300-symbol cap).
    symbols: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    await _backfill_collect_watchlist(symbols, seen)
    await _backfill_collect_holdings(symbols, seen)
    await _backfill_collect_positions(symbols, seen)
    _backfill_collect_movers(symbols, seen)
    symbols = _backfill_apply_cap(symbols)

    if not symbols:
        logger.warning("backfill warm: empty symbol universe — nothing to backfill")
        await asyncio.sleep(3600)
        return

    # Mark as fired only after we've confirmed a non-empty symbol universe.
    # Setting this flag before collection would cause the backfill to silently
    # skip for the rest of the process lifetime if the awaits above raised or
    # the universe came back empty on first attempt.
    _task_warm_backfill._fired = True   # type: ignore[attr-defined]

    logger.info(f"backfill warm: universe={len(symbols)} symbols")

    await _backfill_run_ohlcv(symbols)
    await _backfill_run_intraday(symbols)
