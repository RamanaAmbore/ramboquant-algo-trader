"""Last-known-good LTP / quote caches.

Pure no-behaviour extraction from broker_apis.py; broker_apis re-exports every
name below so ``backend.brokers.broker_apis.<name>`` keeps working.
"""
import threading
import time as _time

from backend.brokers.lkg_keys import _lkg_key, _lkg_lookup

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.brokers.broker_apis")


_LAST_GOOD_LTP: dict[str, tuple[float, float]] = {}
_LAST_GOOD_LTP_LOCK = threading.Lock()
_LAST_GOOD_LTP_TTL_S: float = 3600.0  # 1 hour



def is_dead_quote(
    ltp, close, volume, bid, ask,
) -> bool:
    """True for a quote that carries no market evidence: ltp equals the
    previous close, nothing has traded today and there is no bid or ask.

    The conjunction is deliberately narrow. Genuinely illiquid live
    options routinely show volume 0 (and often one-sided depth), but they
    either have a bid/ask or an ltp that moved off close. Only the
    all-absent combination (the NCO shadow-contract shape: ltp==close,
    volume 0, empty depth) is treated as dead. Callers: the live /api/quote
    batch path applies it only while the segment is open (a closed segment
    keeps today's behaviour), while quote.py's LKG warm path applies it
    regardless of open state so a dead quote is never persisted as LKG.
    """
    try:
        l = float(ltp or 0)
        c = float(close or 0)
        v = float(volume or 0)
    except (TypeError, ValueError):
        return False
    if not (l > 0 and c > 0 and abs(l - c) < 1e-9 and v == 0):
        return False
    return not (bid or 0) and not (ask or 0)


def record_good_ltp(symbol: str, ltp: float, exchange: "str | None" = None) -> None:
    """Record `ltp` as the last-known-good price for `symbol`.

    Only writes when ltp > 0.  Thread-safe."""
    if not symbol or not (ltp > 0):
        return
    now = _time.time()
    with _LAST_GOOD_LTP_LOCK:
        _LAST_GOOD_LTP[_lkg_key(symbol, exchange)] = (now, float(ltp))


def get_last_good_ltp(
    symbol: str, max_age_s: float = _LAST_GOOD_LTP_TTL_S, exchange: "str | None" = None
) -> float | None:
    """Return the cached last-known-good LTP for `symbol` if it was
    recorded within the last `max_age_s` seconds, else None.

    Thread-safe read; returns None when symbol unknown or entry expired."""
    if not symbol:
        return None
    now = _time.time()
    with _LAST_GOOD_LTP_LOCK:
        entry = _lkg_lookup(_LAST_GOOD_LTP, symbol, exchange)
    if entry is None:
        return None
    ts, ltp = entry
    if now - ts > max_age_s:
        return None
    return ltp


def get_last_good_ltp_with_ts(
    symbol: str, max_age_s: float = _LAST_GOOD_LTP_TTL_S, exchange: "str | None" = None
) -> "tuple[float, float] | None":
    """Like `get_last_good_ltp`, but also returns the real unix timestamp
    the value was captured at (`record_good_ltp`'s own `now`), so callers
    that must display an honest "data last updated" indicator (e.g. a
    closed-hours `as_of` field) never substitute `datetime.now()` for the
    actual capture time.

    Returns `(ltp, captured_at_unix_ts)`, or `None` when `symbol` is
    unknown or the entry has expired — never fabricates a timestamp for a
    cold cache."""
    if not symbol:
        return None
    now = _time.time()
    with _LAST_GOOD_LTP_LOCK:
        entry = _lkg_lookup(_LAST_GOOD_LTP, symbol, exchange)
    if entry is None:
        return None
    ts, ltp = entry
    if now - ts > max_age_s:
        return None
    return (ltp, ts)


# ---------------------------------------------------------------------------
# Last-known-good QUOTE cache (open/close/volume/oi/change)
# ---------------------------------------------------------------------------
# Companion to _LAST_GOOD_LTP.  While the LTP cache holds the most recent
# scalar price per symbol, this one holds the full non-LTP snapshot fields
# (open, close, volume, oi, change, change_pct, bid, ask) so /api/quote/batch
# can serve real values during closed hours instead of dropping every
# non-LTP field to null.
#
# Shape: {"EXCH:SYMBOL": (unix_ts, {open, close, volume, oi, change, change_pct, bid, ask})}
# Populated by batch_quote's live path (successful broker.quote() response).
# Read by batch_quote's closed-hours path (skip broker call).
# TTL: 24h — same window used by the closed-hours LTP fallback so both
# scalar and snapshot fields survive Fri→Mon dark windows and one-day
# holidays.  Process restart clears the dict (in-memory by design; next
# session's live path repopulates).
_LAST_GOOD_QUOTE: dict[str, tuple[float, dict]] = {}
_LAST_GOOD_QUOTE_LOCK = threading.Lock()
_LAST_GOOD_QUOTE_TTL_S: float = 86400.0  # 24 hours


def record_good_quote(symbol: str, fields: dict, exchange: "str | None" = None) -> None:
    """Record `fields` as the last-known-good non-LTP snapshot for `symbol`.

    Only writes when at least one meaningful field (open, close, volume, oi)
    is non-null/non-zero — silently drops empty payloads so a broker miss
    doesn't overwrite a real prior snapshot.  Thread-safe."""
    if not symbol or not isinstance(fields, dict):
        return
    # Guard: don't clobber a real prior snapshot with an empty broker response.
    _meaningful = any(
        fields.get(k) not in (None, 0, 0.0)
        for k in ("open", "close", "volume", "oi")
    )
    if not _meaningful:
        return
    now = _time.time()
    # Copy so caller mutations don't leak into the cache.
    _clean = {
        k: fields.get(k)
        for k in ("open", "close", "volume", "oi", "change", "change_pct", "bid", "ask")
    }
    with _LAST_GOOD_QUOTE_LOCK:
        _LAST_GOOD_QUOTE[_lkg_key(symbol, exchange)] = (now, _clean)


def get_last_good_quote(
    symbol: str, max_age_s: float = _LAST_GOOD_QUOTE_TTL_S, exchange: "str | None" = None
) -> dict | None:
    """Return the cached last-known-good non-LTP snapshot for `symbol` if it
    was recorded within `max_age_s`, else None.

    Thread-safe.  Returned dict is a shallow copy so callers may mutate it."""
    if not symbol:
        return None
    now = _time.time()
    with _LAST_GOOD_QUOTE_LOCK:
        entry = _lkg_lookup(_LAST_GOOD_QUOTE, symbol, exchange)
    if entry is None:
        return None
    ts, payload = entry
    if now - ts > max_age_s:
        return None
    return dict(payload)


def get_last_good_quote_with_ts(
    symbol: str, max_age_s: float = _LAST_GOOD_QUOTE_TTL_S, exchange: "str | None" = None
) -> "tuple[dict, float] | None":
    """Like `get_last_good_quote`, but also returns the real unix timestamp
    the snapshot was captured at, for the same reason as
    `get_last_good_ltp_with_ts` above.

    Returns `(snapshot_dict, captured_at_unix_ts)`, or `None` when
    `symbol` is unknown or the entry has expired — never fabricates a
    timestamp for a cold cache."""
    if not symbol:
        return None
    now = _time.time()
    with _LAST_GOOD_QUOTE_LOCK:
        entry = _lkg_lookup(_LAST_GOOD_QUOTE, symbol, exchange)
    if entry is None:
        return None
    ts, payload = entry
    if now - ts > max_age_s:
        return None
    return (dict(payload), ts)
