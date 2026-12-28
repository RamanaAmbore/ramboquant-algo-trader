"""
Market quote endpoint — returns LTP + tick-size for a single instrument.
Used by the frontend command bar to suggest LIMIT prices around current price.

GET  /api/quote/?exchange=NSE&tradingsymbol=RELIANCE  → { ltp, tick_size }
POST /api/quotes/sparkline                            → { data, refreshed_at }
GET  /api/quotes/stream                               → SSE LTP tick stream
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import date, datetime, timedelta, timezone
from typing import AsyncGenerator, Optional

import msgspec
from litestar import Controller, Request, get, post
from litestar.exceptions import HTTPException
from backend.api.helpers.http_errors import internal_http_error
from backend.api.helpers import price_for
from litestar.params import Parameter
from litestar.response import ServerSentEvent

from backend.api.auth_guard import auth_or_demo_guard
from backend.api.helpers.snapshot_gate import _any_segment_open
from backend.brokers.connections import Connections
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.ssot_fetch import ssot_fetch

logger = get_logger(__name__)

# Rate-limited "sparkline: db_only active" log — emit at most once per 60 s so
# the operator can grep the api_log_file without noise during a closed-hours
# night. Uses a module-level timestamp (float) guarded by the GIL; no Lock
# needed — worst case two nearly-simultaneous requests both log, which is fine.
import subprocess as _sp
import time as _time_mod

from backend.api.routes.quote_schemas import (  # noqa: F401
    BatchQuoteRequest,
    BatchQuoteResponse,
    BatchQuoteRow,
    DepthLevel,
    QuoteResponse,
    SparklineRequest,
    SparklineResponse,
    SparklineSymbol,
)
from backend.api.routes.quote_helpers import (  # noqa: F401
    _build_live_batch_row,
    _build_lkg_payload_from_quote,
    _exchange_walk_order,
    _exchanges_from_keys,
    _extract_bid_ask,
    _extract_top_price,
    _normalize_batch_keys,
    _parse_depth_levels,
    _persist_one_closed_hours_quote,
    _qt_broker_token_map,
    _qt_build_lkg_row,
    _qt_fetch_full_quote,
    _qt_is_dead_live_quote,
    _qt_is_seg_open,
    _qt_live_change,
    _qt_lkg_ltp_snap,
    _qt_parse_quote_scalars,
    _qt_slow_walk_token,
)
from backend.api.routes.quote_sparkline import (  # noqa: F401
    _build_sparkline_candidate_syms,
    _fill_ltp_from_broker,
    _qt_apply_db_sparkline_rows,
    _qt_apply_ltp_val,
    _qt_build_spark_series,
    _qt_empty_reason,
    _qt_heal_daily_one,
    _qt_heal_intraday_one,
    _qt_parse_sparkline_payload,
    _qt_query_daily_book_sparkline,
    _qt_resolve_cds_sym,
    _qt_resolve_ltp_val,
    _qt_resolve_mcx_sym,
    _qt_run_heal_tasks,
    _qt_try_start_ticker_deferred,
    _qt_warm_run_stores,
    _resolve_sparkline_db_key,
    _ticker_seed_early,
    compose_sparkline_series,
)


def _read_server_hash() -> str:
    try:
        return _sp.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=2
        ).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


_SERVER_HASH: str = _read_server_hash()

_spark_db_only_last_log: float = 0.0

# Per-symbol rate-limited "empty series" diagnostic log.  Maps (sym, exch) →
# last-logged epoch.  Emitted at most once per 3600 s per symbol so the
# operator can grep "sparkline: no data" to identify the failing symbols
# without log flooding on every 60 s poll.
_spark_empty_last_log: dict[tuple[str, str], float] = {}


# ── Closed-hours cold-start warm state ────────────────────────────────────────
# _closed_hours_warm_signatures is the SET of key-set signatures already warmed
# in the current IST day.  A signature is the concatenation of resolved broker
# keys (sorted, joined by ',').  Signatures reset at midnight IST via
# _closed_hours_warm_day.
#
# _closed_hours_warm_in_progress is the SET of signatures currently mid-warm.
# Held between check-in and broker call so a second concurrent caller sees the
# sig as "already claimed" and exits without duplicating the broker.quote()
# fetch (TOCTOU dedup — the lock is released before the broker call so it
# cannot span the check + fetch atomically).
#
# _closed_hours_warm_failed_until throttles broker-storm during outages: a
# failed warm marks the sig unreachable for ~60 s so we don't hammer the
# broker on every 30 s poll during a sustained connection issue.
# All three are guarded by _closed_hours_warm_lock.
_closed_hours_warm_signatures: set[str] = set()
_closed_hours_warm_in_progress: set[str] = set()
_closed_hours_warm_failed_until: dict[str, float] = {}
_closed_hours_warm_day: str = ""
_closed_hours_warm_lock = threading.Lock()

# Cool-off window (seconds) after a failed warm attempt before we retry the
# broker.  Bounds broker-storm without leaving vol/oi blank all day.
_CLOSED_HOURS_WARM_FAIL_COOLOFF_S: float = 60.0


def _record_good_ltp_live(sym: str, ltp: float, exchange: "Optional[str]" = None) -> None:
    """Thin wrapper so batch_quote's live path can persist LKG LTP without
    importing broker_apis at module top (circular-import risk)."""
    try:
        from backend.brokers.broker_apis import record_good_ltp
        record_good_ltp(sym, ltp, exchange=exchange)
    except Exception:
        pass


def _record_good_quote_live(sym: str, payload: dict, exchange: "Optional[str]" = None) -> None:
    """Thin wrapper so batch_quote's live path can persist LKG non-LTP fields
    without importing broker_apis at module top (circular-import risk)."""
    try:
        from backend.brokers.broker_apis import record_good_quote
        record_good_quote(sym, payload, exchange=exchange)
    except Exception:
        pass


def _closed_hours_warm_claim(sig: str, today, now_epoch: float) -> bool:
    """Reserve the (day, sig) slot for the caller and return True when
    the caller should proceed with the broker fetch. Returns False when
    another coroutine is already warming this sig, when the sig was
    warmed successfully today, or when we're inside a broker-failure
    cool-off window.

    Called under `_closed_hours_warm_lock` internally — the caller MUST
    NOT hold the lock. On True the sig is placed in `_in_progress`; the
    caller MUST release it via the `finally` block after the broker
    round-trip.
    """
    global _closed_hours_warm_day
    with _closed_hours_warm_lock:
        if _closed_hours_warm_day != today:
            _closed_hours_warm_signatures.clear()
            _closed_hours_warm_in_progress.clear()
            _closed_hours_warm_failed_until.clear()
            _closed_hours_warm_day = today
        if sig in _closed_hours_warm_signatures:
            return False
        if sig in _closed_hours_warm_in_progress:
            return False
        fail_until = _closed_hours_warm_failed_until.get(sig, 0.0)
        if fail_until > now_epoch:
            return False
        _closed_hours_warm_in_progress.add(sig)
        return True


async def _maybe_warm_closed_hours_quotes(keys: list[str], key_map) -> None:
    """One-shot broker.quote() warm for closed-hours cold-start scenarios.

    When the process restarts during closed hours (typical after a redeploy
    that lands post-15:30 IST), the in-memory LKG quote cache is empty and
    every /api/quote/batch response would drop open/close/volume/oi to null.
    This helper fires ONE broker.quote() per (day, key-set signature) so the
    LKG cache warms up for every subsequent closed-hours poll.

    The signature is per key-set so distinct pages (pinned universe vs.
    positions universe) each get their own warm without cross-blocking.
    Guarded by _closed_hours_warm_lock + a per-IST-day reset so we don't
    burn broker quota on every 30 s /pulse poll.

    Silently no-ops on any error (broker unreachable, resolver failure) —
    the caller falls through to empty-fields rows, same as the pre-warm
    baseline behaviour.
    """
    if not key_map or not getattr(key_map, "broker_keys", None):
        return
    today = _ist_today()
    sig = ",".join(sorted(key_map.broker_keys))
    now_epoch = _time_mod.time()

    if not _closed_hours_warm_claim(sig, today, now_epoch):
        return

    try:
        try:
            from backend.brokers.registry import get_market_data_broker
            broker = get_market_data_broker()
            quote_data = await asyncio.to_thread(
                broker.quote, key_map.broker_keys,
            ) or {}
        except Exception as exc:
            # Broker failed — mark sig unreachable for ~60 s (bounds storm)
            # then bail.  Next request after cool-off will retry.
            with _closed_hours_warm_lock:
                _closed_hours_warm_failed_until[sig] = (
                    _time_mod.time() + _CLOSED_HOURS_WARM_FAIL_COOLOFF_S
                )
            logger.debug(f"batch_quote: closed-hours warm skipped: {exc}")
            return

        _persisted = sum(
            1 for bkey, q in quote_data.items()
            if _persist_one_closed_hours_quote(bkey, q)
        )
        if _persisted:
            # Promote sig only on successful warm — add to steady-state
            # dedup set in the same lock as the in-progress release below
            # so an incoming caller sees either (a) sig in _in_progress
            # (skip), or (b) sig in _signatures (skip), never a window
            # where both sets are empty and a duplicate broker fetch runs.
            with _closed_hours_warm_lock:
                _closed_hours_warm_signatures.add(sig)
            logger.info(
                f"batch_quote: closed-hours warm — persisted LKG for {_persisted}/{len(quote_data)} symbols"
            )
    finally:
        # Always release the in-progress claim.  Ordering guarantee: on
        # success, `_signatures.add(sig)` above ran BEFORE this discard,
        # so no window exists where the sig is absent from both sets.
        with _closed_hours_warm_lock:
            _closed_hours_warm_in_progress.discard(sig)


# ── Closed-hours helper ───────────────────────────────────────────────────────


def _is_exchange_segment_closed(exchange: str) -> bool:
    """Return True if the given exchange's segment is currently closed.

    Reads the same `market_segments` config that `is_any_segment_open`
    uses so a single YAML edit is enough to change the covered segments.
    Falls back to `is_any_segment_open` for exchanges not listed — safe
    default that keeps the live path active.
    """
    try:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        from backend.shared.helpers.utils import config as _cfg
        from backend.brokers.broker_apis import fetch_holidays

        now = timestamp_indian()
        exch_upper = exchange.upper()

        segments = _cfg.get("market_segments", {}) or {}
        for _seg_name, seg_cfg in segments.items():
            is_open = _qt_is_seg_open(seg_cfg, exch_upper, now, fetch_holidays)
            if is_open is True:
                return False  # this segment IS open
        # No matching segment found open → closed
        return True
    except Exception:
        return False  # fail-open: assume open


def _all_exchanges_closed(exchanges: set[str]) -> bool:
    """Return True when EVERY exchange in the set is currently closed."""
    if not exchanges:
        return False
    return all(_is_exchange_segment_closed(e) for e in exchanges)


async def _qt_prewarm_special_sessions(exchanges: set[str]) -> None:
    """Await the special-sessions prewarm for every segment covering any
    exchange in *exchanges*, before a sync `_all_exchanges_closed()` call
    (2026-10-20, item 3 of the 4-site residual sweep). Both call sites
    (`batch_quote`, `batch_sparkline`) are `async def` Litestar route
    handlers that call `_all_exchanges_closed()` inline, not via
    `asyncio.to_thread` — each IS the main loop at that point.
    `_all_exchanges_closed()` → `_is_exchange_segment_closed()` →
    `_qt_is_seg_open()` → `_segment_is_open()` → sync `fetch_special_sessions()`
    for that segment's `holiday_exchange`, which fails open to `[]` on a cold
    cache hit from the main loop (see `fetch_special_sessions`'s own
    docstring).

    Deliberately re-implements `_qt_is_seg_open`'s own exchange-membership
    match (against each segment's `exchanges` list, falling back to its
    `holiday_exchange`) instead of routing through
    `_prewarm_special_sessions_for_exchange()` — that helper resolves via
    `agent_engine.py`'s separate `_EXCHANGE_TO_SEGMENT` dict, which can
    drift from this file's own match rule (e.g. it maps `NCO`/`BFO`/`BCD`
    to a segment this file's `exchanges` lists don't cover at all). Using
    the exact same match rule as the sync lookup guarantees the warmed key
    always matches the key `fetch_special_sessions()` will actually read.
    """
    from backend.shared.helpers.utils import config as _cfg
    from backend.brokers.broker_apis import fetch_special_sessions_async

    segments = _cfg.get("market_segments", {}) or {}
    for seg_cfg in segments.values():
        seg_exch = (seg_cfg.get("holiday_exchange") or "NSE").upper()
        seg_exchanges = {e.upper() for e in (seg_cfg.get("exchanges") or [seg_exch])}
        if exchanges & seg_exchanges or seg_exch in exchanges:
            try:
                await fetch_special_sessions_async(seg_exch)
            except Exception as e:
                logger.warning(f"quote: special-sessions prewarm failed for {seg_exch}: {e}")


async def _get_cached_batch_quote(broker_keys: list[str]) -> dict:
    """Short-TTL cache + in-flight coalesce for `/quote/batch`'s broker
    call (2026-10 audit fix). Kite's quote() budget is ~1 req/s; without
    this, every independent frontend poller (Pulse grid, derivatives
    Snapshot, NavStrip) hitting the same symbol set within the same
    second each triggered its own broker round-trip.

    Keyed on the sorted+deduped broker-key set, hashed to bound the
    cache-store key length — only requests for the EXACT same symbol set
    coalesce onto one fetch; a different symbol set gets its own key
    (and its own broker call), matching the batch nature of this route.

    Deliberately short (2s) TTL: long enough to absorb a burst of
    near-simultaneous pollers, short enough that live LTP staleness is
    imperceptible to the operator.
    """
    import hashlib
    from backend.api.cache import get_or_fetch
    from backend.brokers.registry import get_market_data_broker

    dedup_keys = sorted(set(broker_keys))
    cache_key = "quote_batch:" + hashlib.sha1(
        ",".join(dedup_keys).encode()
    ).hexdigest()

    async def _fetch() -> dict:  # strict: failure propagates, never cached
        from backend.api.helpers.quote_gateway import gateway_quote
        return await gateway_quote(get_market_data_broker(), broker_keys, None, "quote-batch", strict=True)

    return await get_or_fetch(cache_key, _fetch, ttl_seconds=2)


# ── Instrument-token helper (shared by sparkline + watchlist Phase 2 hook) ───


async def _resolve_token_for_sym(tradingsymbol: str, exchange: str) -> int | None:
    """
    Resolve a single (tradingsymbol, exchange) pair to its Kite
    instrument_token. Used by the watchlist add-item hook to subscribe the
    new symbol to the TickerManager immediately after DB insert.

    Consults the day-cached token map (_get_today_token_map) first so the
    vast majority of calls return immediately without a broker.instruments()
    HTTP round-trip. Only falls back to a live broker call when the day-cache
    is cold (once per IST day, typically pre-warmed by batch_sparkline).

    Walk order — equity (NSE/BSE): exchange → companion → MCX → CDS → NFO → BFO.
    All others: exchange → MCX → CDS → NFO/BFO → NSE → BSE. Returns None on
    any failure so callers can treat the subscription as best-effort.
    """
    try:
        from backend.brokers.registry import get_sparkline_broker
        broker = get_sparkline_broker()
    except Exception:
        return None

    sym  = tradingsymbol.upper().strip()
    exch = exchange.upper().strip()
    order = _exchange_walk_order(exch)

    # Fast path: day-cached token map (built once per IST day by batch_sparkline).
    try:
        token_map = await asyncio.to_thread(_get_today_token_map, broker)
        for ex in order:
            tok = token_map.get((sym, ex))
            if tok is not None:
                return int(tok)
    except Exception:
        pass  # cache miss or broker unavailable — fall through to live walk

    # Slow path: live broker.instruments() walk (cache was cold or empty).
    return await _qt_slow_walk_token(broker, sym, order)


class _QuoteFetchFailed(Exception):
    """Internal: carries a failure QuoteResponse out of the coalescing cache
    so get_or_fetch never stores it as a good result."""

    def __init__(self, resp: "QuoteResponse") -> None:
        super().__init__(resp.error or "quote_failed")
        self.resp = resp


def _fetch_ltp(
    broker_exchange: str,
    broker_tradingsymbol: str,
    display_exchange: str | None = None,
    display_tradingsymbol: str | None = None,
) -> QuoteResponse:
    """Fetch LTP + depth for one symbol. Falls back to ltp-only on depth failure.

    broker_exchange / broker_tradingsymbol   — resolved contract key for broker.
    display_exchange / display_tradingsymbol — operator-facing symbol for response.
    """
    from backend.brokers.registry import get_market_data_broker

    broker_key    = f"{broker_exchange.upper()}:{broker_tradingsymbol.upper()}"
    disp_exchange = display_exchange or broker_exchange
    disp_sym      = display_tradingsymbol or broker_tradingsymbol
    broker        = get_market_data_broker()

    bid = ask = None
    depth_buy: list[DepthLevel]  = []
    depth_sell: list[DepthLevel] = []
    volume = 0
    ltp    = 0.0
    error: str | None = None

    try:
        ltp, volume, depth_buy, depth_sell, bid, ask = _qt_fetch_full_quote(broker, broker_key)
    except Exception as e:
        logger.warning(f"Quote depth failed for {broker_key}: {e}")
        error = "depth_unavailable"
        try:
            row = (broker.ltp([broker_key]) or {}).get(broker_key) or {}
            ltp = float(row.get("last_price") or 0.0)
        except Exception as e2:
            logger.error(f"Quote LTP fallback failed for {broker_key}: {e2}")
            error = "quote_unavailable"
    if error is None and ltp <= 0:
        error = "no_quote"

    return QuoteResponse(
        tradingsymbol=disp_sym,
        exchange=disp_exchange,
        ltp=ltp,
        tick_size=0.05,
        bid=bid,
        ask=ask,
        depth_buy=depth_buy,
        depth_sell=depth_sell,
        volume=volume,
        error=error,
        stale=error is not None,
    )


async def _fetch_ltp_cached(
    b_exch: str, b_sym: str, d_exch: str, d_sym: str,
) -> QuoteResponse:
    """2s coalescing cache around `_fetch_ltp` (Kite quote ~1 req/s/account).

    Keyed on the broker key only; display names are re-stamped per caller.
    A failure/empty result is never cached (raised through get_or_fetch)."""
    from backend.api.cache import get_or_fetch

    cache_key = f"quote_single:{b_exch.upper()}:{b_sym.upper()}"

    def _fetch() -> QuoteResponse:
        r = _fetch_ltp(b_exch, b_sym, b_exch, b_sym)
        if r.error is not None:
            raise _QuoteFetchFailed(r)
        return r

    try:
        r = await get_or_fetch(cache_key, _fetch, ttl_seconds=2)
    except _QuoteFetchFailed as f:
        r = f.resp
    return msgspec.structs.replace(r, tradingsymbol=d_sym, exchange=d_exch)


_SINGLE_QUOTE_SUBSCRIBED: set = set()


def _subscribe_single_to_ticker(b_exch: str, b_sym: str) -> None:
    """Subscribe one contract to the live ticker, once per process (idempotent).

    Uses subscribe_with_sym (never bare subscribe). Token resolved via
    `_exchange_walk_order`, so an NCO request binds the MCX twin's token,
    never the dead NCO shadow. Best-effort; failures are not remembered."""
    key = (b_exch.upper(), b_sym.upper())
    if key in _SINGLE_QUOTE_SUBSCRIBED:
        return
    try:
        from backend.brokers.registry import get_sparkline_broker
        full_map = _get_today_token_map(get_sparkline_broker())
        for ex in _exchange_walk_order(key[0]):
            tok = full_map.get((key[1], ex))
            if tok is not None:
                from backend.brokers.kite_ticker import get_ticker
                get_ticker().subscribe_with_sym([(tok, key[1])])
                _SINGLE_QUOTE_SUBSCRIBED.add(key)
                return
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"quote: ticker subscribe skipped for {key}: {exc}")


# ── batch_quote helpers ───────────────────────────────────────────────────────


async def _serve_closed_hours_batch(
    keys: list[str],
    key_map,
) -> "BatchQuoteResponse":
    """Return a BatchQuoteResponse served entirely from LKG cache.

    Fires a one-shot broker.quote() warm (cold-start guard) then builds rows
    from get_last_good_ltp_with_ts / get_last_good_quote_with_ts.  All rows
    carry stale=True.

    `as_of` reflects the REAL per-symbol capture time recorded by
    `record_good_ltp`/`record_good_quote` at the moment each LKG value was
    last written live — never `datetime.now()` (that would stamp "now" on
    frozen/stale data, making it look freshly updated on every closed-hours
    poll). `BatchQuoteRow` has no per-row `as_of` field, only a single
    batch-level `as_of` on `BatchQuoteResponse`, so when the batch spans
    multiple symbols with different individual capture times, the OLDEST of
    the real per-symbol timestamps is used — the most conservative choice,
    so the batch never claims to be fresher than its stalest symbol.
    `as_of` is `None` when none of the requested symbols has ever had a
    real capture (fully cold cache) — never fabricated.
    """
    from datetime import datetime, timezone
    from backend.brokers.broker_apis import (
        get_last_good_ltp_with_ts, get_last_good_quote_with_ts,
    )

    logger.debug(f"batch_quote: market closed — serving LKG for {len(keys)} keys")

    # Cold-start warm — one broker.quote() per IST day per key-set signature.
    await _maybe_warm_closed_hours_quotes(keys, key_map)

    refreshed_at_str = datetime.now(timezone.utc).isoformat(timespec="seconds")
    items: list[BatchQuoteRow] = []
    oldest_captured_at: Optional[float] = None
    for k in keys:
        built = _qt_build_lkg_row(k, key_map, get_last_good_ltp_with_ts, get_last_good_quote_with_ts)
        if built is None:
            continue
        row, captured_at = built
        items.append(row)
        if captured_at is not None and (oldest_captured_at is None or captured_at < oldest_captured_at):
            oldest_captured_at = captured_at

    as_of_str: Optional[str] = (
        datetime.fromtimestamp(oldest_captured_at, tz=timezone.utc).isoformat(timespec="seconds")
        if oldest_captured_at is not None
        else None
    )
    return BatchQuoteResponse(
        refreshed_at=refreshed_at_str,
        items=items,
        as_of=as_of_str,
    )


def _record_live_batch_lkg(
    broker_key: str,
    sym: str,
    ltp: float,
    open_: "Optional[float]",
    close: "Optional[float]",
    vol: int,
    oi: int,
    change: float,
    chg_pct: float,
    bid: "Optional[float]",
    ask: "Optional[float]",
) -> None:
    """Persist LKG LTP + quote snapshot for the closed-hours fallback path."""
    resolved_exch, resolved_sym_only = (
        broker_key.split(":", 1) if ":" in broker_key else ("", sym)
    )
    resolved_exch = resolved_exch or None
    if _qt_is_dead_live_quote(ltp, close, vol, bid, ask):
        return  # never persist a dead (no-evidence) quote as last-known-good
    if ltp and ltp > 0:
        _record_good_ltp_live(resolved_sym_only, ltp, resolved_exch)
    _record_good_quote_live(resolved_sym_only, {
        "open":       open_,
        "close":      close,
        "volume":     vol,
        "oi":         oi,
        "change":     change,
        "change_pct": chg_pct,
        "bid":        bid,
        "ask":        ask,
    }, resolved_exch)


async def _subscribe_batch_universe_to_ticker(seen_pairs: list[tuple[str, str]]) -> None:
    """Subscribe the queried universe to the live ticker.

    subscribe_with_sym is idempotent + cheap; safe to call on every batch
    request. Errors swallowed — ticker subscribe is best-effort.
    """
    if not seen_pairs:
        return
    try:
        from backend.brokers.registry import get_sparkline_broker
        _bk = get_sparkline_broker()
        _full_map = await asyncio.to_thread(_get_today_token_map, _bk)
        _sub_pairs: list[tuple[int, str]] = []
        for exch, sym in seen_pairs:
            pref = [exch] + [e for e in _SPARKLINE_EXCHANGES if e != exch]
            for _ex in pref:
                tok = _full_map.get((sym, _ex))
                if tok is not None:
                    _sub_pairs.append((tok, sym))
                    break
        if _sub_pairs:
            from backend.brokers.kite_ticker import get_ticker
            await get_ticker().subscribe_with_sym_async(_sub_pairs)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"batch_quote: ticker subscribe skipped: {exc}")


async def _with_stored_prices(resp: "BatchQuoteResponse", key_map) -> "BatchQuoteResponse":
    """#141: each key follows its own exchange's stored close / previous close."""
    pairs = []
    for row in resp.items:
        key = f"{row.exchange}:{row.tradingsymbol}"
        pairs.append(price_for.pair_of(key_map.input_to_broker.get(key, key)))
    rows = await price_for.overlay(resp.items, pairs, ltp="ltp", close="close",
                                   remember=True)
    return msgspec.structs.replace(resp, items=rows)


async def _tick_dropped(tok) -> bool:
    """#141: ticks of an exchange that is closed (until its next open) are not sent."""
    tokens = _TOKEN_MAP_CACHE.get(_ist_today())
    if tokens is not None and tokens is not _TOKEN_SOURCE[0]:    # rebuilt once per map
        _TOKEN_EXCHANGE.clear()
        _TOKEN_EXCHANGE.update({t: exch for (_, exch), t in tokens.items()})
        _TOKEN_SOURCE[0] = tokens
    exchange = _TOKEN_EXCHANGE.get(tok)
    return bool(exchange) and await price_for.ticks_closed(exchange)


async def _open_ticks(snapshot: dict) -> dict:
    return {tok: v for tok, v in snapshot.items() if not await _tick_dropped(int(tok))}


class QuoteController(Controller):
    path = "/api/quote"
    guards = [auth_or_demo_guard]

    @get("/")
    async def get_quote(
        self,
        exchange: str = Parameter(required=True),
        tradingsymbol: str = Parameter(required=True),
    ) -> QuoteResponse:
        from backend.api.algo.symbol_resolver import resolve_market_data_keys
        try:
            input_key = f"{exchange.upper()}:{tradingsymbol.upper()}"
            key_map = await resolve_market_data_keys([input_key])
            broker_key = key_map.input_to_broker.get(input_key, input_key)
            b_exch, b_sym = broker_key.split(":", 1) if ":" in broker_key else (exchange, tradingsymbol)
            # Best-effort live-tick subscription for the picked contract.
            await asyncio.to_thread(_subscribe_single_to_ticker, b_exch, b_sym)
            return await _fetch_ltp_cached(b_exch, b_sym, exchange, tradingsymbol)
        except Exception as e:
            logger.error(f"Quote API error: {e}")
            raise internal_http_error(e, context="quote")

    @post("/batch")
    async def batch_quote(self, data: BatchQuoteRequest) -> BatchQuoteResponse:
        """One batched broker.quote() across an arbitrary key list.
        Used by the unified market-pulse view on /watchlist to pull
        live LTP / day-change for positions + holdings + underlyings
        without N round-trips.

        Virtual MCX/CDS root symbols (e.g. ``MCX:CRUDEOIL``) are resolved
        to their front-month futures contract before the broker call.
        Response rows are keyed on the ORIGINAL operator-facing symbol so
        the frontend row-lookup (``cMap[exchange:tradingsymbol]``) always
        matches, regardless of which contract is live.

        When all requested exchanges are closed the route skips the broker
        call and returns the last-known-good LTP from the in-process
        _LAST_GOOD_LTP cache (populated during the last market session).
        The `as_of` field in the response is set so the frontend can
        show a staleness hint.
        """
        from datetime import datetime, timezone
        from backend.api.algo.symbol_resolver import resolve_market_data_keys

        # ── Normalise keys ─────────────────────────────────────────────────
        keys = _normalize_batch_keys(data.keys or [])

        # ── Virtual root resolution ────────────────────────────────────────
        # Resolve MCX/CDS bare roots to front-month contracts so broker calls
        # succeed. key_map carries both directions so we can emit response rows
        # keyed on the original operator symbol.
        key_map = await resolve_market_data_keys(keys)

        # ── Closed-hours fast-path ─────────────────────────────────────────
        req_exchanges = _exchanges_from_keys(keys)
        await _qt_prewarm_special_sessions(req_exchanges)
        if (_all_exchanges_closed(req_exchanges)        # NSE pre-open: quote it live
                and not await price_for.any_indicative(req_exchanges)):
            return await _with_stored_prices(
                await _serve_closed_hours_batch(keys, key_map), key_map)

        # ── Live path (market open) ────────────────────────────────────────
        # 2026-10 audit fix: this used to hit Kite's REST quote() directly
        # on EVERY call, with no cache or in-flight coalescing — against
        # Kite's ~1 req/s budget, multiple independent frontend pollers
        # (Pulse grid, derivatives Snapshot, NavStrip) requesting the same
        # symbol set within the same second each triggered their own
        # broker round-trip. A short 2s TTL cache keyed on the resolved
        # broker-key set (sorted + deduped, hashed to bound key length)
        # now sits in front via cache.py's existing get_or_fetch, which
        # also coalesces concurrent identical-key requests onto ONE
        # broker call via its per-key lock. A raised exception propagates
        # out of get_or_fetch uncached (get_or_fetch only writes to the
        # store on a successful fetch — see its own docstring), so a
        # transient failure is retried on the very next request instead
        # of being cached as an empty result.
        quote_data: dict = {}
        if key_map.broker_keys:
            try:
                quote_data = await _get_cached_batch_quote(key_map.broker_keys) or {}
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"Batch quote failed: {exc}")
                quote_data = {}

        # Build rows + seen_pairs (for ticker subscribe) in one pass.
        # seen_pairs tracks ORIGINAL (operator-facing) symbols so the
        # ticker subscribe uses the same sym key that SSE listeners
        # registered for.
        items: list[BatchQuoteRow] = []
        seen_pairs: list[tuple[str, str]] = []
        for k in keys:
            if ":" not in k:
                continue
            row = _build_live_batch_row(k, quote_data, key_map)
            items.append(row)
            exch, sym = k.split(":", 1)
            # Use resolved broker key for ticker subscription — virtual MCX/CDS roots
            # (e.g. "MCX:CRUDEOIL") have no instrument token; only the actual front-month
            # contract (e.g. "MCX:CRUDEOIL26OCTFUT") can be subscribed.
            broker_key = key_map.input_to_broker.get(k, k)
            bk_exch, bk_sym = broker_key.split(":", 1) if ":" in broker_key else (exch, sym)
            seen_pairs.append((bk_exch.upper(), bk_sym.upper()))

            # Record LKG for closed-hours fallback.  Key by the RESOLVED
            # broker symbol so virtual roots (MCX:CRUDEOIL → CRUDEOIL26JUNFUT)
            # persist under the same key both live-path and closed-hours
            # readers use.
            if quote_data.get(broker_key):
                _record_live_batch_lkg(
                    broker_key, sym, row.ltp, row.open, row.close,
                    row.volume, row.oi, row.change, row.change_pct, row.bid, row.ask,
                )

        # Subscribe the queried universe to the live ticker so SSE starts
        # streaming LTP for these symbols immediately.
        await _subscribe_batch_universe_to_ticker(seen_pairs)

        return await _with_stored_prices(BatchQuoteResponse(
            refreshed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            items=items,
        ), key_map)


# ── Sparkline warm-state (for /api/admin/health) ─────────────────────────────
# These two module-level vars are read by health.py; they are updated by
# warm_sparkline_cache after each warm cycle. The legacy in-process disk
# cache has been retired — historical bars are served by ohlcv_store
# and today's intraday bars by intraday_store.

_spark_warm_symbols: int = 0
_spark_warm_at: Optional[str] = None   # ISO-8601 UTC string

# ── Instrument token-map cache ────────────────────────────────────────────────
# broker.instruments(exchange) returns ~500 kB per exchange; fetching all
# exchanges on every sparkline request wasted 4-5 blocking HTTP round-trips
# even when the entire past-cache was warm and no historical fetch was needed.
# Cache the union map for the day; it only changes at midnight IST.
# Key: IST date string.  Value: {(tradingsymbol, exchange) → instrument_token}.
_TOKEN_MAP_CACHE: dict[str, dict[tuple[str, str], int]] = {}
_TOKEN_MAP_LOCK = threading.Lock()

from backend.shared.exchanges import SPARKLINE_EXCHANGES as _SPARKLINE_EXCHANGES  # noqa: E402

_TOKEN_EXCHANGE: dict = {}              # reverse of today's token map, for tick filtering
_TOKEN_SOURCE: list = [None]            # the map it was built from


def _qt_read_instr_store_tier1(today: str) -> "dict[tuple[str, str], int] | None":
    """Read the instruments_store Tier-1 memory cache.

    Returns the merged token map when ALL sparkline exchanges are warmed,
    or None when incomplete or unavailable.
    """
    try:
        from backend.api.persistence.instruments_store import (
            _MEM_CACHE as _instr_mem,
            _SPARKLINE_EXCHANGES as _INSTR_EXCHS,
            _purge_stale,
        )
        _purge_stale(today)
        warm_keys = {(today, exch) for exch in _INSTR_EXCHS}
        if not warm_keys.issubset(_instr_mem.keys()):
            return None
        union: dict[tuple[str, str], int] = {}
        for exch in _INSTR_EXCHS:
            cached_exch = _instr_mem.get((today, exch))
            if cached_exch:
                union.update(cached_exch)
        return union if union else None
    except Exception:
        return None


@ssot_fetch(mode="coalesce", key=lambda broker: _ist_today())
def _get_today_token_map(broker) -> dict[tuple[str, str], int]:  # type: ignore[no-untyped-def]
    """Return the day-cached {(tradingsymbol, exchange) → token} map.

    Read priority:
      1. instruments_store._MEM_CACHE (Tier 1) — O(1) sync read.
      2. Module-level _TOKEN_MAP_CACHE — used before persistent store is warmed.
      3. Live broker.instruments() walk — @ssot_fetch(coalesce) ensures only ONE
         thread executes the broker download; all concurrent callers share the
         single in-flight result.

    Always called via asyncio.to_thread — must stay synchronous.
    """
    today = _ist_today()

    # ── Tier 1: instruments_store memory cache ─────────────────────────────────
    union = _qt_read_instr_store_tier1(today)
    if union:
        with _TOKEN_MAP_LOCK:
            _TOKEN_MAP_CACHE[today] = union
        return union

    # ── Tier 2: module-level cache ────────────────────────────────────────────
    with _TOKEN_MAP_LOCK:
        cached = _TOKEN_MAP_CACHE.get(today)
        if cached is not None:
            return cached

    # ── Tier 3: live broker fetch ─────────────────────────────────────────────
    # @ssot_fetch(coalesce) on this function guarantees only one thread reaches
    # here for the same key (today's date); concurrent callers wait on the
    # in-flight threading.Event and share the result.
    new_map = _qt_broker_token_map(broker)
    with _TOKEN_MAP_LOCK:
        for k in list(_TOKEN_MAP_CACHE):
            if k != today:
                _TOKEN_MAP_CACHE.pop(k, None)
        _TOKEN_MAP_CACHE[today] = new_map
    return new_map


def _ist_today() -> str:
    """Return today's date in IST as YYYY-MM-DD."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    except Exception:
        # Fallback: UTC+5:30
        return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")


# ── Sparkline schemas ─────────────────────────────────────────────────────────


# ---------------------------------------------------------------------------
# Unified sparkline series composer (hardening: single-source truth + reason)
# ---------------------------------------------------------------------------


# ── batch_sparkline helpers ───────────────────────────────────────────────────


async def _normalize_sparkline_symbols(
    syms: list["SparklineSymbol"],
) -> tuple[list["SparklineSymbol"], dict[str, str]]:
    """Resolve MCX/CDS bare roots to front-month contracts.

    Returns ``(norm_syms, orig_to_resolved)`` where orig_to_resolved maps
    original bare symbol → resolved contract symbol for dual-write in Step 4.
    """
    from backend.api.algo.symbol_resolver import _strip_next

    norm_syms: list[SparklineSymbol] = []
    orig_to_resolved: dict[str, str] = {}
    for sym_obj in syms:
        sym  = sym_obj.tradingsymbol.upper().strip()
        exch = (sym_obj.exchange or "NSE").upper().strip()
        original_sym = sym
        root, is_next = _strip_next(sym)
        is_bare_root = root.isalpha() and len(root) <= 12
        if exch == "MCX" and is_bare_root:
            sym = await _qt_resolve_mcx_sym(sym, root, is_next)
        elif exch == "CDS" and is_bare_root:
            sym = await _qt_resolve_cds_sym(sym, root, is_next)
        if sym != original_sym:
            orig_to_resolved[original_sym] = sym
        norm_syms.append(SparklineSymbol(tradingsymbol=sym, exchange=exch))
    return norm_syms, orig_to_resolved


async def _fetch_bars_parallel(
    norm_syms: list["SparklineSymbol"],
    from_daily: "date",
    yesterday: "date",
    today_date: "date",
    days: int,
    db_only: bool,
) -> tuple[dict[str, list[float]], dict[str, list[float]]]:
    """Fetch daily closes and today's 30-min bars in parallel for all symbols.

    Returns ``(past_result, today_result)`` dicts keyed by tradingsymbol.
    """
    from backend.api.persistence import ohlcv_store as _ohlcv_store
    from backend.api.persistence import intraday_store as _intraday_store

    async def _fetch_daily(sym_obj: SparklineSymbol) -> tuple[str, list[float]]:
        try:
            bars = await _ohlcv_store.get_or_fetch_daily(
                sym_obj.tradingsymbol, sym_obj.exchange,
                from_d=from_daily, to_d=yesterday,
                db_only=db_only,
            )
            closes = [b["close"] for b in bars]
            if len(closes) > (days - 1):
                closes = closes[-(days - 1):]
            return sym_obj.tradingsymbol, closes
        except Exception as exc:
            logger.debug(f"sparkline: ohlcv_store miss for {sym_obj.tradingsymbol}: {exc}")
            return sym_obj.tradingsymbol, []

    async def _fetch_intraday(sym_obj: SparklineSymbol) -> tuple[str, list[float]]:
        try:
            bars = await _intraday_store.get_or_fetch_intraday(
                sym_obj.tradingsymbol, sym_obj.exchange,
                on_date=today_date, interval="30minute",
                db_only=db_only,
            )
            closes = [b["close"] for b in bars]
            return sym_obj.tradingsymbol, closes
        except Exception as exc:
            logger.debug(f"sparkline: intraday_store miss for {sym_obj.tradingsymbol}: {exc}")
            return sym_obj.tradingsymbol, []

    # Cap concurrency at 3 so a cold cache with 100 symbols doesn't fire 200
    # simultaneous broker calls and saturate Kite's 3 req/s quota.
    _req_sem = asyncio.Semaphore(3)

    async def _daily_throttled(s: SparklineSymbol) -> tuple[str, list[float]]:
        async with _req_sem:
            return await _fetch_daily(s)

    async def _intraday_throttled(s: SparklineSymbol) -> tuple[str, list[float]]:
        async with _req_sem:
            return await _fetch_intraday(s)

    daily_res, intraday_res = await asyncio.gather(
        asyncio.gather(*[_daily_throttled(s) for s in norm_syms]),
        asyncio.gather(*[_intraday_throttled(s) for s in norm_syms]),
    )
    return dict(daily_res), dict(intraday_res)


async def _self_heal_empty_bars(
    norm_syms: list["SparklineSymbol"],
    past_result: dict[str, list[float]],
    today_result: dict[str, list[float]],
    from_daily: "date",
    yesterday: "date",
    today_date: "date",
    days: int,
) -> None:
    """Step 1b: bypass db_only guard for symbols with no data at all.

    Mutates past_result / today_result in-place. Fires broker calls only when
    broker is not in rate-limit cool-off. Guards: one-time structured log per
    (sym, exch) per 60 s via _self_heal_log_once.
    """
    from backend.api.helpers.self_heal_log import _self_heal_log_once
    from backend.api.persistence.backfill import _price_broker_in_cooloff
    from backend.api.persistence import ohlcv_store as _ohlcv_store
    from backend.api.persistence import intraday_store as _intraday_store

    if await asyncio.to_thread(_price_broker_in_cooloff):
        return

    heal_syms = [
        s for s in norm_syms
        if not past_result.get(s.tradingsymbol)
        and not today_result.get(s.tradingsymbol)
    ]
    if not heal_syms:
        return

    await _qt_run_heal_tasks(
        heal_syms, past_result, today_result,
        _ohlcv_store, _intraday_store,
        from_daily, yesterday, today_date, days,
    )
    for s in heal_syms:
        _self_heal_log_once(s.tradingsymbol, s.exchange, 0, days)


async def _fill_from_daily_book_sparkline(
    miss_syms: list["SparklineSymbol"],
    past_result: dict[str, list[float]],
    orig_to_resolved: dict[str, str],
) -> None:
    """Tier 4 fallback: read daily_book sparkline snapshots when stores are cold.

    Mutates past_result in-place. Never raises. Only called in db_only mode.
    """
    if not miss_syms:
        return
    miss_tradingsymbols = [s.tradingsymbol for s in miss_syms]
    miss_syms_set = set(miss_tradingsymbols)
    resolved_to_bare: dict[str, str] = {v: k for k, v in orig_to_resolved.items()}
    candidate_syms = list(_build_sparkline_candidate_syms(miss_tradingsymbols, orig_to_resolved))
    if not candidate_syms:
        return
    try:
        db_rows = await _qt_query_daily_book_sparkline(candidate_syms)
        _qt_apply_db_sparkline_rows(
            db_rows, miss_syms_set, orig_to_resolved, resolved_to_bare, past_result
        )
    except Exception as exc:
        logger.warning(f"sparkline tier4: daily_book fallback failed: {exc}")


async def _build_spark_token_map(
    norm_syms: list["SparklineSymbol"],
) -> dict[str, int]:
    """Step 2: build {tradingsymbol → instrument_token} map and subscribe to ticker.

    CRITICAL: uses subscribe_with_sym so the ticker's _token_to_sym map is
    populated — without it SSE tick payloads carry sym="" and the frontend
    quoteStream filter silently drops every tick.
    Returns an empty dict on any failure (best-effort).
    """
    from backend.brokers.kite_ticker import get_ticker

    token_map: dict[str, int] = {}
    try:
        from backend.brokers.registry import get_sparkline_broker as _sb
        _bk = _sb()
        _full_map = await asyncio.to_thread(_get_today_token_map, _bk)
        for s in norm_syms:
            if s.tradingsymbol in token_map:
                continue
            pref = _exchange_walk_order(s.exchange)
            for _ex in pref:
                tok = _full_map.get((s.tradingsymbol, _ex))
                if tok is not None:
                    token_map[s.tradingsymbol] = tok
                    break
    except Exception as _exc:
        logger.warning(f"sparkline: token lookup failed: {_exc}")

    ticker = get_ticker()
    if token_map:
        await ticker.subscribe_with_sym_async(
            [(tok, sym) for sym, tok in token_map.items()]
        )
    return token_map


async def _resolve_spark_ltps(
    norm_syms: list["SparklineSymbol"],
    spark_market_closed: bool,
) -> dict[str, float]:
    """Steps 2+3 orchestrator: token map → tick_map pass → broker.ltp fallback.

    Returns ``ltp_map`` keyed by ``'EXCHANGE:SYMBOL'`` strings.
    """
    from backend.brokers.kite_ticker import get_ticker
    from backend.brokers.broker_apis import record_good_ltp as _record_ltp

    # Step 2: build token map + subscribe ticker
    token_map = await _build_spark_token_map(norm_syms)

    key_to_token: dict[str, int] = {
        f"{s.exchange}:{s.tradingsymbol}": token_map[s.tradingsymbol]
        for s in norm_syms
        if s.tradingsymbol in token_map
    }
    quote_keys = [f"{s.exchange}:{s.tradingsymbol}" for s in norm_syms]
    ltp_map: dict[str, float] = {}

    # Step 3 Pass 1: tick map (zero Kite quota)
    ticker = get_ticker()
    ticker_hits: list[str] = []
    miss_keys: list[str] = []
    for qk in quote_keys:
        tok = key_to_token.get(qk)
        if tok is not None:
            ltp_val = ticker.get_ltp(tok)
            if ltp_val is not None:
                ltp_map[qk] = ltp_val
                ticker_hits.append(qk)
                _record_ltp(qk, ltp_val)  # scoped "EXCH:SYM" key
            else:
                miss_keys.append(qk)
        else:
            miss_keys.append(qk)

    if ticker_hits:
        logger.debug(
            f"sparkline: {len(ticker_hits)} LTP(s) from tick_map, "
            f"{len(miss_keys)} fallback to broker.ltp()"
        )

    # Step 3 Pass 2: broker.ltp() for misses
    await _fill_ltp_from_broker(miss_keys, spark_market_closed, ltp_map)
    return ltp_map


def _qt_log_spark_empty(
    sym: str,
    exchange: str,
    reason: str,
    past: list,
    today_bars: list,
    ltp_val: "float | None",
    market_closed: bool,
) -> None:
    """Emit a throttled [SPARK-EMPTY] structured log line (at most once per hour per symbol)."""
    _layer_map = {
        "warm_universe_empty":    "tier1_2_cache",
        "historical_fetch_fail":  "tier3_broker",
        "spark_past_cache_miss":  "tier1_past_cache",
        "spark_today_cache_miss": "tier1_today_cache",
    }
    _layer = _layer_map.get(reason, "unknown")
    _now = _time_mod.monotonic()
    _key = (sym, exchange)
    if _now - _spark_empty_last_log.get(_key, 0.0) >= 3600:
        _spark_empty_last_log[_key] = _now
        logger.info(
            f"[SPARK-EMPTY] symbol={exchange}:{sym} "
            f"reason={reason} cache_layer={_layer} "
            f"past={len(past)} today={len(today_bars)} "
            f"ltp={ltp_val} market_closed={market_closed}"
        )


def _compose_and_dual_write(
    norm_syms: list["SparklineSymbol"],
    past_result: dict[str, list[float]],
    today_result: dict[str, list[float]],
    ltp_map: dict[str, float],
    orig_to_resolved: dict[str, str],
    spark_market_closed: bool,
) -> dict[str, list[float]]:
    """Step 4: compose result series and dual-write original bare names.

    Returns the result dict keyed by tradingsymbol (including aliases).
    Emits throttled [SPARK-EMPTY] structured log when a symbol has no data.
    """
    from backend.brokers.broker_apis import get_last_good_ltp as _get_last_ltp

    result: dict[str, list[float]] = {}
    for sym_obj in norm_syms:
        sym  = sym_obj.tradingsymbol
        past = past_result.get(sym, [])
        today_bars = today_result.get(sym, [])
        ltp_val = _qt_resolve_ltp_val(
            sym, f"{sym_obj.exchange}:{sym}", ltp_map, spark_market_closed, _get_last_ltp
        )
        series, _compose_reason = compose_sparkline_series(
            past=past,
            today_bars=today_bars,
            ltp_val=ltp_val,
            market_closed=spark_market_closed,
        )
        if not series:
            _qt_log_spark_empty(sym, sym_obj.exchange, _compose_reason, past, today_bars, ltp_val, spark_market_closed)
        if series:
            result[sym] = series
            # Dual-write: also store under the original bare watchlist name
            # so the frontend renderer's sparklines[row.tradingsymbol] lookup
            # hits for MCX/CDS symbols whose tradingsymbol on the grid is the
            # bare commodity/currency name, not the resolved front-month contract.
            for bare, resolved_name in orig_to_resolved.items():
                if resolved_name == sym:
                    result[bare] = series
    return result


def _qt_batch_spark_log_db_only() -> None:
    """Emit a rate-limited log line when sparkline is running in db_only mode."""
    global _spark_db_only_last_log
    _now_ts = _time_mod.time()
    if _now_ts - _spark_db_only_last_log >= 60.0:
        _spark_db_only_last_log = _now_ts
        logger.info(
            "sparkline: db_only active — market closed, "
            "serving Tier 1+2 only (no broker calls)"
        )


async def _qt_batch_spark_db_fallback(
    db_only: bool,
    norm_syms: list,
    past_result: dict,
    today_result: dict,
    orig_to_resolved: dict,
) -> None:
    """Run daily_book Tier-4 + self-heal fallbacks when db_only is active."""
    if not db_only:
        return
    miss_syms = [
        s for s in norm_syms
        if not past_result.get(s.tradingsymbol)
        and not today_result.get(s.tradingsymbol)
    ]
    if miss_syms:
        await _fill_from_daily_book_sparkline(miss_syms, past_result, orig_to_resolved)


class SparklineController(Controller):
    path = "/api/quotes"
    guards = [auth_or_demo_guard]

    @post("/sparkline", status_code=200)
    async def batch_sparkline(self, data: SparklineRequest) -> SparklineResponse:
        """
        POST /api/quotes/sparkline

        Returns the last N daily close prices (oldest first) for each
        requested symbol, with today's 30-minute intraday closes and the
        current LTP appended as the final points. Used by the /pulse
        sparkline column.

        Three-tier read path (via persistence stores):
        - Past (days-1) daily closes: ohlcv_store (Tier 1 mem → Tier 2 DB →
          Tier 3 broker). historical_data budget shared with the stores.
        - Today's 30-minute bars: intraday_store (5-min TTL, same tier stack).
        - Live LTP: ticker._tick_map (zero quota) → broker.ltp() fallback.

        Missing / un-resolvable symbols are silently omitted (no 404).
        Broker unreachable → empty data dict instead of 502.
        """
        syms = data.symbols or []
        if not syms:
            return SparklineResponse(data={}, refreshed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        if len(syms) > 100:
            raise HTTPException(status_code=400, detail="symbols cap is 100")

        days = max(1, min(int(data.days), 90))
        today = _ist_today()
        today_date = date.fromisoformat(today)
        yesterday  = today_date - timedelta(days=1)
        from_daily = today_date - timedelta(days=days + 5)  # +5 buffer for weekends/holidays

        # ── Normalise + resolve virtual MCX/CDS roots ─────────────────────
        norm_syms, orig_to_resolved = await _normalize_sparkline_symbols(syms)

        # ── Determine db_only mode ─────────────────────────────────────────
        _mkt_open: bool = await asyncio.to_thread(_any_segment_open)
        db_only: bool = not _mkt_open
        if db_only:
            _qt_batch_spark_log_db_only()

        # ── Step 1: Past daily closes + today's intraday bars (parallel) ──
        past_result, today_result = await _fetch_bars_parallel(
            norm_syms, from_daily, yesterday, today_date, days, db_only,
        )

        # ── Step 1b+c: Tier 4 + self-heal when db_only ───────────────────
        await _qt_batch_spark_db_fallback(
            db_only, norm_syms, past_result, today_result, orig_to_resolved,
        )
        if db_only:
            await _self_heal_empty_bars(
                norm_syms, past_result, today_result,
                from_daily, yesterday, today_date, days,
            )

        # ── Steps 2+3: token map + LTP (tick_map → broker.ltp fallback) ───
        req_exchs_spark = {s.exchange.upper() for s in norm_syms}
        await _qt_prewarm_special_sessions(req_exchs_spark)
        spark_market_closed = _all_exchanges_closed(req_exchs_spark)
        ltp_map = await _resolve_spark_ltps(norm_syms, spark_market_closed)

        sparkline_as_of: Optional[str] = (
            datetime.now(timezone.utc).isoformat(timespec="seconds")
            if spark_market_closed else None
        )

        # ── Step 4: Compose result series + dual-write bare names ─────────
        result = _compose_and_dual_write(
            norm_syms, past_result, today_result,
            ltp_map, orig_to_resolved, spark_market_closed,
        )

        return SparklineResponse(
            data=result,
            refreshed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            as_of=sparkline_as_of,
        )

    @get("/stream")
    async def quote_stream(self, request: Request) -> ServerSentEvent:
        """
        GET /api/quotes/stream

        Server-Sent Events stream of LTP ticks from the KiteTicker
        WebSocket. Clients open this via the browser's EventSource API
        and receive per-tick deltas without polling.

        Protocol:
          event: snapshot   — sent once on connect; data is a JSON object
                              mapping token (string) → {ltp, sym}. Lets the
                              client populate its LTP map immediately.
          event: tick       — one per instrument per Kite tick frame; data
                              is {"tok":<int>, "sym":<str>, "ltp":<float>,
                              "ts":<unix-seconds>}.
          event: heartbeat  — sent every 30 s when no tick arrives, so
                              load-balancers / proxies don't kill the idle
                              connection. data is "1".

        Backpressure:
          Each SSE client owns a private asyncio.Queue(maxsize=1000).
          If the client reads slower than the tick rate, put_nowait silently
          drops ticks (QueueFull is swallowed in BroadcastBus._put_nowait).
          The client reconnects via EventSource retry — it will receive a
          fresh snapshot on reconnect and resume from current state.

        Security:
          Protected by auth_or_demo_guard at the controller level.
          Demo sessions receive the same tick stream as authenticated
          users — ticks carry no personally-identifiable information,
          only public market prices.
        """
        from backend.brokers.kite_ticker import get_ticker

        ticker = get_ticker()

        async def _event_gen() -> AsyncGenerator:
            queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
            ticker.bus.register(queue)
            try:
                # Initial snapshot so the client has a starting LTP map
                # without waiting for the first tick.
                yield {"event": "version", "data": json.dumps({"hash": _SERVER_HASH})}
                snap = await _open_ticks(ticker.snapshot())
                yield {"event": "snapshot", "data": json.dumps(snap)}

                while True:
                    # 30-second heartbeat timeout — keeps the connection
                    # alive through proxies / load-balancers that drop
                    # idle connections. Kite ticks every ~1 s during market
                    # hours so in practice heartbeats only fire off-hours.
                    try:
                        payload = await asyncio.wait_for(queue.get(), timeout=30.0)
                        if not await _tick_dropped(payload.get("tok")):
                            yield {"event": "tick", "data": json.dumps(payload)}
                    except asyncio.TimeoutError:
                        yield {"event": "heartbeat", "data": "1"}
            finally:
                ticker.bus.unregister(queue)

        return ServerSentEvent(_event_gen())


# ── Background warm helper ────────────────────────────────────────────────────


async def _qt_warm_build_token_map(
    norm: list[tuple[str, str]],
) -> "dict[str, int]":
    """Build {tradingsymbol → token} map for the warm run. Best-effort."""
    token_map: dict[str, int] = {}
    try:
        from backend.brokers.registry import get_sparkline_broker
        broker = get_sparkline_broker()
        _full_map = await asyncio.to_thread(_get_today_token_map, broker)
        for sym_n, exch_n in norm:
            if sym_n in token_map:
                continue
            for ex in _exchange_walk_order(exch_n):
                tok = _full_map.get((sym_n, ex))
                if tok is not None:
                    token_map[sym_n] = tok
                    break
    except Exception as exc:
        logger.warning(f"sparkline warm: instrument lookup failed: {exc}")
    return token_map


async def warm_sparkline_cache(symbols: list[tuple[str, str]], days: int = 5) -> int:
    """Pre-warm ohlcv_store + intraday_store for the given (tradingsymbol, exchange) pairs.

    Called by _task_sparkline_warm at market open and app startup.
    Returns the count of symbols where at least daily data was loaded.
    """
    global _spark_warm_symbols, _spark_warm_at

    if not symbols:
        return 0

    today = _ist_today()
    today_date = date.fromisoformat(today)
    yesterday  = today_date - timedelta(days=1)
    from_daily = today_date - timedelta(days=days + 5)

    from backend.api.persistence import ohlcv_store as _ohlcv_store
    from backend.api.persistence import intraday_store as _intraday_store

    norm: list[tuple[str, str]] = [
        (sym.upper().strip(), exch.upper().strip()) for sym, exch in symbols
    ]

    token_map = await _qt_warm_build_token_map(norm)
    if token_map:
        await _ticker_seed_early(token_map)

    cached_count, intraday_count = await _qt_warm_run_stores(
        norm, _ohlcv_store, _intraday_store, from_daily, yesterday, today_date,
    )

    if intraday_count:
        logger.info(f"sparkline warm: intraday warmed {intraday_count}/{len(norm)} symbols")

    _spark_warm_symbols = cached_count
    _spark_warm_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    logger.info(f"sparkline warm: daily warmed {cached_count}/{len(norm)} symbols for {today}")
    return cached_count
