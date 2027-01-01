"""Daily holiday-calendar refresh: the body of the `calendar_refresh` market-cycle
task (stage `0530-all-start`, `market_cycle_start.py`).

The legacy 05:30 wake-up body. The framework supplies the 30-minute retry: a retry
re-fetches only the pending exchanges, and the special-sessions warm, market-status
prime, token refresh and done marker run once, after the last round (all refreshed, or
the 08:00 IST give-up). The marker is written only when every exchange refreshed.
"""
import asyncio
from datetime import date

from backend.shared.env_flags import conn_service_enabled
from backend.api.helpers import exchange_clock
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.api.background_tasks.market_status import _resolve_market_status_today
from backend.api.background_tasks._common import _run_content, logger
from backend.api.background_tasks.data_refresh import _hr_marker_date, _hr_mark_done  # noqa: F401
from backend.shared.helpers.utils import config as _cfg

_MARKER_KEY = "task_markers.holiday_refresh_date"


def _exchanges_to_refresh() -> list[str]:
    """De-dup list of `holiday_exchange` values across configured segments."""
    segs = _cfg.get("market_segments", {}) or {}
    seen: list[str] = []
    for _name, seg in segs.items():
        exch = (seg or {}).get("holiday_exchange", "NSE").upper().strip()
        if exch and exch not in seen:
            seen.append(exch)
    seen = seen or ["NSE"]
    # #145: the currency lifecycle reads holidays under "CDS", a feed of its own.
    if _cfg.get("currency_hours", None) and "CDS" not in seen:
        seen.append("CDS")
    return seen


async def _refresh_once(exch: str) -> tuple[bool, int]:
    """Fetch → upsert for one exchange. Returns (success, count).

    A `success=False` return signals the caller to retry on the
    every-30-min schedule.
    """
    from backend.brokers.broker_apis import (
        _fetch_holidays_from_nse, _upsert_market_holidays_coro, _mirror_to_holidays_store,
    )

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


def _refresh_tokens() -> None:
    """Best-effort proactive token refresh, all broker types (no-op under the conn service).
    Blocking broker logins: the caller runs it off the event loop."""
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


# This process's refresh of one day: the exchanges still pending and their outcomes.
_RUN: dict = {}


async def calendar_refresh_pass(day: date) -> dict:
    """One round of the legacy wake-up body; returns the per-exchange outcomes. Before
    08:00 IST a round that leaves exchanges pending raises, so the framework retries only
    those; the cache warm, status prime, token refresh and marker run once, after the
    last round."""
    if _RUN.get("day") != day:
        _RUN.clear()
        _RUN.update(day=day, pending=None, outcomes={})
    outcomes: dict = _RUN["outcomes"]
    try:
        if _RUN["pending"] is None:
            await exchange_clock.load_today_open_time()
            logger.info("Background: 05:30 IST — NSE session open time loaded: %s",
                        exchange_clock.get_nse_open_time())
            _RUN["pending"] = set(_exchanges_to_refresh())
        pending = _RUN["pending"]
        for exch in list(pending):
            ok, n = await _refresh_once(exch)
            outcomes[exch] = (ok, n)
            if ok:
                pending.discard(exch)
    except Exception as e:
        logger.error(f"Background: holiday refresh crashed: {e}")
        outcomes = {}   # as legacy: a crash never marks the day done
    else:
        if pending:
            # Retry gate — 08:00 IST hard stop.
            if timestamp_indian().hour < 8:
                raise RuntimeError(f"holiday refresh still pending: {sorted(pending)}")
            logger.warning(f"[HOLIDAY-REFRESH] give-up after 08:00 IST — still "
                           f"pending: {sorted(pending)}")
        logger.info(f"Background: holiday refresh complete — {outcomes}")
    _RUN.clear()
    try:
        from backend.brokers.broker_apis import warm_special_sessions_cache
        await warm_special_sessions_cache()
    except Exception as e:
        logger.warning(f"Background: warm_special_sessions_cache failed: {e}")
    try:
        await _resolve_market_status_today(force=True)
    except Exception as e:
        logger.warning(f"Background: market-status cache pre-warm failed: {e}")
    await _run_content(_refresh_tokens)     # a hung login keeps only its own thread
    from backend.api.background_tasks.holiday_refresh_util import refresh_complete
    if refresh_complete(outcomes):  # GAP-36: a give-up is retried, not marked done
        await _hr_mark_done(day)
    return outcomes
