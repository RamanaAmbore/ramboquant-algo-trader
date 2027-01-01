"""Market-calendar gate for conn_service's own KiteTicker connect attempt.

Resource-efficiency only — see this commit's message for the feature
summary. conn_service connects to Kite's WebSocket exactly once at process boot
(`app._start_kite_ticker`) and never tears it down on its own; the 30s
watchdog (`app._ticker_watchdog`) only ever repeats the same idempotent
connect attempt while the ticker hasn't started yet. On a day nothing
will trade (weekend / holiday with no date row), that repeated
attempt is pure waste — open WS, CPU, exposure to Kite-side anomalies —
but never unsafe, since `TickBufferWriter` has no consumer-awareness
either way. This module answers one question for `app.py`: "is it worth
even trying to connect today?" — it never disconnects an already-live
connection, and it never touches the failover/health machinery.

DB-access convention, deliberately NOT `shared_async_session()`
--------------------------------------------------------------
`market_holidays` and `exchange_schedule` are branch-local tables, read with
plain `async with async_session()` coroutines: `run_on_main_loop()` and the
sync `fetch_*` wrappers that depend on it are silently inert in this process.

Market-status rule (#142)
-------------------------
Every answer here applies `exchange_schedule` date rows first (`schedule_gate`),
then holiday, weekday hours. When today's date rows cannot be read at all, a
"closed" answer is reported as UNKNOWN (connect, keep checking).

Audit persistence — always recompute, always upsert
-----------------------------------------------------
`conn_should_attempt_connect()` persists one row per calendar day into
`ticker_calendar_verdicts` (see `backend.api.models.TickerCalendarVerdict`
for the full column contract) so an operator or future consumer has a
durable record of what conn_service decided on any given day.

This is deliberately NOT a read-through cache: the connect-decision
loop (`conn_calendar_verdict`/`_conn_calendar_verdict_detail`) ALWAYS
recomputes fresh and NEVER reads this table back to short-circuit that
computation. The reason is a genuine same-day correctness requirement,
not caution for its own sake: `exchange_schedule` date rows (the one input
that can legitimately change mid-day — an operator adding a late
special session) carry no reliable "has this changed since I last
looked" signal — its reconciliation path DELETEs stale rows rather than
updating them in place, so even `MAX(created_at)` can't detect a
same-day change without re-querying the same table the fresh
computation already reads. Caching the verdict for the rest of the day
would silently break the "a same-day special session is picked up on
the next 30s watchdog tick" guarantee this whole feature exists to
preserve. The persisted row is written AFTER the connect/skip decision
is already finalised, and a persistence failure (including the table
not existing yet — conn_service never runs migrations itself; see
`TickerCalendarVerdict`'s own docstring on this) is swallowed and
logged, never allowed to change that decision.

Audit coverage once the ticker is already connected (2026-10-24)
------------------------------------------------------------------
`conn_should_attempt_connect()` above is only ever called from two
places in `app.py`: `_start_kite_ticker()` at process boot, and
`_ticker_watchdog()`'s Phase 1, which itself only runs while
`ticker.status().get("started")` is False. Once the ticker is up,
neither call site runs again until a restart — Twisted's own reconnect
logic keeps the connection alive for weeks without one. Left alone,
`ticker_calendar_verdicts` would get a row only for the day
conn_service last (re)started, with zero rows for every day in between
on a restart-free multi-day stretch (e.g. a weekend sitting on top of
an already-live Friday connection) — the opposite of "one row per
calendar day".

`record_daily_verdict_if_needed(ticker_started)` closes this gap. It is
wired into `_ticker_watchdog()` unconditionally (every 30s tick,
regardless of Phase 1's own "not started" gate), and is the ONLY other
writer of `ticker_calendar_verdicts` besides `conn_should_attempt_
connect()`. It no-ops instantly while the ticker hasn't started
(Phase 1 already covers that case) and no-ops once today (IST) has
already been recorded this process run — by either function, via the
shared `_last_recorded_date` sentinel below — so a continuously-connected
ticker still gets exactly one row per day, not one per 30s tick. Rows
it writes carry `detail["ticker_already_connected"] = True` so a reader
can tell "closed but not acted on because a prior connection was
already live" apart from "closed and genuinely never connected".
"""

from __future__ import annotations

import time as _clock
from datetime import date, time as _time

from backend.brokers.service import schedule_gate as _sg
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.mcx_hours import mcx_gate_default_close as _mcx_gate_default_close

logger = get_logger(__name__)

CAL_OPEN = "open"
CAL_CLOSED = "closed"
CAL_UNKNOWN = "unknown"

# Fallback MCX gate bounds — byte-identical to this module's own prior
# hardcoded quiet-window constants (23:31 = 23:30 + 1 min, 08:00), AND to
# `exchange_schedule`'s own seeded default row for gate='MCX' (see
# `exchange_clock.py`'s module docstring seed table). Used ONLY when a
# DB read fails or returns no usable row — never cached as if it were a
# real resolution, so a transient failure can't poison the rest of the
# day (same "never cache a failure" discipline as `_HOLIDAY_CACHE`
# elsewhere in this codebase).
_MCX_GATE_DEFAULT_OPEN = _time(8, 0)

# (IST date, open_time, close_time, read at monotonic) | None.
_mcx_gate_bounds_cache: "tuple[date, _time, _time, float] | None" = None

# Shared "already recorded today" sentinel — set by both
# `conn_should_attempt_connect()` and `record_daily_verdict_if_needed()`
# on a successful persist, read only by the latter (the former always
# recomputes+upserts unconditionally — see this module's "Audit
# persistence" docstring section on why that must never change).
_last_recorded_date: "date | None" = None

# Log-dedup sentinel for the closed-day INFO line in
# `conn_should_attempt_connect()` — avoids one INFO line per 30s tick
# (~2,880/day) across a multi-day closed stretch. Persistence itself is
# unaffected; only the log line is deduped.
_last_logged_closed: "tuple | None" = None

_DEFAULT_SEGMENTS = {
    "equity":    {"holiday_exchange": "NSE", "evening_open_on_holidays": False},
    "commodity": {"holiday_exchange": "MCX", "evening_open_on_holidays": True},
}


def _segments_config() -> dict:
    from backend.shared.helpers.utils import config
    segments = config.get("market_segments", {}) or {}
    fo = config.get("derivatives_hours", None)  # #140: F&O trades after cash
    return {**segments, "derivatives": fo} if segments and fo else segments or _DEFAULT_SEGMENTS


async def resolve_mcx_gate_bounds(today: date) -> "tuple[_time, _time]":
    """TODAY's MCX gate (open_time, close_time) from ``exchange_schedule``:
    date rows beat the permanent default (earliest open, latest close).

    A closed date row (``is_open=false`` or no times) gives the default bounds:
    this is connectivity, a closed override never shortens it.

    Re-read after ``schedule_gate.TTL_S`` so a same-day edit arrives without a
    restart. A failed read keeps the last read of the same day; with none, the
    DST default (``mcx_gate_default_close``), and nothing is cached.
    """
    global _mcx_gate_bounds_cache

    cached = _mcx_gate_bounds_cache
    if cached is not None and cached[0] != today:
        cached = None
    if cached is not None and _clock.monotonic() - cached[3] < _sg.TTL_S:
        return cached[1], cached[2]

    try:
        from backend.brokers.broker_apis import _read_exchange_schedule_rows_async
        rows = await _read_exchange_schedule_rows_async("MCX", today)
    except Exception as e:
        logger.warning(
            "[CONN-TICKER-CALENDAR] exchange_schedule(MCX) read failed — "
            "keeping today's last read, else default gate bounds: %s", e,
        )
        if cached is not None:
            return cached[1], cached[2]
        return _MCX_GATE_DEFAULT_OPEN, _mcx_gate_default_close(today)

    picked = [r for r in rows if r.get("date") == today] or [
        r for r in rows
        if r.get("date") is None and (
            not r.get("weekdays") or today.weekday() in r["weekdays"]
        )
    ][:1]
    running = [r for r in picked if _sg._runs(r)]
    if running:
        open_t = min(r["open_time"] for r in running)
        close_t = max(r["close_time"] for r in running)
    else:
        open_t, close_t = _MCX_GATE_DEFAULT_OPEN, _mcx_gate_default_close(today)

    _mcx_gate_bounds_cache = (today, open_t, close_t, _clock.monotonic())
    return open_t, close_t


async def ticker_connectivity_bounds(today: date) -> "tuple[_time, _time]":
    """(open, close) of the shared ticker's day: the MCX gate, widened by the
    other gates' date rows (``schedule_gate.connectivity_bounds``)."""
    mcx = await resolve_mcx_gate_bounds(today)
    default = (_MCX_GATE_DEFAULT_OPEN, _mcx_gate_default_close(today))
    return await _sg.connectivity_bounds(today, mcx, default)


async def ticker_quiet_window_now() -> bool:
    """True during the nightly KiteTicker-quiet window: from connectivity close
    + 1 minute (captures final ticks) until connectivity open.

    Stateless per call: no marker records that tonight's disconnect happened, so
    a restart anywhere inside the window behaves the same.
    """
    from datetime import datetime as _dt_cls, timedelta
    from backend.shared.helpers.date_time_utils import timestamp_indian

    now = timestamp_indian()
    today = now.date()
    open_t, close_t = await ticker_connectivity_bounds(today)

    after = _dt_cls.combine(today, close_t) + timedelta(minutes=1)
    t = now.time()
    # A close in the last minute of the day must not wrap to 00:00 (all quiet).
    return (after.date() == today and t >= after.time()) or t < open_t


async def _segment_verdict(seg_cfg: dict, today: date) -> str:
    """Tri-state verdict for ONE segment. See `conn_calendar_verdict`'s
    docstring for the full precedence chain — this implements it for a
    single `seg_cfg` dict so the caller's loop stays a flat dispatch."""
    from backend.shared.helpers.date_time_utils import is_trading_day
    from backend.brokers.broker_apis import _read_market_holidays_async

    exch = str((seg_cfg or {}).get("holiday_exchange", "NSE")).upper().strip()

    ruled = await _sg.segment_day(seg_cfg, today)
    if ruled is not None:
        return CAL_OPEN if ruled else CAL_CLOSED

    try:
        holidays = await _read_market_holidays_async(exch)
    except Exception as e:
        logger.warning("[CONN-TICKER-CALENDAR] market_holidays(%s) failed: %s", exch, e)
        return CAL_UNKNOWN

    if is_trading_day(today, holidays):
        return CAL_OPEN

    evening = bool((seg_cfg or {}).get("evening_open_on_holidays", False))
    if evening and today.weekday() < 5:
        return CAL_OPEN
    return CAL_UNKNOWN if _sg.read_failed(today) else CAL_CLOSED


async def _conn_calendar_verdict_detail(today: date) -> "tuple[str, dict]":
    """Shared body for `conn_calendar_verdict()` (verdict only) and
    `conn_should_attempt_connect()` (also persists the detail as an
    audit row) — computes the tri-state "will any configured market
    segment trade at all today" verdict AND a small, JSON-serialisable
    `detail` dict describing how it was reached (per-segment verdict
    strings plus a couple of booleans — never raw DB rows).

    Mirrors `backend.api.background._ticker_calendar_verdict()`
    conceptually (same per-segment precedence: operator override →
    schedule date row → calendar → evening-open-on-holiday
    default → closed), reimplemented with direct, working async DB
    reads instead of that function's `asyncio.to_thread(fetch_holidays,
    ...)` (whose Tier-3 DB path is `run_on_main_loop`-dependent and
    silently no-ops inside this process) — see this module's own
    docstring for the full reasoning.

    Returns `CAL_OPEN` the moment any segment resolves open
    (short-circuits — `detail['segments']` is therefore partial, not
    every configured segment). Returns `CAL_UNKNOWN` if any lookup
    raised. Returns `CAL_CLOSED` only when every segment cleanly
    resolved closed. Callers treat `CAL_UNKNOWN` exactly like
    `CAL_OPEN` (fail-safe-to-connect) — a wasted connection attempt is
    cheap, a missed real trading day is not.
    """
    detail: dict = {}
    try:
        any_uncertain = False
        segment_detail: dict = {}
        for name, seg_cfg in _segments_config().items():
            verdict = await _segment_verdict(seg_cfg, today)
            segment_detail[name] = verdict
            if verdict == CAL_OPEN:
                detail["segments"] = segment_detail
                detail["resolved_via"] = name
                return CAL_OPEN, detail
            if verdict == CAL_UNKNOWN:
                any_uncertain = True

        detail["segments"] = segment_detail
        final = CAL_UNKNOWN if any_uncertain else CAL_CLOSED
        return final, detail
    except Exception as e:
        logger.warning(
            "[CONN-TICKER-CALENDAR] verdict computation failed — fail-safe "
            "to CONNECT: %s", e,
        )
        detail["error"] = str(e)
        return CAL_UNKNOWN, detail


async def _segment_open_now(seg_cfg: dict, now) -> bool:
    """One segment's open/closed answer, mirroring
    ``date_time_utils._segment_is_open`` but with the calendar inputs
    (date rows, holidays) read through this module's
    direct async DB helpers instead of the sync ``fetch_*`` path (inert
    inside this process), and MCX's evening close taken from the
    ``exchange_schedule``-resolved bounds (``resolve_mcx_gate_bounds``).
    The decision itself is delegated to the shared pure ``is_market_open``,
    so evening-open-on-holiday precedence can never
    drift from the main API's gate."""
    from backend.shared.helpers.date_time_utils import is_market_open
    from backend.brokers.broker_apis import _read_market_holidays_async

    today = now.date()
    ruled = await _sg.segment_now(seg_cfg, now)
    if ruled is not None:
        return ruled
    exch = str((seg_cfg or {}).get("holiday_exchange", "NSE")).upper().strip()
    from backend.shared.helpers import market_times as _mt
    _hs, _he = _mt.segment_hours_str(seg_cfg)
    sessions = [dict(w) for w in ((seg_cfg or {}).get("sessions") or [{
        "start": _hs, "end": _he,
    }])]
    if exch == "MCX":
        _open, close_t = await resolve_mcx_gate_bounds(today)
        sessions[-1]["end"] = f"{close_t.hour:02d}:{close_t.minute:02d}"
    holidays = await _read_market_holidays_async(exch)
    _t_s, _t_e = _mt.segment_hours(seg_cfg)
    is_open = is_market_open(
        now, holidays, _t_s, _t_e, exchange=exch,
        sessions=sessions,
        evening_open_on_holidays=bool((seg_cfg or {}).get("evening_open_on_holidays", False)),
    )
    # Unread schedule: a declared session may be running, so do not suppress.
    return is_open or _sg.read_failed(today)


async def any_segment_open_now() -> bool:
    """Async, conn_service-safe equivalent of
    ``date_time_utils.is_any_segment_open(timestamp_indian())``.

    The sync helper reads holidays through
    ``broker_apis.fetch_holidays``, whose
    Tier-3 DB path depends on the main API's ``run_on_main_loop`` and
    silently returns an empty set inside this process (so every holiday
    looked like a trading day). Per-segment errors fail OPEN (segment
    counted open) and so does an outer failure: the caller uses this to
    *suppress* the health check, and a wrongly-suppressed check is worse
    than one extra check on a closed market.
    """
    from backend.shared.helpers.date_time_utils import timestamp_indian
    try:
        now = timestamp_indian()
        for name, seg_cfg in _segments_config().items():
            try:
                if await _segment_open_now(seg_cfg or {}, now):
                    return True
            except Exception as e:
                logger.warning(
                    "[CONN-TICKER-CALENDAR] segment %s open-check failed — "
                    "failing open: %s", name, e,
                )
                return True
        return False
    except Exception as e:
        logger.warning(
            "[CONN-TICKER-CALENDAR] any_segment_open_now failed — failing open: %s", e,
        )
        return True


async def conn_calendar_verdict(today: date) -> str:
    """Tri-state verdict only. See `_conn_calendar_verdict_detail`'s
    docstring for the full precedence chain — kept there once rather
    than duplicated across two functions."""
    verdict, _detail = await _conn_calendar_verdict_detail(today)
    return verdict


async def _persist_verdict_row(today: date, verdict: str, detail: dict) -> None:
    """UPSERT today's row into `ticker_calendar_verdicts` (audit trail
    only — see this module's own docstring; never read back by the
    connect-decision loop). Raises on failure; `conn_should_attempt_
    connect()` wraps this call in try/except so a persistence failure
    (including the table not existing yet on a fresh deploy — conn_
    service never runs migrations itself) can never affect the
    already-decided connect/skip return value.

    `detail` must already be JSON-serialisable (strings/bools/ints
    only, built by `_conn_calendar_verdict_detail` — never raw
    schedule rows, whose `open_time`/`close_time` are `datetime.time` and are
    not JSON-serialisable).
    """
    import json
    from datetime import datetime, timezone
    from sqlalchemy import text as _text
    from backend.api.database import async_session

    detail_json = json.dumps(detail or {})

    upsert_sql = _text("""
        INSERT INTO ticker_calendar_verdicts (date, verdict, computed_at, detail)
        VALUES (:date, :verdict, :computed_at, CAST(:detail AS JSONB))
        ON CONFLICT (date) DO UPDATE SET
            verdict     = EXCLUDED.verdict,
            computed_at = EXCLUDED.computed_at,
            detail      = EXCLUDED.detail
    """)
    async with async_session() as s:
        await s.execute(upsert_sql, {
            "date": today, "verdict": verdict,
            "computed_at": datetime.now(timezone.utc),
            "detail": detail_json,
        })
        await s.commit()


async def conn_should_attempt_connect() -> bool:
    """True unless today's calendar verdict cleanly resolves CLOSED.

    Fail-safe to True (attempt the connect) on any error or
    uncertainty. The one and only question this answers is "is a
    connect attempt worth making right now" — it never tears down an
    already-live connection and carries no disconnect side effect.

    Also persists today's verdict as an audit row (see this module's
    "Audit persistence" docstring section) — best-effort, AFTER the
    return value below is already finalised, so a persistence failure
    never changes the connect/skip decision."""
    from backend.shared.helpers.date_time_utils import timestamp_indian

    global _last_recorded_date, _last_logged_closed

    today = timestamp_indian().date()
    verdict, detail = await _conn_calendar_verdict_detail(today)
    should_connect = verdict != CAL_CLOSED
    if not should_connect:
        # Dedup on (date, verdict) — same spirit as `_last_recorded_date`
        # below, but log-only: without this, a multi-day closed stretch
        # logs this INFO line every 30s tick (~2,880 lines/day).
        # Persistence itself is unaffected — still upserts every tick.
        log_key = (today, verdict)
        if _last_logged_closed != log_key:
            logger.info(
                "conn_service: market calendar confirms closed today (%s) — "
                "skipping KiteTicker connect attempt", today,
            )
            _last_logged_closed = log_key

    try:
        await _persist_verdict_row(today, verdict, detail)
        _last_recorded_date = today
    except Exception as e:
        logger.warning(
            "[CONN-TICKER-CALENDAR] verdict persistence failed for %s: %s",
            today, e,
        )

    return should_connect


async def record_daily_verdict_if_needed(ticker_started: bool) -> None:
    """Covers the complementary case to `conn_should_attempt_connect()`'s
    own audit write — see this module's "Audit coverage once the ticker
    is already connected" docstring section for the full "why". Call
    once per watchdog tick, unconditionally (regardless of Phase 1's own
    "not started" gate); `ticker_started` is the SAME
    `ticker.status().get("started")` value Phase 1 itself reads, so this
    introduces no new ticker/watchdog state.

    No-ops immediately when `ticker_started` is False — that case is
    Phase 1's job via `conn_should_attempt_connect()`. No-ops when today
    (IST) has already been recorded this process run by either this
    function or `conn_should_attempt_connect()` (shared
    `_last_recorded_date` sentinel) — the common case on every tick but
    the first-after-midnight. Never connects, disconnects, or raises;
    the compute+persist is wrapped in a 5s timeout and any failure
    (including a timeout) is swallowed and logged, so a hung or slow DB
    call here can never stall the same 30s tick that also drives the
    watchdog's Phase 2b/3/4 health-check and failover decisions.
    """
    global _last_recorded_date

    if not ticker_started:
        return

    try:
        from backend.shared.helpers.date_time_utils import timestamp_indian
        import asyncio

        today = timestamp_indian().date()
        if _last_recorded_date == today:
            return

        async def _compute_and_persist() -> None:
            verdict, detail = await _conn_calendar_verdict_detail(today)
            # Copy, never mutate the dict `_conn_calendar_verdict_detail`
            # returned — callers (including tests) may hold/reuse that
            # same dict object elsewhere.
            merged_detail = {**detail, "ticker_already_connected": True}
            await _persist_verdict_row(today, verdict, merged_detail)

        await asyncio.wait_for(_compute_and_persist(), timeout=5.0)
        _last_recorded_date = today
    except Exception as e:
        logger.warning(
            "[CONN-TICKER-CALENDAR] daily verdict recording failed for "
            "already-connected ticker: %s", e,
        )
