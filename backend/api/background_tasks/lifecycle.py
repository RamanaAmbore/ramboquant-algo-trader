"""lifecycle: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.api.background_tasks._common import logger


async def _task_market_lifecycle() -> None:
    """Poll the MarketLifecycle singleton every 30s.

    Detects per-exchange open/close transitions (and the `close_settled`
    follow-up at close + `settled_offset_min`, default 15 min) and fires registered handlers.
    The handlers themselves live in
    `backend/api/algo/market_lifecycle_handlers.py`; this task is just
    the heartbeat that drives `market_lifecycle.poll()`.

    Exception-safe: a transient poll failure logs + retries on the
    next 30s tick. The lifecycle's internal state holds across the
    error so a one-off broker probe glitch does not turn a real
    transition into a missed event.
    """
    from backend.api.algo.market_lifecycle import market_lifecycle
    from backend.api.helpers import exchange_clock
    from backend.api.algo.market_lifecycle_handlers import register_default_handlers

    # Wire default handlers once at task start so the singleton is ready
    # for the very first poll. Idempotent.
    register_default_handlers()

    # Brief startup settle — give the broker singleton a chance to
    # rebuild from DB so the first poll's `fetch_holidays` calls hit a
    # warm cache instead of forcing a cold KiteHTTP fetch.
    await asyncio.sleep(8)

    while True:
        try:
            await exchange_clock.refresh()  # #142: schedule edits within one TTL
            result = await market_lifecycle.poll()
            events = result.get("events", [])
            if events:
                summary = ", ".join(
                    f"{e['exchange']}:{e['event_type']}({e['handlers_run']}/{e['handlers_failed']}f)"
                    for e in events
                )
                logger.info(f"Background: market_lifecycle fired — {summary}")
        except Exception as e:
            logger.warning(f"Background: market_lifecycle poll failed: {e}")
        await asyncio.sleep(30)


async def _task_closed_hours_refresh() -> None:
    """Bust broker and API caches every 30 min while all market segments are closed.

    Invalidates the 30s broker raw cache (positions/holdings/margins) and the
    API-side TTL cache (positions/holdings) so the next inbound request
    gets fresh data rather than a stale memoised response. The ``funds``
    cache entry is deliberately NOT invalidated: funds has no DB snapshot, so
    the stale entry (served via ``peek_stale``) is the only frozen source on a
    weekend/holiday; popping it blanked the Funds page and understated NAV.

    Intentionally does NOT call snapshot_daily_book().  Closed-hours snapshot
    writes caused Saturday refresh rows to become the latest_batch in
    _positions_snapshot(), which made (Saturday LTP − Friday LTP) = 0 and
    collapsed NavStrip P1 to zero.  Settlement writes belong to the lifecycle
    close handlers and the market cycle's snapshot tasks.

    Complements the market cycle's snapshot tasks (at each close + 15 min, exchange_schedule snapshot time).
    When any segment opens the iteration is skipped; the live
    ``_task_performance`` poller resumes its 5-min cadence.
    """
    from backend.shared.helpers.date_time_utils import is_any_segment_open
    from backend.api.cache import invalidate
    from backend.brokers.broker_apis import _raw_cache_invalidate

    logger.info("Background: closed-hours refresh loop started")

    # Startup settle — let the daily-snapshot startup pass fire first so
    # we don't duplicate the immediate post-boot write.
    await asyncio.sleep(120)

    while True:
        try:
            now_ist = timestamp_indian()
            if not await asyncio.to_thread(is_any_segment_open, now_ist):
                # Bust the 30s broker raw cache and API-side TTL cache so
                # routes serve fresh data on the next inbound request.
                # snapshot_daily_book() is intentionally NOT called here —
                # writing closed-hours snapshots caused Saturday refresh rows
                # to appear as the latest_batch in _positions_snapshot(), which
                # set (Saturday LTP − Friday LTP) = 0 for NavStrip P1.
                # Settlement writes belong to the close handlers and snapshot tasks.
                try:
                    _raw_cache_invalidate("positions")
                    _raw_cache_invalidate("holdings")
                    _raw_cache_invalidate("margins")
                except Exception as _ce:
                    logger.debug(f"Background: closed-hours cache invalidate warning: {_ce}")

                invalidate("positions")
                invalidate("holdings")
                # funds entry intentionally kept — see docstring.
                logger.info(f"Background: closed-hours cache bust at {now_ist.isoformat()}")
        except asyncio.CancelledError:
            logger.info("Background: closed-hours refresh loop exiting (cancelled)")
            raise
        except Exception as e:
            logger.warning(f"Background: _task_closed_hours_refresh iteration failed: {e}")

        await asyncio.sleep(30 * 60)
