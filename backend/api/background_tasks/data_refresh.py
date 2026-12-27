"""data_refresh: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
import time as _time
from backend.api.cache import peek as _cache_peek_chain
from backend.api.persistence.instruments_warm_policy import warm_fresh as _instruments_warm_fresh
from datetime import date, datetime, timedelta, time as dtime, timezone
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.api.background_tasks.pnl_sync import (
    _pnl_sync_resume_after_restart,
    _spawn_daily_pnl_sync,
)
from backend.api.background_tasks._common import _run, logger

async def _task_instruments() -> None:
    """Warm the Kite instrument cache once at startup and daily at 08:00 IST."""
    from backend.api.routes.instruments import _fetch_instruments, CHAIN_EXCHANGES as _CHAIN_EXCH
    from backend.api.cache import _store
    import time as _time

    from backend.api.persistence import instruments_file_cache as _ifc

    def _install(result):
        _store["instruments"] = (_time.monotonic() + 86400, result)

    async def _warm():
        try:
            result = await _run(_fetch_instruments)
            _install(result)
            await _run(_ifc.save, result)  # GAP-53: survive a restart
            logger.info(f"Background: instruments cache warmed ({result.count} rows)")
            _ifc.install_chain(_store, result, _CHAIN_EXCH, logger)
        except Exception as e:
            logger.error(f"Background: instruments warm failed: {e}")

    # 120 s delay: _task_sparkline_warm's _qt_broker_token_map download (6 exchanges)
    # must finish first; overlapping the two downloads is a double-NFO-peak OOM
    # (2026-07-25, expiry day, 300K+ NFO rows).
    # GAP-53: a dump persisted for today is reused on restart (instruments_file_cache).
    _persisted = await _run(_ifc.load_today)
    if _persisted is not None:
        _install(_persisted)
        _ifc.install_chain(_store, _persisted, _CHAIN_EXCH, logger)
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
    """05:30 IST wake-up (``holiday_refresh_time``) for the daily P&L sync only; the
    calendar, content and status report of that hour belong to the market cycle's
    ``0530-all-start`` stage, which writes the marker read here.

    At boot: the day's marker missing after 05:30 -> spawn the sync; otherwise
    re-spawn it only when today's cycle never finished.
    """
    from backend.shared.helpers.market_times import holiday_refresh_time

    now = timestamp_indian()
    at = holiday_refresh_time()
    target = dtime(at.hour, at.minute)
    if _hr_needs_catchup(now, await _hr_marker_date(), target):
        _spawn_daily_pnl_sync()
    else:
        try:
            await _pnl_sync_resume_after_restart(now, await _hr_marker_date(), target)
        except Exception as e:
            logger.warning(f"[PNL-SYNC] resume-after-restart check failed: {e}")

    while True:
        now = timestamp_indian()
        at = holiday_refresh_time()
        nxt = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        logger.info(f"Background: next P&L sync wake-up {nxt.strftime('%H:%M')} IST")
        await asyncio.sleep((nxt - now).total_seconds())
        _spawn_daily_pnl_sync()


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
