"""data_refresh: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

from backend.shared.env_flags import conn_service_enabled
import asyncio
import time as _time
from backend.api.cache import peek as _cache_peek_chain
from backend.api.persistence.instruments_warm_policy import warm_fresh as _instruments_warm_fresh
from datetime import date, datetime, timedelta, time as dtime, timezone
from backend.api.helpers import exchange_clock
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.api.background_tasks.pnl_sync import (
    _pnl_sync_resume_after_restart,
    _spawn_daily_pnl_sync,
)
from backend.api.background_tasks.market_status import _resolve_market_status_today
from backend.api.background_tasks._common import _run, logger
from backend.api.background_tasks.market_content import _spawn_daily_content_refresh, _startup_spawn_window_open

async def _task_instruments() -> None:
    """Warm the Kite instrument cache once at startup and daily at 08:00 IST."""
    from backend.api.routes.instruments import _fetch_instruments, CHAIN_EXCHANGES as _CHAIN_EXCH
    from backend.api.cache import _store
    import time as _time

    def _save_instruments_file(result) -> bool:
        from backend.api.persistence import instruments_file_cache
        return instruments_file_cache.save(result)

    def _load_instruments_file():
        from backend.api.persistence import instruments_file_cache
        return instruments_file_cache.load_today()

    def _install(result):
        _store["instruments"] = (_time.monotonic() + 86400, result)

    def _install_chain(result):
        # Rebuild the chain expiries index from the dump (free filter, no broker call).
        from backend.api.routes.instruments import _build_expiries_index, InstrumentsResponse as _IR
        _chain_items = [i for i in result.items if i.e in _CHAIN_EXCH]
        if _chain_items:
            _store["instruments_chain"] = (_time.monotonic() + 86400,
                _IR(cycle_date=result.cycle_date, count=len(_chain_items), items=_chain_items))
            exp_idx = _build_expiries_index(_chain_items)
            _store["instruments_chain_expiries"] = (_time.monotonic() + 86400, exp_idx)
            logger.info(
                "Background: instruments_chain_expiries rebuilt - %d NFO+MCX rows, %d underlyings - %s",
                len(_chain_items), len(exp_idx),
                {k: v for k, v in list(exp_idx.items())[:8]},
            )

    async def _warm():
        try:
            result = await _run(_fetch_instruments)
            _install(result)
            await _run(_save_instruments_file, result)  # GAP-53: survive a restart
            logger.info(f"Background: instruments cache warmed ({result.count} rows)")
            _install_chain(result)
        except Exception as e:
            logger.error(f"Background: instruments warm failed: {e}")

    # 120 s delay: _task_sparkline_warm's _qt_broker_token_map download (6 exchanges)
    # must finish first; overlapping the two downloads is a double-NFO-peak OOM
    # (2026-07-25, expiry day, 300K+ NFO rows).
    # GAP-53: a dump persisted for today's session is reused on restart, so the
    # +120 s re-download below is skipped (no DB; see instruments_file_cache).
    _persisted = await _run(_load_instruments_file)
    if _persisted is not None:
        _install(_persisted)
        _install_chain(_persisted)
        logger.info(f"Background: instruments restored from file cache ({_persisted.count} rows)")
    await asyncio.sleep(120)
    if not _instruments_warm_fresh(_store.get("instruments")):  # GAP-53
        await _warm()

    while True:
        now = timestamp_indian()
        # Refresh at 08:00 IST daily (Kite master updates ~07:30)
        next_warm = now.replace(hour=8, minute=0, second=0, microsecond=0)
        if now >= next_warm:
            next_warm += timedelta(days=1)
        sleep_s = (next_warm - now).total_seconds()
        logger.info(f"Background: instruments task sleeping {sleep_s/3600:.1f}h until next warm")
        await asyncio.sleep(sleep_s)
        await _warm()


async def _task_chain_instruments() -> None:
    """Warm NFO+MCX instruments cache at T+30s, then refresh daily at 08:02 IST.

    Loads only NFO + MCX instruments (~35K rows) instead of the full 156K
    row dump, keeping memory pressure low and chain-quotes scans fast.
    Intentionally starts 30s after startup (well before _task_instruments at
    T+120s) so chain-quotes becomes responsive quickly after a restart.

    No timeout_seconds — OOM invariant from 2026-07-25 bans timeouts on
    instrument downloads. The while True loop is mandatory — supervised
    tasks must park, not return (returning triggers _supervised tight loop).
    """
    from backend.api.cache import _store
    from backend.api.routes.instruments import _fetch_chain_instruments, CHAIN_EXCHANGES as _CHAIN_EXCH

    async def _warm():
        from backend.api.routes.instruments import _build_expiries_index, InstrumentsResponse as _IR
        # Fast path: build from existing full instruments cache — no broker call.
        _full = _cache_peek_chain("instruments")
        if _full is not None:
            _chain_items = [i for i in _full.items if i.e in _CHAIN_EXCH]
            logger.info("[bg-chain-instruments] instruments cache has %d total rows, %d NFO+MCX", len(_full.items), len(_chain_items))
            if _chain_items:
                _store["instruments_chain"] = (_time.monotonic() + 86400,
                    _IR(cycle_date=_full.cycle_date, count=len(_chain_items), items=_chain_items))
                exp_idx = _build_expiries_index(_chain_items)
                _store["instruments_chain_expiries"] = (_time.monotonic() + 86400, exp_idx)
                logger.info(
                    "[bg-chain-instruments] built from instruments cache: %d NFO+MCX, %d underlyings — %s",
                    len(_chain_items), len(exp_idx),
                    {k: v for k, v in list(exp_idx.items())[:8]},
                )
                return
            else:
                logger.warning("[bg-chain-instruments] instruments cache warm but no NFO+MCX rows — falling back to broker")
        # Fallback: download NFO+MCX from broker (T+10–220s before instruments warms).
        try:
            result = await _run(_fetch_chain_instruments)
            if result is not None:
                _store["instruments_chain"] = (_time.monotonic() + 86400, result)
                exp_idx = _build_expiries_index(result.items)
                _store["instruments_chain_expiries"] = (_time.monotonic() + 86400, exp_idx)
                logger.info(
                    "[bg-chain-instruments] broker fetch: %d NFO+MCX, %d underlyings — %s",
                    result.count, len(exp_idx),
                    {k: v for k, v in list(exp_idx.items())[:8]},
                )
        except Exception as exc:
            logger.warning(f"[bg-chain-instruments] fetch failed: {exc}")

    await asyncio.sleep(10)

    # Retry with backoff if Kite accounts aren't available yet — conn_service
    # may take ~90s after a deployment restart to restore tokens. Retries at
    # T+40s, T+100s, T+220s before giving up and waiting until 08:02 IST.
    await _warm()
    for _retry_delay in (30, 60, 120):
        if _cache_peek_chain("instruments_chain") is not None:
            break
        logger.info(
            "[bg-chain-instruments] cache cold after warm, retrying in %ds (conn_service may still be starting)",
            _retry_delay,
        )
        await asyncio.sleep(_retry_delay)
        await _warm()

    while True:
        now = timestamp_indian()
        # Refresh at 08:02 IST daily (2 minutes after Kite master at 08:00)
        next_run = now.replace(hour=8, minute=2, second=0, microsecond=0)
        if next_run <= now:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(
            f"[bg-chain-instruments] sleeping {sleep_s/3600:.1f}h until next warm"
        )
        await asyncio.sleep(sleep_s)
        await _warm()


async def _hr_marker_date() -> "date | None":
    """DB-backed 'did today's holiday-refresh cron already run' marker.

    Restart-safety fix (2026-10-20): `_task_holiday_refresh`'s loop was
    previously a pure wall-clock sleep-until-next-05:30 cycle with no DB
    check at all. A restart landing AFTER 05:30 silently skipped that
    whole day's calendar refresh with no catch-up — masked most days by
    the Tier-3 DB holiday cache serving yesterday's data, but a same-day
    calendar change (e.g. an ad-hoc SEBI special-session announcement)
    would be missed entirely until the NEXT day's 05:30 wake-up. Module-
    level (not nested in `_task_holiday_refresh`) so it — and the
    catch-up decision below — are independently unit-testable without
    driving the task's own infinite loop.
    """
    from backend.shared.helpers.settings import get_string
    raw = get_string("task_markers.holiday_refresh_date", "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except Exception:
        return None

async def _hr_mark_done(d: date) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(
        "task_markers.holiday_refresh_date", d.isoformat(),
        category="task_markers",
        description=(
            "Last IST date the 05:30 holiday-refresh cron completed "
            "(restart-safety marker — gates both the restart catch-up "
            "check and the normal scheduled wake-up)."
        ),
    )


def _hr_needs_catchup(now_ist: datetime, marker_date: "date | None",
                       target_time: dtime) -> bool:
    """Pure decision: should a just-started process run the holiday
    refresh immediately instead of waiting for the next scheduled slot?

    True only when today's scheduled time has already passed AND today's
    run hasn't happened yet per the marker. Split out as a pure function
    (no I/O) so the restart-catch-up behaviour is directly testable."""
    return now_ist.time() >= target_time and marker_date != now_ist.date()


async def _task_holiday_refresh() -> None:
    """Daily early-morning cron — 05:30 IST (configurable via ``holiday_refresh_time``).

    Two responsibilities in a single wake-up:

    1. **NSE holiday calendar** — Fetches trading holidays from the NSE public
       API for every distinct ``holiday_exchange`` in ``market_segments``
       (NSE + MCX today) and UPSERTs them into the ``market_holidays`` DB
       table with ``source='nse_auto'``.

    2. **Best-effort token refresh** — Calls the broker connection's login
       helper for every account so that short-lived access tokens are renewed
       ahead of the 06:00 AM expiry window. No-op under
       ``RAMBOQ_USE_CONN_SERVICE=1`` (the conn service owns its own pre-warm).
       The ``@retry_kite_conn`` decorator auto-recovers on the next API call if
       this fails, so the block never raises.

    Retry cadence (holiday calendar only):
      • First attempt at ``holiday_refresh_time`` (default 05:30 IST) each day.
      • On failure (network error / empty response), retry every 30 min
        until 08:00 IST, then give up for the day. The prior day's rows
        remain in the table; `fetch_holidays` Tier 3 still serves them.

    Idempotent — the ON CONFLICT UPDATE path just refreshes `captured_at`.
    Zero-op when the NSE API is reachable and nothing changed.

    Ships as its own asyncio task so a stuck HTTP call (10 s timeout in
    `_fetch_holidays_from_nse`) does not block any other cron.
    """
    from backend.brokers.broker_apis import (
        _fetch_holidays_from_nse, _upsert_market_holidays_coro,
        _mirror_to_holidays_store,
    )
    from backend.shared.helpers.utils import config as _cfg

    def _next_run_at(now_ist: datetime) -> datetime:
        """Return the next 05:30 IST slot after `now_ist`."""
        from backend.shared.helpers.market_times import holiday_refresh_time
        _hr = holiday_refresh_time()
        hh, mm = _hr.hour, _hr.minute
        slot = now_ist.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if slot <= now_ist:
            slot += timedelta(days=1)
        return slot

    def _exchanges_to_refresh() -> list[str]:
        """De-dup list of `holiday_exchange` values across configured segments."""
        segs = _cfg.get("market_segments", {}) or {}
        seen: list[str] = []
        for _name, seg in segs.items():
            exch = (seg or {}).get("holiday_exchange", "NSE").upper().strip()
            if exch and exch not in seen:
                seen.append(exch)
        return seen or ["NSE"]

    async def _refresh_once(exch: str) -> tuple[bool, int]:
        """Fetch → upsert for one exchange. Returns (success, count).

        A `success=False` return signals the caller to retry on the
        every-30-min schedule.
        """
        # Diff against prior known set for logging.
        prev: set = set()
        try:
            from backend.brokers.broker_apis import (
                _read_market_holidays_async as _read,
            )
            prev = await _read(exch)
        except Exception:
            prev = set()

        # Blocking NSE HTTP call — offload to a thread so the event loop
        # stays responsive (10 s timeout inside _fetch_holidays_from_nse).
        try:
            loop = asyncio.get_running_loop()
            got: set = await loop.run_in_executor(
                None, _fetch_holidays_from_nse, exch,
            )
        except Exception as e:
            logger.warning(f"[HOLIDAY-REFRESH] exchange={exch} NSE fetch raised: {e}")
            return False, 0
        if not got:
            logger.warning(
                f"[HOLIDAY-REFRESH] exchange={exch} NSE returned empty — "
                "will retry"
            )
            return False, 0

        try:
            n = await _upsert_market_holidays_coro(exch, got, "nse_auto")
        except Exception as e:
            logger.error(f"[HOLIDAY-REFRESH] exchange={exch} DB upsert failed: {e}")
            return False, 0

        # MCX evening-closed-holiday granularity (2026-10-20 fix) — the
        # blanket `evening_open_on_holidays: true` in backend_config.yaml
        # assumes MCX always reopens 17:00+ on a calendar-closed day, which
        # is wrong for ~8-9 of MCX's ~21 holidays/year. Auto-insert a
        # zero-width `market_special_sessions` row (exchange="MCX") for
        # each evening-closed date from the NSE feed's own per-segment
        # `evening_session` field, letting `is_market_open`'s existing
        # special-session precedence rule correctly read "closed all day"
        # for those specific dates instead. MCX-only by design (the other segments have no evening session).
        if exch == "MCX":
            from backend.api.helpers.mcx_full_holidays import refresh as _mcx_full; await _mcx_full()  # GAP-14
            try:
                from backend.brokers.broker_apis import (
                    _fetch_mcx_evening_closed_dates,
                    _upsert_mcx_evening_closed_sessions_coro,
                )
                loop2 = asyncio.get_running_loop()
                evening_closed = await loop2.run_in_executor(
                    None, _fetch_mcx_evening_closed_dates,
                )
                # `is not None`, NOT a bare truthiness check (2026-10-20
                # fix) — `_fetch_mcx_evening_closed_dates()` now returns
                # `None` on a FAILED fetch, distinct from a genuinely
                # empty set ("nothing is evening-closed this year" per
                # the feed). A bare `if evening_closed:` would skip the
                # reconciliation delete on a real empty result too,
                # leaving stale rows from a prior year's closed dates
                # never cleared. `None` (fetch failed) still correctly
                # skips the whole block — we never want to reconcile
                # against data we don't actually have.
                if evening_closed is not None:
                    written = await _upsert_mcx_evening_closed_sessions_coro(evening_closed)
                    logger.info(
                        "[HOLIDAY-REFRESH] MCX evening-closed special sessions: "
                        "%d dates from feed, %d written (weekend dates excluded)",
                        len(evening_closed), written,
                    )
                else:
                    logger.warning(
                        "[HOLIDAY-REFRESH] MCX evening-closed special-session "
                        "fetch failed — skipping this cycle, leaving existing "
                        "rows untouched (not reconciling against no data)"
                    )
            except Exception as e:
                logger.warning(
                    f"[HOLIDAY-REFRESH] MCX evening-closed special-session "
                    f"ingestion failed (non-fatal): {e}"
                )

            # MCX non-agri DST-tracking close time (2026-11-21, THIRD
            # pass — re-wired live). MCX revises its bullion/energy/
            # base-metals evening close twice a year tracking US DST
            # (23:30 in-DST, 23:55 winter). Keeps exchange_schedule's
            # default MCX row in sync so every reader (this table
            # directly, exchange_clock, DTE/Greeks in options.py, the
            # ticker quiet-window) agrees. Was deliberately left unwired
            # across two earlier passes:
            #   1. exchange_clock.py's weekday/midnight-wrap bug in
            #      sessions_with_snapshot_time_now()/
            #      is_market_active_for_prev_close() — FIXED via
            #      _effective_gate_rows_for_date/_anchor_snapshot_datetime/
            #      _effective_snapshot_day_offset. SessionGuard's own
            #      copy (_sg_recover_mcx_snapshot) had the identical bug
            #      and is fixed too, with its catch-up window's upper
            #      bound restored.
            #   2. _run_nav_compute_once()'s identical bare-time bug
            #      (now.time() < target) — FIXED via an operator-chosen
            #      same-day clamp: when the resolved row's own
            #      close_time+15min derivation crosses midnight, target
            #      is pinned to 23:59 the SAME day instead of rolling
            #      to 00:10 tomorrow. NAV now fires ~4 min after the
            #      real close instead of ~15, and the force-write grace
            #      window collapses to near-zero on such a day — both
            #      accepted tradeoffs, documented in that function's own
            #      docstring.
            # See docs/reference/market-hours-calendar.md "MCX DST-aware non-agri close time" for the
            # full writeup and `test_exchange_clock_mcx_winter_snapshot_gap.py`
            # / `test_session_guard_mcx_winter_snapshot.py` /
            # `test_nav_compute_trigger_time.py::TestWinterWrapBugConfirmedNotFixed`
            # for the regression coverage. Piggybacked on this same
            # daily/restart-catch-up wake-up — never its own cron.
            try:
                from backend.brokers.broker_apis import _sync_mcx_dst_close_time_coro
                _resolved_close = await _sync_mcx_dst_close_time_coro()
                logger.debug(
                    "[HOLIDAY-REFRESH] MCX non-agri DST close_time check: %s IST",
                    _resolved_close.strftime("%H:%M") if _resolved_close else "unresolved (DB error)",
                )
                from backend.api.helpers.mcx_schedule_assert import check_mcx_schedule_row  # GAP-28
                check_mcx_schedule_row()
                from backend.api.helpers.special_session_reminder import check_special_session_coverage  # GAP-86
                await check_special_session_coverage()
            except Exception as e:
                logger.warning(
                    f"[HOLIDAY-REFRESH] MCX non-agri DST close_time sync "
                    f"failed (non-fatal): {e}"
                )

        _mirror_to_holidays_store(exch, got | prev)  # GAP-27: keep manual rows
        added = sorted(d.isoformat() for d in (got - prev))
        removed = sorted(d.isoformat() for d in (prev - got))
        logger.info(
            f"[HOLIDAY-REFRESH] exchange={exch} prev={len(prev)} now={len(got)} "
            f"added={added} removed={removed}"
        )
        return True, n

    async def _do_all() -> dict:
        """Fire refresh for every exchange; retry pending ones every 30 min
        until 08:00 IST. Returns dict of outcomes."""
        exchanges = _exchanges_to_refresh()
        pending: set[str] = set(exchanges)
        outcomes: dict[str, tuple[bool, int]] = {}
        while pending:
            for exch in list(pending):
                ok, n = await _refresh_once(exch)
                outcomes[exch] = (ok, n)
                if ok:
                    pending.discard(exch)

            if not pending:
                break

            # Retry gate — 08:00 IST hard stop.
            now_ist = timestamp_indian()
            if now_ist.hour >= 8:
                logger.warning(
                    f"[HOLIDAY-REFRESH] give-up after 08:00 IST — still "
                    f"pending: {sorted(pending)}"
                )
                break
            await asyncio.sleep(30 * 60)
        return outcomes

    async def _hr_run_once(now_ist: datetime) -> None:
        """Run the full 05:30 wake-up body — market/news content-refresh
        spawn, holiday calendar refresh, best-effort token refresh — then
        mark today's run done. Shared by both the restart catch-up path
        (below, before the main loop starts) and the loop's own normal
        05:30 wake-up, so the same marker check protects both.
        """
        # Shared-clock spawn (2026-09 scheduling redesign) — fire the market/news
        # daily content refresh from this SAME wake-up, as its own independent
        # fire-and-forget task. Deliberately BEFORE `_do_all()` (retry-until-08:00
        # loop that can take hours) so a slow holiday-calendar retry never delays
        # spawning market/news, and vice versa — only the wake-up moment is shared.
        if _startup_spawn_window_open(now_ist):  # catch-up after 08:00: no Gemini
            _spawn_daily_content_refresh()

        # Same shared-clock piggyback (2026-12-01, operator instruction —
        # see `_spawn_daily_pnl_sync`'s own module comment above) — the
        # daily Kite/Dhan P&L+tradebook+ledger incremental sync. Also a
        # fully independent fire-and-forget task, for the identical reason.
        _spawn_daily_pnl_sync()

        outcomes: dict = {}
        try:
            await exchange_clock.load_today_open_time()
            logger.info("Background: 05:30 IST — NSE session open time loaded: %s",
                        exchange_clock.get_nse_open_time())
            outcomes = await _do_all()
            logger.info(f"Background: holiday refresh complete — {outcomes}")
        except Exception as e:
            logger.error(f"Background: holiday refresh crashed: {e}")

        # Re-warm the special-sessions cache for the new calendar day
        # (2026-10-20 fix) — direct await, no run_on_main_loop hop, so
        # the first sync caller of fetch_special_sessions() today (from
        # an async context already on the main loop) hits a warm cache
        # instead of the self-deadlock guard's uncached [] fallback.
        try:
            from backend.brokers.broker_apis import warm_special_sessions_cache
            await warm_special_sessions_cache()
        except Exception as e:
            logger.warning(f"Background: warm_special_sessions_cache failed: {e}")

        # Piggyback the daily market-status cache resolution onto this
        # same 05:30 wake-up (2026-10-28) — holiday + special-session
        # data for today is already warm at this point, so resolving
        # `_MARKET_STATUS_CACHE` here is free. `force=True` so a cache
        # entry left over from yesterday (a restart that skipped the
        # catch-up branch, or a process that never slept) is never
        # served into today. This is a pre-warm only, not the sole
        # resolution path — `_resolve_market_status_today()` also
        # resolves lazily on first call of the day for any process that
        # starts after 05:30 (the common case on a redeploy).
        try:
            await _resolve_market_status_today(force=True)
        except Exception as e:
            logger.warning(f"Background: market-status cache pre-warm failed: {e}")

        # Best-effort proactive token refresh — all broker types.
        # @retry_kite_conn auto-recovers on every subsequent API call if this
        # fails; do NOT raise so a login hiccup doesn't abort the loop.
        if not conn_service_enabled():
            from backend.brokers.connections import (
                Connections, KiteConnection, DhanConnection, GrowwConnection,
            )
            _conns = Connections()
            for _acct, _conn in (_conns.conn or {}).items():
                try:
                    if isinstance(_conn, KiteConnection):
                        _conn.get_kite_conn(test_conn=True)
                        logger.info("[TOKEN-REFRESH] Kite %s refreshed at 05:30", _acct)
                    elif isinstance(_conn, DhanConnection):
                        _conn.get_dhan_conn(test_conn=True)
                        logger.info("[TOKEN-REFRESH] Dhan %s refreshed at 05:30", _acct)
                    elif isinstance(_conn, GrowwConnection):
                        _conn.get_groww_conn()
                        logger.info("[TOKEN-REFRESH] Groww %s refreshed at 05:30", _acct)
                except Exception as _e:
                    logger.warning(
                        "[TOKEN-REFRESH] %s %s: best-effort refresh failed — "
                        "decorator will recover: %s",
                        type(_conn).__name__, _acct, _e,
                    )
        from backend.api.background_tasks.holiday_refresh_util import refresh_complete
        if refresh_complete(outcomes):  # GAP-36: a give-up is retried, not marked done
            await _hr_mark_done(now_ist.date())

    # ── Restart catch-up ──────────────────────────────────────────────
    # If this process starts cold AFTER today's scheduled time has
    # already passed and today's run hasn't happened yet (per the DB
    # marker — survives the restart that caused this), run it immediately
    # instead of silently waiting until tomorrow's 05:30 slot.
    _now0 = timestamp_indian()
    from backend.shared.helpers.market_times import holiday_refresh_time as _hrt
    _hh0, _mm0 = _hrt().hour, _hrt().minute
    if _hr_needs_catchup(_now0, await _hr_marker_date(), dtime(_hh0, _mm0)):
        logger.info(
            "Background: holiday-refresh restart catch-up — running "
            "immediately (today's scheduled run hasn't happened yet)"
        )
        await _hr_run_once(_now0)
    else:
        try:
            await _pnl_sync_resume_after_restart(
                _now0, await _hr_marker_date(), dtime(_hh0, _mm0),
            )
        except Exception as _e:
            logger.warning(f"[PNL-SYNC] resume-after-restart check failed: {_e}")

    while True:
        now = timestamp_indian()
        nxt = _next_run_at(now)
        sleep_s = (nxt - now).total_seconds()
        logger.info(
            f"Background: holiday refresh sleeping {sleep_s/3600:.1f}h until "
            f"{nxt.strftime('%H:%M')} IST"
        )
        try:
            await asyncio.sleep(sleep_s)
        except asyncio.CancelledError:
            raise

        await _hr_run_once(timestamp_indian())


async def _task_hedge_proxy_regression() -> None:
    """Periodic β regression for every active hedge-proxy pair.

    Stage 4 of the proxy-hedge feature. Runs once a day at 02:30 IST
    — outside market hours, low broker-quota window, after the daily
    sparkline warm has settled. For each active row whose
    `regression_at` is older than `hedge_proxies.regression_max_age_days`
    (default 7) the task fetches 60 days of daily closes for the
    proxy + target and writes back β + R² + regression_at.

    Idempotent: a row regressed yesterday gets skipped today. Operators
    can still hit the "Compute β" button in /admin/settings for an
    immediate ad-hoc run.

    Disabled by setting `hedge_proxies.regression_enabled = False` — the
    operator-triggered button keeps working independently.
    """
    from backend.api.database import async_session
    from backend.api.models import HedgeProxy
    from backend.api.routes.hedge_proxies import _compute_regression
    from backend.shared.helpers.settings import get_bool, get_int
    from sqlalchemy import select as sql_select

    async def _run_once():
        if not get_bool("hedge_proxies.regression_enabled", True):
            logger.info("Background: hedge-proxy regression disabled")
            return
        max_age = get_int("hedge_proxies.regression_max_age_days", 7)
        window  = get_int("hedge_proxies.regression_window_days", 60)
        try:
            from backend.brokers.registry import get_market_data_broker
            broker = get_market_data_broker()
        except Exception as exc:
            logger.warning(f"hedge-proxy regression: no broker available: {exc}")
            return

        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age)
        try:
            async with async_session() as s:
                rows = (await s.execute(
                    sql_select(HedgeProxy).where(HedgeProxy.is_active.is_(True))
                )).scalars().all()
        except Exception as exc:
            logger.error(f"hedge-proxy regression: load failed: {exc}")
            return

        ran = 0
        skipped = 0
        failed = 0
        # Collect (row_id, patch_dict) from broker calls first, then
        # write all updates in ONE session.  Each broker call is an
        # asyncio.to_thread blocking operation followed by asyncio.sleep
        # for rate-pacing (1 s per row × Kite 3 req/s budget).  Holding
        # a pooled DB connection open across those sleeps wastes a pool
        # slot for no benefit; batch-writing avoids the per-row session
        # churn while keeping broker work fully paced.
        _pending_writes: list[tuple[int, dict]] = []  # (row.id, patch)
        for row in rows:
            # Skip rows that regressed within the freshness window —
            # daily firing should still hit a row's slot exactly once
            # per max_age window.
            if row.regression_at and row.regression_at >= cutoff:
                skipped += 1
                continue
            try:
                beta, r2, n, sigma_t, sigma_p = await asyncio.to_thread(
                    _compute_regression, broker, row.proxy_symbol, row.target_root, window,
                )
            except Exception as exc:
                # Sprint D — record the failure on the row so the UI
                # can flag it. Still stamps `regression_at` to enforce
                # the freshness gate; operator can clear by editing
                # the pair or hitting /compute manually.
                logger.warning(
                    f"hedge-proxy regression: {row.proxy_symbol}→{row.target_root} failed: {exc}"
                )
                _pending_writes.append((row.id, {
                    "regression_at": datetime.now(timezone.utc),
                    "regression_error": f"broker error: {str(exc)[:200]}",
                }))
                failed += 1
                await asyncio.sleep(1.0)
                continue
            if beta is None:
                # Resolution failure or not enough overlapping bars.
                # Stamp `regression_at` anyway so we don't retry the
                # same broken pair on every run — operator should
                # delete the row or fix the symbol.
                _pending_writes.append((row.id, {
                    "regression_at": datetime.now(timezone.utc),
                    "regression_error": f"too few overlapping bars (n={n}, need ≥ 15)",
                }))
                failed += 1
                await asyncio.sleep(1.0)
                continue
            _st = f"{sigma_t:.3f}" if sigma_t is not None else "—"
            logger.info(
                f"hedge-proxy regression: {row.proxy_symbol}→{row.target_root} "
                f"β={beta:.4f} R²={r2:.3f} σ_t={_st} n={n}"
            )
            _pending_writes.append((row.id, {
                "beta": float(beta),
                "correlation": float(r2 if r2 is not None else 1.0),
                "target_sigma": float(sigma_t) if sigma_t is not None else None,
                "proxy_sigma":  float(sigma_p) if sigma_p is not None else None,
                "regression_at": datetime.now(timezone.utc),
                "regression_error": None,
            }))
            ran += 1
            # Pace per-row work to stay within Kite's 3 req/s historical
            # budget (each row burns 2 historical_data calls).
            await asyncio.sleep(1.0)

        # Single write session — apply all collected patches in one commit.
        if _pending_writes:
            try:
                async with async_session() as s:
                    for _row_id, _patch in _pending_writes:
                        db_row = await s.get(HedgeProxy, _row_id)
                        if db_row:
                            for _k, _v in _patch.items():
                                setattr(db_row, _k, _v)
                    await s.commit()
            except Exception as exc:
                logger.warning(f"hedge-proxy regression: batch write-back failed: {exc}")

        logger.info(
            f"hedge-proxy regression: cycle complete — "
            f"ran={ran} skipped={skipped} failed={failed} of {len(rows)}"
        )

    await asyncio.sleep(120)  # let startup + broker rebuild settle
    await _run_once()

    while True:
        # Daily at 02:30 IST — markets closed, sparkline warm done at
        # 00:30, mcp_audit cleanup at 03:15 leaves a quiet slot.
        now = timestamp_indian()
        next_run = now.replace(hour=2, minute=30, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(f"Background: hedge-proxy regression sleeping {sleep_s/3600:.1f}h until 02:30 IST")
        await asyncio.sleep(sleep_s)
        await _run_once()
