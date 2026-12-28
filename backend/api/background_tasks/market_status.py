"""market_status: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
from backend.brokers import special_session_ttl as _ss_ttl  # GAP-26
from datetime import date, datetime, time as dtime
from backend.api.helpers import exchange_clock
from backend.api.helpers.market_status_resolver import override_verdict, segment_verdict
from backend.shared.helpers.date_time_utils import timestamp_indian, is_trading_day, mcx_close_time, _mt
from backend.api.background_tasks._common import logger
from backend.shared.helpers.derivatives_hours import close_time as fo_close_time
from backend.api.helpers.segment_cfg import currency_open
from backend.shared.exchanges import EXCHANGES, exchanges_for_segment, hours_group_for_exchange


# ---------------------------------------------------------------------------
# Segment config helpers
# ---------------------------------------------------------------------------

def _get_segments() -> list[dict]:
    """Gate-level session list for close-summary + sparkline warm + watchdog.

    When the exchange_clock cache is warm, returns open sessions sourced from the
    DB-backed exchange_schedule table (one dict per gate session with is_open=True).
    Falls back to a hardcoded two-gate default (NON-MCX 08:00-15:30, MCX 08:00 to the DST-resolved close)
    if the cache has not been populated yet or the import fails.  The fallback
    matches the exchange_schedule seed rows so behaviour is unchanged during
    cold-start or tests that do not warm the exchange_clock cache.
    """
    try:
        if exchange_clock._CACHE:
            sessions = []
            for gate in ("NON-MCX", "MCX"):
                for sess in exchange_clock.get_today_gate_sessions(gate):
                    if (sess.is_open
                            and sess.open_time is not None
                            and sess.close_time is not None):
                        sessions.append({
                            'name':             sess.gate,
                            'hours_start':      sess.open_time,
                            'hours_end':        sess.close_time,
                            'holiday_exchange': 'NSE' if sess.gate == 'NON-MCX' else sess.gate,  # GAP-67: gate name is not a feed key
                            'exchanges':        set(sess.exchanges or []),
                        })
            if sessions:
                return sessions
    except Exception:
        pass
    # Cold-cache fallback; MCX close is DST-resolved, never a bare 23:30.
    return [
        {
            'name':             'NON-MCX',
            'hours_start':      _mt.SESSION_RESET,
            'hours_end':        fo_close_time() or _mt.NSE_CLOSE,  # #140
            'holiday_exchange': 'NSE',
            'exchanges':        set(exchanges_for_segment('equity')),
        },
        {
            'name':             'MCX',
            'hours_start':      _mt.SESSION_RESET,
            'hours_end':        mcx_close_time(),
            'holiday_exchange': 'MCX',
            'exchanges':        set(exchanges_for_segment('commodity')),
        },
    ]


def _yaml_segment_for_gate(gate: str) -> dict:
    """Map an exchange_clock GATE name (``"NON-MCX"`` / ``"MCX"`` — the
    shape `_get_segments()` returns, gate-level dicts with bare `dtime`
    hours_start/hours_end and NO sessions/evening_open_on_holidays keys)
    to the corresponding raw ``market_segments`` YAML config block (the
    shape `_segment_is_open()` / `is_any_segment_open()` expect, with
    string "HH:MM" hours + the real sessions/evening_open_on_holidays
    fields).

    2026-10-20 fix (Defect 2 — fragmented market open/close determination):
    `_perf_probe_open_segments` and `_watchdog_check_market_open` iterate
    `_get_segments()`'s gate-shaped dicts, which never carried
    `evening_open_on_holidays` at all — so an MCX evening session on an
    equity holiday always read closed via those two call sites,
    independent of (and more fundamentally broken than) the missing
    `sessions=`/`evening_open_on_holidays=` kwargs bug on the OTHER
    unified call sites. ``"MCX"`` maps to the ``commodity`` YAML block;
    every other gate (``"NON-MCX"`` today) maps to ``equity``.
    """
    from backend.shared.helpers.utils import config as _cfg
    segments = _cfg.get("market_segments", {}) or {}
    if gate == "MCX":
        return segments.get("commodity", {}) or {}
    return segments.get("equity", {}) or {}


def _default_seg_state() -> dict:
    """Return a per-gate state dict with NON-MCX and MCX gate keys."""
    return {
        'NON-MCX': {'last_open': None, 'last_close': None},
        'MCX': {'last_open': None, 'last_close': None},
    }


def _fetch_special_sessions_safe(exchange: str) -> list:
    """Wrapper around ``fetch_special_sessions`` that never raises.

    Used by background pollers (watchdog, etc.) that need the special-
    session override list but must not crash on a DB outage.  Returns an
    empty list on any error (fail-open — normal calendar logic applies).
    """
    try:
        from backend.brokers.broker_apis import fetch_special_sessions
        return fetch_special_sessions(exchange)
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Daily market-status cache (2026-10-28 closed-hours broker-call reduction)
# ---------------------------------------------------------------------------
# Several background loops (`_task_order_poll`, and — until their
# removal in the Bracket/Template-GTT removal, T3.2, 2026-11 —
# `_task_trail_stop`/`_task_oco_pair_watcher`) were making a real
# broker call on every tick, all night, with no closed-hours gate at
# all — each would otherwise need
# to independently re-derive "is any segment open right now" via
# `fetch_holidays` / `fetch_special_sessions`, duplicating the exact same
# calendar resolution multiple times per minute across multiple loops.
#
# This section resolves each configured segment's (is_trading_day,
# open_time, close_time) ONCE per IST calendar day, by calling
# `_get_segments()` plus the EXISTING, already-persistently-cached
# `fetch_holidays()` / `fetch_special_sessions_async()` helpers exactly
# once each per segment per day, then caches the result in-process keyed
# by that IST date. It is NOT a re-implementation of calendar logic —
# every value here is read straight out of those functions' own caches.
#
# The cheap hot-path checker (`is_segment_open_cached` /
# `is_any_segment_open_cached`) below does a pure wall-clock compare
# against this cache and performs ZERO holiday/special-session/DB work.
_MARKET_STATUS_CACHE: dict[str, dict] = {}
_MARKET_STATUS_CACHE_DATE: "date | None" = None
_market_status_resolve_lock = asyncio.Lock()

async def _msc_marker_date() -> "date | None":
    """DB-backed 'was today's market-status cache already resolved by
    some process' marker — same restart-dedup idiom as
    `_pcf_marker_date()` (see that function's own docstring for the
    pattern this mirrors). Used only for log-dedup / traceability across
    restarts within the same IST day; the functional gate every caller
    actually depends on is the in-process `_MARKET_STATUS_CACHE_DATE`
    check in `_resolve_market_status_today()` below — a bare date string
    cannot reconstruct the resolved per-segment payload, only record the
    fact that *some* process resolved it today."""
    from backend.shared.helpers.settings import get_string
    raw = get_string("task_markers.market_status_resolved_date", "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except Exception:
        return None


async def _msc_mark_done(today: date) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(
        "task_markers.market_status_resolved_date", today.isoformat(),
        category="task_markers",
        description=(
            "Last IST date the daily per-segment market-status cache "
            "(_resolve_market_status_today) was resolved. Log-dedup / "
            "traceability marker only — the real gate every closed-"
            "hours-skip caller depends on is the in-process "
            "_MARKET_STATUS_CACHE_DATE check, which this marker does "
            "not replace."
        ),
    )


async def _resolve_segment_status_today(seg: dict, now: datetime) -> dict:
    """Resolve one `_get_segments()` gate dict into
    ``{"is_trading_day": bool, "open_time": dtime|None, "close_time": dtime|None}``
    for *now*'s IST calendar date.

    Mirrors `date_time_utils.is_market_open()`'s own precedence (special-
    session override beats the holiday calendar, which beats the plain
    weekday/session-window check) but collapses the result to a single
    effective open/close window per gate per day — the granularity the
    closed-hours-skip callers below actually need. This does NOT replace
    `_segment_is_open()` / `is_market_open()`, which stay the per-tick
    authoritative checkers for every other call site in the codebase.
    """
    from backend.brokers.broker_apis import fetch_holidays, fetch_special_sessions_async

    exch = str((seg or {}).get("holiday_exchange") or "NSE").upper().strip()
    today = now.date()

    try:
        holidays = await asyncio.to_thread(fetch_holidays, exch)
    except Exception as e:
        logger.warning(f"[MARKET-STATUS-CACHE] fetch_holidays({exch}) failed: {e}")
        holidays = set()

    try:
        specials = await fetch_special_sessions_async(exch)
    except Exception as e:
        logger.warning(
            f"[MARKET-STATUS-CACHE] fetch_special_sessions_async({exch}) failed: {e}"
        )
        specials = []

    today_special = next(
        (s for s in (specials or []) if s.get("date") == today), None,
    )
    if today_special is not None:
        start = today_special.get("start")
        end = today_special.get("end")
        if start is not None and end is not None and start < end:
            # Real override window (e.g. a late-announced/ad-hoc session).
            return {"is_trading_day": True, "open_time": start, "close_time": end}
        # Zero-width (or malformed) override row — explicit "closed all
        # day" (e.g. the MCX evening-closed-holiday rows — see CLAUDE.md
        # "MCX evening-closed holidays"). Must NOT fall through to the
        # plain calendar check below.
        return {"is_trading_day": False, "open_time": None, "close_time": None}

    try:
        trading = is_trading_day(today, holiday_set=holidays, exchange=exch, now=now)
    except Exception as e:
        logger.warning(f"[MARKET-STATUS-CACHE] is_trading_day({exch}) failed: {e}")
        trading = True  # fail-open — never falsely suppress a real broker call

    if not trading:
        return {"is_trading_day": False, "open_time": None, "close_time": None}

    return {
        "is_trading_day": True,
        "open_time": (seg or {}).get("hours_start"),
        "close_time": (seg or {}).get("hours_end"),
    }


async def _resolve_market_status_today(force: bool = False) -> dict[str, dict]:
    """Resolve + cache every configured segment's today-status, ONCE per
    IST calendar day. Safe to call from any of the closed-hours-skip
    loops on every iteration — a same-day cache hit returns immediately
    with zero holiday/special-session/DB work.

    Concurrent first-callers on a fresh day serialize on
    `_market_status_resolve_lock` instead of each independently hitting
    `fetch_holidays` / `fetch_special_sessions_async`.

    Pass ``force=True`` to re-resolve regardless of the cached date (used
    by the 05:30 holiday-refresh pre-warm hook so a stale pre-restart
    cache from yesterday is never served into today).

    Same-day special-session edits (GAP-26): the cache also expires after
    ``special_session_ttl.TTL_S`` and ``special_session_ttl.invalidate()``
    clears it. Only the closed-hours-skip loops read this; order placement
    still calls `_segment_is_open()` fresh.
    """
    global _MARKET_STATUS_CACHE, _MARKET_STATUS_CACHE_DATE

    today = timestamp_indian().date()
    if not force and _MARKET_STATUS_CACHE_DATE == today and _MARKET_STATUS_CACHE and _ss_ttl.status_fresh():
        return _MARKET_STATUS_CACHE

    async with _market_status_resolve_lock:
        # Re-check after acquiring the lock — another caller may have
        # already resolved today while we were waiting on it.
        now = timestamp_indian()
        today = now.date()
        if not force and _MARKET_STATUS_CACHE_DATE == today and _MARKET_STATUS_CACHE and _ss_ttl.status_fresh():
            return _MARKET_STATUS_CACHE

        await exchange_clock.refresh()  # #142
        resolved: dict[str, dict] = {}
        for seg in _get_segments():
            name = str(seg.get("name") or seg.get("holiday_exchange") or "UNKNOWN")
            resolved[name] = await _resolve_segment_status_today(seg, now)

        _MARKET_STATUS_CACHE = resolved
        _MARKET_STATUS_CACHE_DATE = today
        _ss_ttl.status_stamp()

        try:
            if await _msc_marker_date() != today:
                await _msc_mark_done(today)
            logger.info(f"[MARKET-STATUS-CACHE] resolved for {today.isoformat()}: {resolved}")
        except Exception as e:
            logger.debug(f"[MARKET-STATUS-CACHE] marker write failed (non-fatal): {e}")

        return resolved


def is_segment_open_cached(segment_or_exchange: str, now: "datetime | None" = None) -> bool:
    """Cheap, synchronous "is this segment open right now?" check backed
    by the once-per-day cache resolved by `_resolve_market_status_today()`
    — performs NO live holiday/special-session/DB work on this hot path.

    Callers MUST `await _resolve_market_status_today()` at least once
    today before relying on this returning anything other than the
    fail-open default below — every closed-hours-skip loop in this file
    does so once per iteration (the second-and-later calls that same day
    are free, since the resolver short-circuits on its own cache).

    ``segment_or_exchange`` matches either a `_get_segments()` gate NAME
    (``"NON-MCX"`` / ``"MCX"``) or one of that gate's member EXCHANGE
    codes (``"NSE"``, ``"MCX"``, ``"NFO"``, ...) — callers that only know
    the exchange code (the common case for order/trail/OCO rows, which
    carry an exchange field, not a gate name) don't need to resolve the
    gate name themselves first.

    Fail-open by design: returns **True** ("assume open, make the real
    broker call") when the cache hasn't been resolved yet today, or when
    *segment_or_exchange* matches no configured gate — a cold cache can
    never cause this helper to silently suppress a broker call that
    should have happened. A caller that wants to skip a broker call must
    see an explicit **False** from every segment it checks.
    """
    now = now or timestamp_indian()
    key = str(segment_or_exchange or "").upper().strip()
    verdict = segment_verdict(key, _get_segments(), now)  # #142: schedule date rows
    if verdict is not None:
        return verdict
    if not _MARKET_STATUS_CACHE or _MARKET_STATUS_CACHE_DATE != now.date():
        return True
    if hours_group_for_exchange(key) == "currency": return currency_open(now)  # noqa: E701

    t = now.time()
    segs_by_name = {str(s.get("name") or "").upper(): s for s in _get_segments()}

    for name, info in _MARKET_STATUS_CACHE.items():
        name_upper = name.upper()
        if name_upper != key:
            seg = segs_by_name.get(name_upper) or {}
            exchanges = {str(e).upper() for e in (seg.get("exchanges") or [])}
            if key not in exchanges:
                continue
        if not info.get("is_trading_day"):
            continue
        open_t = info.get("open_time")
        close_t = info.get("close_time")
        if open_t is not None and close_t is not None and open_t <= t <= close_t:
            return True
    return False


def is_any_segment_open_cached(now: "datetime | None" = None) -> bool:
    """Cheap "is ANY configured segment open right now?" check, backed by
    the same once-per-day cache as `is_segment_open_cached()`. This is
    what the closed-hours-skip background loops below actually call —
    they don't need per-segment granularity, only "should I skip my real
    broker call entirely this iteration?"

    Same fail-open convention as `is_segment_open_cached()`: a cold cache
    reads as "open" (never falsely skip a broker call), so this returns
    **True** until `_resolve_market_status_today()` has resolved at least
    once today.
    """
    now = now or timestamp_indian()
    if override_verdict(list(EXCHANGES), now):  # a date row can open an uncached gate
        return True
    if not _MARKET_STATUS_CACHE or _MARKET_STATUS_CACHE_DATE != now.date():
        return True
    return any(is_segment_open_cached(name, now) for name in [*_MARKET_STATUS_CACHE, "CDS"])
