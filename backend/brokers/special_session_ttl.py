"""Bounded freshness + explicit invalidation for the special-session caches
(GAP-26, #25).

``_SPECIAL_SESSION_CACHE`` (broker_apis) and ``_MARKET_STATUS_CACHE``
(background_tasks.market_status) were keyed on the IST date only, so a
``market_special_sessions`` row added after the first resolve of the day
(for example a Muhurat session) stayed invisible until a restart and the
order gate answered 409. Entries now also expire after ``TTL_S`` seconds, and
``invalidate()`` clears both caches at once (admin route).

Entries written without a stamp (tests, older call sites) count as fresh, so
the date key keeps its prior meaning.
"""
from __future__ import annotations

import time

TTL_S: float = 300.0
_STAMPS: dict[str, float] = {}


def put(cache: dict, exch: str, today, rows) -> None:
    cache[exch] = (today, rows)
    _STAMPS[exch] = time.monotonic()


def fresh(exch: str, cached, today) -> bool:
    if not cached or cached[0] != today:
        return False
    ts = _STAMPS.get(exch)
    return ts is None or (time.monotonic() - ts) < TTL_S


_STATUS_AT: float = 0.0


def status_stamp() -> None:
    global _STATUS_AT
    _STATUS_AT = time.monotonic()


def status_fresh() -> bool:
    return _STATUS_AT == 0.0 or (time.monotonic() - _STATUS_AT) < TTL_S


def invalidate(exchange: "str | None" = None) -> int:
    """Drop cached special sessions (one exchange or all) and force the
    market-status cache to re-resolve on its next call. Returns keys dropped."""
    from backend.brokers import broker_apis
    from backend.api.background_tasks import market_status
    cache = broker_apis._SPECIAL_SESSION_CACHE
    keys = [k for k in list(cache) if not exchange or k == exchange.upper().strip()]
    for k in keys:
        cache.pop(k, None)
        _STAMPS.pop(k, None)
    market_status._MARKET_STATUS_CACHE_DATE = None
    return len(keys)
