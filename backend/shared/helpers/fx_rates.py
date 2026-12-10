"""
Daily INR-based FX rate fetch + 2-tier cache.

Display-only — this feeds the navbar currency selector's conversion
(frontend `moneyFmt.js`), never a trading input, so there is no
safety-critical gating here. Correctness that DOES matter: never
silently serve a rate table stale beyond 7 days as if it were fresh,
and never let a bad/garbled response corrupt every downstream money
figure by a wrong multiplier.

Source: https://api.exchangerate-api.com/v4/latest/INR — a free,
keyless, no-signup FX endpoint. Confirmed reachable and returning the
expected `{"base": "INR", "date": "...", "rates": {...}}` shape at the
time this module was written (verified via a live `curl`, not assumed
— see `backend/tests/test_fx_rates.py`'s module docstring for the
captured sample). `_parse()` still tolerates minor shape drift
defensively (missing `date`, extra top-level keys, a non-dict `rates`)
since a free third-party endpoint can change its response shape with
no notice and no deprecation window.

Fetch uses `urllib.request`, not `httpx` — per this codebase's own
documented convention in CLAUDE.md "Things to Avoid": the prod server
resolves a bare hostname to IPv6 first via happy-eyeballs, and
`urllib.request`'s `getaddrinfo` ordering picks IPv4, matching
`send_ntfy_alert()` (`alert_utils.py`). Unlike that alert call, this
one is awaited from a request path, so the blocking `urlopen()` call
is always run via `asyncio.to_thread()` — `ramboq_api` runs
`--workers 1` (see CLAUDE.md), so a bare synchronous network call on
the event-loop thread would stall every other in-flight request for
the duration of the fetch.

Two cache tiers, both keyed off ONE successful-fetch timestamp:
  1. In-process module-level dict — fast path, no I/O, no lock needed
     to READ (only the refresh path takes the lock).
  2. DB-backed fallback — one row in the `settings` table, key
     `fx_rates.cache` (JSON blob: {rates, as_of, fetched_at}). Reused
     exactly like `task_markers.*`/`news.*` internal bookkeeping keys
     — see `_OWNED_OUTSIDE_SEEDS_PREFIXES` in settings.py, which this
     module adds a `"fx_rates."` entry to so the row survives
     `_prune_retired_keys()` on every restart (it is not a seeded,
     operator-facing row, so without that exemption a restart would
     silently wipe the one tier that exists specifically to survive a
     restart).

Freshness rules:
  - < 24h since the last successful fetch: served as-is, no new fetch
    attempted (`stale=False`).
  - >= 24h: a fresh fetch is attempted. On success, both cache tiers
    are updated and the fresh table is returned (`stale=False`).
  - On fetch failure: falls back to the in-process cache, then the DB
    cache, each only if its own `fetched_at` is < 7 days old
    (`stale=True`). Beyond 7 days (or with no cache at all), returns
    `rates=None` rather than serving a number nobody can vouch for.
  - A failed fetch starts a short retry-after window
    (`_RETRY_AFTER_FAILURE`) so a real outage doesn't make every
    request pay the full fetch timeout — see `get_fx_rates()`.

Concurrency: a single `asyncio.Lock` serializes the refresh path, so N
concurrent requests arriving the moment the 24h TTL expires produce
exactly one outbound fetch, not N. Deliberately NOT built on
`backend/api/cache.py`'s `get_or_fetch()` — that helper caches
whatever the wrapped function returns for the full TTL, which would
bake a degraded (`stale=True`) fallback result in as if it were fresh
for the next 24h. This module needs its OWN successful-fetch timestamp
to survive independently of whatever the most recent call happened to
return, so it manages its cache by hand.
"""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers import settings as _settings

logger = get_logger(__name__)

_FX_ENDPOINT = "https://api.exchangerate-api.com/v4/latest/INR"
_FETCH_TIMEOUT_SECONDS = 5.0

_TTL_FRESH = timedelta(hours=24)
_TTL_STALE_MAX = timedelta(days=7)
_RETRY_AFTER_FAILURE = timedelta(minutes=10)

_DB_CACHE_KEY = "fx_rates.cache"

# Module-level in-process cache. `fetched_at` is the ONLY field that
# gates freshness; `next_retry_at` is set only on a failed fetch
# attempt and cleared on the next success.
_state: dict[str, Any] = {
    "rates": None,          # dict[str, float] | None
    "as_of": None,          # str | None — the source table's own "as of" date
    "fetched_at": None,     # str (aware UTC ISO) | None — last SUCCESSFUL fetch
    "next_retry_at": None,  # str (aware UTC ISO) | None
}
_lock = asyncio.Lock()


# ─────────────────────────────────────────────────────────────────────────
#  Time helpers
# ─────────────────────────────────────────────────────────────────────────

def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(raw: "str | None") -> "datetime | None":
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _is_within(raw: "str | None", max_age: timedelta) -> bool:
    """True iff `raw` (an aware-UTC ISO timestamp) is younger than
    `max_age`. Any missing/unparseable value is treated as "not within"
    — never raises, never treated as fresh by accident."""
    dt = _parse_iso(raw)
    if dt is None:
        return False
    return (_now_utc() - dt) < max_age


# ─────────────────────────────────────────────────────────────────────────
#  Response validation
# ─────────────────────────────────────────────────────────────────────────

def _parse(payload: Any) -> "dict[str, Any] | None":
    """Validate + clean a raw FX-endpoint JSON payload (or a DB-cached
    blob of the same shape). Returns `{"rates": {...}, "as_of": str}` or
    `None` on anything unusable. Never raises.

    - `base`, when present, must be `"INR"` (case-insensitive) — a
      non-INR base table would silently invert/corrupt every downstream
      multiplication, so the WHOLE response is rejected rather than
      guessed at.
    - `rates` must be a non-empty dict. Each entry is kept only if it
      coerces to a finite, positive float — a `null`/`NaN`/negative/
      zero rate is dropped rather than propagated.
    - An empty `rates` (before or after cleaning) is treated as a
      failure, not a degenerate success.
    """
    if not isinstance(payload, dict):
        return None
    base = payload.get("base")
    if base is not None and str(base).strip().upper() != "INR":
        logger.warning(f"[FX-RATES] unexpected base currency {base!r} — rejecting response")
        return None
    raw_rates = payload.get("rates")
    if not isinstance(raw_rates, dict) or not raw_rates:
        return None
    clean: dict[str, float] = {}
    for code, val in raw_rates.items():
        try:
            f = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(f) or f <= 0:
            continue
        clean[str(code).upper()] = f
    if not clean:
        return None
    as_of = payload.get("date") or payload.get("as_of")
    return {"rates": clean, "as_of": str(as_of) if as_of else None}


# ─────────────────────────────────────────────────────────────────────────
#  I/O seams — each kept small and independently monkeypatchable so
#  tests never touch the real network or DB.
# ─────────────────────────────────────────────────────────────────────────

def _fetch_remote() -> "dict[str, Any] | None":
    """Blocking HTTP fetch. ALWAYS run via `asyncio.to_thread()` from an
    async caller — never awaited/called directly from the event loop.
    Returns the validated `{"rates", "as_of"}` dict, or `None` on any
    network, HTTP, JSON, or validation failure. Never raises."""
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        _FX_ENDPOINT,
        headers={"User-Agent": "RamboQuant/1.0 (+https://ramboq.com)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=_FETCH_TIMEOUT_SECONDS) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        logger.warning(f"[FX-RATES] fetch failed: {e}")
        return None
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as e:
        logger.warning(f"[FX-RATES] fetch returned unparseable JSON: {e}")
        return None
    parsed = _parse(payload)
    if parsed is None:
        logger.warning("[FX-RATES] fetch returned an unusable rate table")
    return parsed


def _db_read() -> "dict[str, Any] | None":
    """Read + validate the DB-persisted cache row. `None` on anything
    missing, malformed, or unusable — never raises."""
    raw = _settings.get_string(_DB_CACHE_KEY, "")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("fetched_at"), str):
        return None
    parsed = _parse(data)
    if parsed is None:
        return None
    parsed["fetched_at"] = data["fetched_at"]
    return parsed


async def _db_write(rates: "dict[str, float]", as_of: "str | None", fetched_at: str) -> None:
    """Persist the current successful fetch to the DB fallback tier. A
    write failure is logged and swallowed — the in-process cache already
    has the fresh value for this process's lifetime; only the
    restart-survival tier is degraded, which is never worth failing the
    caller's request over."""
    try:
        await _settings.set_string(
            _DB_CACHE_KEY,
            json.dumps({"rates": rates, "as_of": as_of, "fetched_at": fetched_at}),
            category="fx_rates",
            description=(
                "Internal cache — last successfully fetched INR-based FX "
                "rate table for the navbar currency selector. "
                "Display-only, never a trading input. Written by "
                "fx_rates.py, not an operator-facing tunable — see "
                "_OWNED_OUTSIDE_SEEDS_PREFIXES in settings.py for why "
                "this key survives _prune_retired_keys()."
            ),
        )
    except Exception as e:
        logger.warning(f"[FX-RATES] failed to persist DB cache: {e}")


# ─────────────────────────────────────────────────────────────────────────
#  Public API
# ─────────────────────────────────────────────────────────────────────────

def _snapshot(*, stale: bool) -> dict:
    rates = _state["rates"]
    return {
        "base": "INR",
        "rates": dict(rates) if rates else None,
        "as_of": _state["as_of"],
        "stale": stale,
    }


async def get_fx_rates() -> dict:
    """Return `{"base": "INR", "rates": {...} | None, "as_of": <str> |
    None, "stale": bool}`.

    Fast path (no lock, no I/O): the in-process cache is < 24h old —
    return it as-is.

    Otherwise, serialized under `_lock` so concurrent callers produce at
    most one outbound fetch:
      1. On a cold process (nothing in-process yet), hydrate from the DB
         tier first — a freshly restarted process shouldn't treat a
         perfectly good, recently-fetched DB row as "nothing cached".
      2. Attempt a live fetch, unless still inside a post-failure
         retry-after window.
      3. On success: update both cache tiers, return fresh.
      4. On failure/skip: fall back to the in-process cache (if < 7
         days old), then the DB cache (if < 7 days old), else return
         `rates=None` — never fabricate a number nobody can vouch for.
    """
    if _is_within(_state["fetched_at"], _TTL_FRESH):
        return _snapshot(stale=False)

    async with _lock:
        # Re-check — another caller may have just refreshed it while we
        # were waiting on the lock.
        if _is_within(_state["fetched_at"], _TTL_FRESH):
            return _snapshot(stale=False)

        # Cold process: hydrate from the DB tier before deciding a live
        # fetch is actually needed.
        if _state["fetched_at"] is None:
            db_cached = _db_read()
            if db_cached is not None:
                _state["rates"] = db_cached["rates"]
                _state["as_of"] = db_cached.get("as_of")
                _state["fetched_at"] = db_cached["fetched_at"]
                if _is_within(_state["fetched_at"], _TTL_FRESH):
                    return _snapshot(stale=False)

        skip_fetch = False
        next_retry = _parse_iso(_state.get("next_retry_at"))
        if next_retry is not None and _now_utc() < next_retry:
            skip_fetch = True

        fetched = None if skip_fetch else await asyncio.to_thread(_fetch_remote)

        if fetched is not None:
            now_iso = _iso(_now_utc())
            _state["rates"] = fetched["rates"]
            _state["as_of"] = fetched.get("as_of") or now_iso
            _state["fetched_at"] = now_iso
            _state["next_retry_at"] = None
            await _db_write(_state["rates"], _state["as_of"], now_iso)
            return _snapshot(stale=False)

        if not skip_fetch:
            _state["next_retry_at"] = _iso(_now_utc() + _RETRY_AFTER_FAILURE)
            logger.warning("[FX-RATES] live fetch failed — falling back to cache")

        if _is_within(_state["fetched_at"], _TTL_STALE_MAX):
            return _snapshot(stale=True)

        db_cached = _db_read()
        if db_cached is not None and _is_within(db_cached.get("fetched_at"), _TTL_STALE_MAX):
            _state["rates"] = db_cached["rates"]
            _state["as_of"] = db_cached.get("as_of")
            _state["fetched_at"] = db_cached["fetched_at"]
            return _snapshot(stale=True)

        logger.error(
            "[FX-RATES] no live fetch, no in-process cache, no DB cache "
            "within 7 days — rates unavailable"
        )
        return {"base": "INR", "rates": None, "as_of": None, "stale": True}
