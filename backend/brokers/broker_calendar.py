"""NSE/MCX holiday master fetch, MCX evening-close and DST sync, holidays-store mirroring.

Pure no-behaviour extraction from broker_apis.py; broker_apis re-exports every
name below so ``backend.brokers.broker_apis.<name>`` keeps working.
"""
import time as _time

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.brokers.broker_apis")


_NSE_SEGMENT_MAP: dict[str, str] = {
    "NSE": "CM",
    "BSE": "CM",
    "NFO": "FO",
    "CDS": "CD",
    "MCX": "COM",
}

# Daily-TTL cache for fetch_special_sessions.
# Format: {exchange: (cached_date, list_of_session_dicts)}


_NSE_HOLIDAY_JSON_MEMO: dict = {}
_NSE_HOLIDAY_JSON_MEMO_TTL_SEC = 5.0


def _fetch_nse_holiday_master_json() -> "dict | None":
    """Raw HTTP fetch of the NSE holiday-master feed — the ONE place the
    literal URL appears as a real call (SSOT, enforced by
    `test_ssot_nse_url_is_in_one_place`: "a URL migration is a one-line
    change"). Both `_fetch_holidays_from_nse` (per-exchange bare-date
    set, every existing caller's contract) and
    `_fetch_mcx_evening_closed_dates` (per-segment morning/evening-session
    granularity, 2026-10-20 fix) call THIS shared primitive instead of
    each hand-rolling their own `requests.get`.

    Memoized for `_NSE_HOLIDAY_JSON_MEMO_TTL_SEC` (2026-10-20 fix,
    replaces the previously-deferred "thread a shared `raw_data` param
    through both callers" approach — this needs zero call-site or test
    changes for the two existing callers, since both still just call
    this one function). A genuinely successful fetch is memoized; a
    failure (`None`) is never memoized, so the next call — even a
    millisecond later — gets a real retry rather than a cached failure.
    Returns the parsed JSON dict, or None on any failure (network,
    non-2xx, bad JSON) — callers fail open to their own empty-result
    default.
    """
    import time as _time
    import requests

    cached = _NSE_HOLIDAY_JSON_MEMO.get("v")
    if cached and (_time.monotonic() - cached[0]) < _NSE_HOLIDAY_JSON_MEMO_TTL_SEC:
        return cached[1]

    try:
        resp = requests.get(
            "https://www.nseindia.com/api/holiday-master?type=trading",
            headers={"User-Agent": "Mozilla/5.0"}, timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return None

    _NSE_HOLIDAY_JSON_MEMO["v"] = (_time.monotonic(), data)
    return data


def _fetch_holidays_from_nse(exchange: str) -> set:
    """Direct NSE public-API fetch (Tier 4 in `fetch_holidays`; ALSO the
    primary path invoked by `_task_holiday_refresh`). Returns a set of
    `date` objects; empty set on any failure so the caller can decide
    what to do (cache empty, retry, etc.)."""
    from datetime import datetime as dt_datetime

    holidays: set = set()
    data = _fetch_nse_holiday_master_json()
    if data is None:
        return holidays
    try:
        segment = _NSE_SEGMENT_MAP.get(exchange, "CM")
        entries = data.get(segment, [])
        for h in entries:
            d = h.get("tradingDate", "")
            if d:
                try:
                    holidays.add(dt_datetime.strptime(d, "%d-%b-%Y").date())
                except ValueError:
                    pass
    except Exception:
        pass
    return holidays


def _fetch_mcx_evening_closed_dates() -> "set | None":
    """Fetch the NSE holiday-master feed's ``COM`` (MCX commodity) segment
    and return the subset of holiday dates where
    ``evening_session == "Closed"`` — i.e. MCX does NOT reopen for its
    17:00+ evening session on that date, unlike the blanket
    ``evening_open_on_holidays: true`` assumption in backend_config.yaml,
    which is wrong for ~8-9 of MCX's ~21 holidays/year (confirmed live
    2026-10-20: 9 of 21 COM entries carry ``evening_session: "Closed"``).

    Shares `_fetch_nse_holiday_master_json` as the SOURCE of the literal
    URL with `_fetch_holidays_from_nse` (the SSOT fix `_fetch_nse_holiday_master_json`
    itself exists for). The two functions still call that shared
    primitive independently — no `raw_data` threaded through either
    call signature — but `_fetch_nse_holiday_master_json`'s own
    short-TTL memo (`_NSE_HOLIDAY_JSON_MEMO`, 2026-10-20 fix) now
    collapses the second of these two calls into a cache hit when they
    land within the same `_task_holiday_refresh` MCX-branch cycle
    (milliseconds apart), without touching this function's signature or
    either existing caller's test mocks — the originally-proposed
    `raw_data`-threading approach was deferred for exactly that test-risk
    reason; this one doesn't carry it.

    Field names/shape confirmed directly against the live feed (not
    guessed): each ``COM`` entry carries ``tradingDate``, ``weekDay``,
    ``description``, ``morning_session`` ("Open"/"Closed"/null),
    ``evening_session`` ("Open"/"Closed"/null), ``Sr_no``.

    Returns ``None`` (NOT an empty set) when the fetch or parse fails —
    distinct from a genuinely-empty "nothing is evening-closed this year"
    result (2026-10-20 fix). This distinction is load-bearing for the
    reconciliation delete in ``_upsert_mcx_evening_closed_sessions_coro``:
    treating a failed fetch's `None` the same as a real empty set would
    make a transient NSE outage wipe every already-recorded evening-closed
    row, incorrectly reading MCX as open on an evening it's genuinely
    closed. Callers must check ``is not None`` before reconciling, and
    may still treat ``None`` as "skip this cycle, change nothing" for the
    insert side too — never fails CLOSED and accidentally blocks a
    genuinely-open evening.
    """
    from datetime import datetime as dt_datetime

    closed: set = set()
    data = _fetch_nse_holiday_master_json()
    if data is None:
        return None
    try:
        com_entries = data.get("COM")
    except Exception:
        return None
    # A missing/renamed `COM` key, a wrong-shaped value, or an empty list
    # all look like "the feed didn't give us real COM data" -- the same
    # could-not-determine case as a fetch/parse failure, NOT a genuine
    # "nothing is evening-closed this year" result (2026-10-20 fix). A
    # real year has ~8-9 evening-closed dates; treating a malformed
    # response as an innocent empty set here would let
    # `_upsert_mcx_evening_closed_sessions_coro`'s reconciliation delete
    # wipe every already-recorded evening-closed row.
    if not isinstance(com_entries, list) or not com_entries:
        return None
    try:
        for h in com_entries:
            if str(h.get("evening_session") or "").strip().lower() != "closed":
                continue
            d = h.get("tradingDate", "")
            if not d:
                continue
            try:
                closed.add(dt_datetime.strptime(d, "%d-%b-%Y").date())
            except ValueError:
                pass
    except Exception:
        return None
    return closed


async def _upsert_mcx_evening_closed_sessions_coro(dates: set) -> int:
    """Auto-insert a zero-width (``start_time == end_time == 00:00:00``)
    ``market_special_sessions`` row for ``exchange="MCX"`` for each date
    in *dates* — EXCLUDING weekend dates (verified:
    ``next_market_open_ist()``'s weekend branch treats mere ROW EXISTENCE
    for a date as "open" regardless of that row's own start/end window,
    so auto-inserting a closed row on e.g. a Sunday would incorrectly
    flip that Sunday to a valid trading day in that unrelated function).

    ``source="nse_auto"`` so this NEVER collides with/overwrites an
    operator-entered row (e.g. a Diwali Muhurat session) for the same
    (exchange, date, start_time) — the ON CONFLICT clause only updates
    rows this same auto-job previously wrote.  Idempotent — re-running
    with the same *dates* re-upserts the identical row.

    Reconciliation (2026-10-20 fix): also DELETEs any previously
    auto-inserted row whose date is no longer in *dates* — i.e. NSE has
    since revised that date's evening session back to "Open". Without
    this, a date that briefly appeared "evening closed" in the feed
    stayed wrongly blocked forever. The delete is deliberately narrow:
    - ``exchange='MCX' AND source='nse_auto' AND start_time=end_time``
      (the exact auto-insert marker) — NEVER an operator/manual row, and
      NEVER a non-zero-width special session (a real Muhurat window).
    - ``date >= today`` (IST) — NEVER a historical row; the past can't
      be re-opened and doesn't need reconciling.
    - computed as a set-difference against the freshly-queried existing
      rows, not a blind "delete where date not in (...)" over the whole
      table, so an empty *dates* genuinely means "clear everything
      forward-looking" rather than relying on SQL array-vs-empty-list
      edge cases.

    **Caller contract, load-bearing**: *dates* must come from a
    SUCCESSFUL fetch (``_fetch_mcx_evening_closed_dates()`` returning
    not-``None``). Passing an empty set because the fetch FAILED (as
    opposed to a genuine "nothing is closed this year" result) would
    make this function delete every real evening-closed row during a
    transient NSE outage — letting real orders through on an evening
    MCX is genuinely, deliberately closed. This function has no way to
    tell the two apart itself; callers must gate on the fetch's own
    ``None``/not-``None`` distinction before calling this at all.

    Returns ``len(rows)`` — the count of (post weekend-exclusion) dates
    ATTEMPTED via the INSERT, not necessarily the count actually applied:
    the ON CONFLICT clause's ``WHERE ... source = 'nse_auto'`` guard
    silently skips any row whose existing (exchange, date, start_time)
    key already belongs to an operator/manual row, so this count can
    overstate what was really written for a date an operator has already
    claimed. Any DB failure — upsert, reconcile, or connection — is
    logged (not silently swallowed, previously `except Exception: return 0`
    logged nothing at all) and returns 0.
    """
    from datetime import datetime, time as dtime, timezone
    from sqlalchemy import text as _text, bindparam
    from backend.shared.helpers.date_time_utils import timestamp_indian
    try:
        from backend.api.database import async_session
    except Exception as e:
        logger.warning(f"_upsert_mcx_evening_closed_sessions_coro: DB session import failed: {e}")
        return 0
    non_weekend = {d for d in dates if d.weekday() < 5}
    now_utc = datetime.now(timezone.utc)
    today = timestamp_indian().date()
    zero = dtime(0, 0, 0)
    rows = [
        {"exchange": "MCX", "date": d, "start_time": zero, "end_time": zero,
         "reason": "MCX evening session closed (NSE holiday feed)",
         "source": "nse_auto", "created_at": now_utc}
        for d in non_weekend
    ]
    _upsert_sql = _text("""
        INSERT INTO market_special_sessions
            (exchange, date, start_time, end_time, reason, source, created_at)
        VALUES
            (:exchange, :date, :start_time, :end_time, :reason, :source, :created_at)
        ON CONFLICT (exchange, date, start_time) DO UPDATE SET
            end_time   = EXCLUDED.end_time,
            reason     = EXCLUDED.reason,
            source     = EXCLUDED.source
        WHERE market_special_sessions.source = 'nse_auto'
    """)
    _select_existing_sql = _text("""
        SELECT date FROM market_special_sessions
        WHERE exchange = 'MCX' AND source = 'nse_auto'
          AND start_time = end_time AND date >= :today
    """)
    try:
        async with async_session() as s:
            if rows:
                await s.execute(_upsert_sql, rows)
            existing = await s.execute(_select_existing_sql, {"today": today})
            existing_dates = {r[0] for r in existing.fetchall()}
            if not non_weekend and existing_dates:
                # Defense-in-depth (2026-10-20 fix, re-scoped same day): an
                # ALL-EMPTY fresh closed-set with existing auto-rows present
                # is suspicious, not a legitimate "NSE revised everything
                # back to open" — a real year carries ~8-9 evening-closed
                # dates. This is a second layer behind item 3's
                # None-on-malformed-COM fix: a renamed field or an
                # all-entries-failed-to-parse response could still produce
                # an innocent-looking empty `set()` through some other path.
                # Skip the reconciliation delete entirely rather than wipe
                # every real row.
                #
                # Checked against `non_weekend` (the weekday-filtered set
                # that actually feeds the DELETE's `stale` computation
                # below), not the raw `dates` param — a fetch returning only
                # weekend-falling closed dates used to leave `dates`
                # non-empty but `non_weekend` empty, bypassing this guard
                # and reconciling away every existing row anyway. Closed.
                logger.warning(
                    "[MCX-EVENING-CLOSED] refusing to reconcile — fresh "
                    "weekday closed-set is empty but %d existing auto-row(s) "
                    "found; treating as suspicious, not a legitimate full "
                    "revert: %s",
                    len(existing_dates), sorted(existing_dates),
                )
            else:
                stale = existing_dates - non_weekend
                if stale:
                    _delete_sql = _text("""
                        DELETE FROM market_special_sessions
                        WHERE exchange = 'MCX' AND source = 'nse_auto'
                          AND start_time = end_time AND date IN :stale_dates
                    """).bindparams(bindparam("stale_dates", expanding=True))
                    await s.execute(_delete_sql, {"stale_dates": list(stale)})
                    logger.info(
                        "[MCX-EVENING-CLOSED] reconciled %d stale auto-row(s) "
                        "no longer in the NSE feed's closed set: %s",
                        len(stale), sorted(stale),
                    )
            await s.commit()
        return len(rows)
    except Exception as e:
        logger.warning(
            f"_upsert_mcx_evening_closed_sessions_coro: DB upsert/reconcile "
            f"failed (non-fatal, existing rows untouched this cycle): {e}"
        )
        return 0


async def _sync_mcx_dst_close_time_coro(today=None):
    """Keep ``exchange_schedule``'s default MCX close_time correct across
    MCX's twice-yearly US-DST-tracking revision for non-agri commodities
    (bullion/energy/base metals) — 23:30 IST while US DST is active,
    23:55 IST otherwise. See
    ``backend.api.algo.derivatives.mcx_non_agri_close_time()`` for the
    resolution rule, and CLAUDE.md's "MCX DST-aware non-agri close time"
    entry for the incident this fixes (a genuinely still-open 23:37 IST
    CRUDEOIL position treated as already past expiry during the 2026-11
    winter window, because every reader of MCX's close time — this
    table, directly or via ``exchange_clock._effective_gate_rows()`` —
    carried a flat, year-round 23:30 hardcode).

    Scope, deliberately narrow — mirrors
    ``_upsert_mcx_evening_closed_sessions_coro``'s never-clobber-an-
    operator-row discipline:
      - Touches ONLY the recurring default row
        (``gate='MCX' AND date IS NULL AND session_name='regular'``) —
        never a date-specific override row (a genuine special session,
        e.g. a one-off early close, is not this seasonal mechanism's
        business).
      - Touches ONLY ``source='system'`` rows — the exact same guard
        ``exchange_clock.seed_and_warm()``'s own MCX migrations use — so
        an operator who has hand-edited the default row's close_time
        (any other ``source`` value) is never overwritten.
      - A no-op write (``close_time`` already correct) updates nothing
        and logs nothing — this runs once a day (piggybacked on the
        05:30 IST holiday refresh, plus its restart catch-up path), so a
        silent no-op on every ordinary day is the expected steady state.

    Returns the resolved ``datetime.time`` on success (whether or not a
    write actually happened), or ``None`` on any DB error — never raises;
    the caller is a fire-and-forget step inside a broader daily refresh
    and must not abort that refresh over this.
    """
    from datetime import time as dtime
    from sqlalchemy import text as _text
    from backend.api.algo.derivatives import mcx_non_agri_close_time
    from backend.shared.helpers.date_time_utils import timestamp_indian

    if today is None:
        today = timestamp_indian().date()
    resolved: dtime = mcx_non_agri_close_time(today)

    try:
        from backend.api.database import async_session
    except Exception as e:
        logger.warning(f"_sync_mcx_dst_close_time_coro: DB session import failed: {e}")
        return None

    try:
        async with async_session() as s:
            result = await s.execute(_text("""
                UPDATE exchange_schedule
                SET close_time = :close_time
                WHERE gate = 'MCX'
                  AND date IS NULL
                  AND session_name = 'regular'
                  AND source = 'system'
                  AND close_time IS DISTINCT FROM :close_time
            """), {"close_time": resolved})
            await s.commit()
        if result.rowcount:
            logger.info(
                "[MCX-DST-CLOSE] exchange_schedule default MCX close_time "
                "synced to %s IST (today=%s)",
                resolved.strftime("%H:%M"), today.isoformat(),
            )
            try:
                # Force, not the public `refresh()` — that one skips the
                # DB round-trip whenever the cache is still within its
                # own 60s TTL (e.g. just warmed by this same 05:30
                # wake-up's `load_today_open_time()` call), which would
                # silently defer picking up the write just made above.
                from backend.api.helpers import exchange_clock
                async with exchange_clock._CACHE_LOCK:
                    await exchange_clock._force_refresh()
            except Exception as e:
                logger.warning(
                    f"[MCX-DST-CLOSE] close_time written but in-process "
                    f"exchange_clock cache refresh failed (will self-heal "
                    f"within its own TTL): {e}"
                )
        return resolved
    except Exception as e:
        logger.warning(f"[MCX-DST-CLOSE] sync failed (non-fatal, existing row untouched): {e}")
        return None


def _read_market_holidays_sync(exchange: str) -> set:
    """Synchronous read of `market_holidays` for `exchange` in the current
    IST year. Uses the sync-friendly connection path via `asyncio.run` on a
    scratch loop when no loop is running, else schedules the coroutine.

    Returns a set of `date` objects. Never raises — DB errors return empty.
    """
    from backend.api.persistence.write_queue import run_on_main_loop
    return run_on_main_loop(_read_market_holidays_async(exchange), default=set())


async def _read_market_holidays_async(exchange: str) -> set:
    """Async DB query — returns set of `date` for `exchange` in the current
    IST calendar year. Filtered to current year to match the semantic
    contract of the legacy tiers (year-scoped cache).

    Year is derived from ``timestamp_indian().date()``, NOT
    ``date.today()`` (2026-10-20 fix, same bug class as
    ``fetch_holidays``'s Tier 1/2 fix) — relevant specifically around
    IST New Year's: between IST 00:00 and 05:30 on Jan 1, system-local
    UTC time is still Dec 31, so ``date.today().year`` would read the
    PRIOR year and filter out the very holidays this call needs.
    """
    from sqlalchemy import select, and_, extract
    from backend.shared.helpers.date_time_utils import timestamp_indian
    try:
        from backend.api.database import async_session
        from backend.api.models import MarketHoliday
    except Exception:
        return set()
    year = timestamp_indian().date().year
    async with async_session() as s:
        rows = await s.execute(
            select(MarketHoliday.date).where(
                and_(
                    MarketHoliday.exchange == exchange,
                    extract("year", MarketHoliday.date) == year,
                )
            )
        )
        return {r[0] for r in rows.all()}


def _mirror_to_holidays_store(exchange: str, holidays: set) -> None:
    """After a Tier-3 hit, populate the in-process `holidays_store` cache
    so future callers short-circuit at Tier 1 rather than repeating the
    DB read."""
    try:
        from backend.api.persistence.holidays_store import (
            _MEM_CACHE as _hol_mem,
            _ist_year as _hol_year,
        )
        yr = _hol_year()
        _hol_mem[(exchange, yr)] = holidays
    except Exception:
        pass


def _upsert_market_holidays_async(
    exchange: str, holidays: set, source: str = "nse_auto",
) -> None:
    """Fire-and-forget UPSERT into `market_holidays`. Called from Tier-4
    NSE fallback (best-effort) and from `_task_holiday_refresh` (authoritative).

    Idempotent PK on (exchange, date). A row that was previously stored but
    is missing from the current `holidays` set is NOT deleted — a mid-year
    holiday removal is rare enough to warrant operator review rather than
    silent auto-delete.
    """
    try:
        import asyncio as _asyncio
        loop = _asyncio.get_running_loop()
        loop.create_task(_upsert_market_holidays_coro(exchange, holidays, source))
    except RuntimeError:
        # No running loop — likely import-time or a sync test. Skip.
        pass
    except Exception:
        pass


async def _upsert_market_holidays_coro(
    exchange: str, holidays: set, source: str,
) -> int:
    """Async body of `_upsert_market_holidays_async`. Returns rows inserted
    or updated (best-effort; PG doesn't distinguish on ON CONFLICT DO UPDATE).

    KNOWN FOLLOW-UP (flagged 2026-10-20, pre-existing limitation, not
    introduced by the D3 MCX-evening-granularity work and not fixed
    here): this UPSERT only ever ADDS/refreshes rows for dates NSE
    currently reports as holidays — it never REMOVES a stale
    `market_holidays` row for a date NSE later revises to a trading day
    (e.g. a holiday rescheduled or cancelled). `fetch_holidays`'s Tier 3
    would keep serving that stale date as a holiday indefinitely. Also,
    on any DB failure this silently returns 0 with no caller-visible
    distinction from "nothing needed upserting" — both are pre-existing,
    not touched by this pass."""
    from datetime import datetime, timezone
    from sqlalchemy import text as _text
    try:
        from backend.api.database import async_session
    except Exception:
        return 0
    if not holidays:
        return 0
    now_utc = datetime.now(timezone.utc)
    rows = [
        {"exchange": exchange, "date": d, "source": source, "captured_at": now_utc}
        for d in holidays
    ]
    _upsert_sql = _text("""
        INSERT INTO market_holidays (exchange, date, source, captured_at)
        VALUES (:exchange, :date, :source, :captured_at)
        ON CONFLICT (exchange, date) DO UPDATE SET
            source      = EXCLUDED.source,
            captured_at = EXCLUDED.captured_at
    """)
    try:
        async with async_session() as s:
            await s.execute(_upsert_sql, rows)
            await s.commit()
        return len(rows)
    except Exception:
        return 0


def _trigger_holidays_store_populate(exchange: str, holidays: set) -> None:
    """Schedule a background write to holidays_store from a sync context.

    Schedules on the running event loop if one exists. Silently skips
    in test / import-only contexts where no loop is running.
    """
    try:
        import asyncio as _asyncio
        from backend.api.persistence.holidays_store import (
            _MEM_CACHE as _hol_mem,
            _ist_year as _hol_year,
            _enqueue_db as _hol_enqueue,
        )
        yr = _hol_year()
        key = (exchange, yr)
        # Populate Tier 1 synchronously — it's just a dict write.
        if key not in _hol_mem:
            _hol_mem[key] = holidays
        # Enqueue DB write — also sync (just puts to a queue).
        _hol_enqueue(exchange, yr, holidays)
    except Exception:
        pass  # never let background populate surface to the caller
