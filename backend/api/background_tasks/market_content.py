"""market_content: split out of backend/api/background.py (zero behaviour change; the facade re-exports every name)."""

import asyncio
from datetime import date
from backend.api.algo.market_cycle_mode import cycle_owns
from backend.shared.helpers.date_time_utils import timestamp_indian, timestamp_display
from backend.shared.helpers.utils import get_cycle_date
from backend.api.background_tasks._common import _run, logger
from backend.api.background_tasks.claude_market import claude_gate_active, gate_sleep


# ---------------------------------------------------------------------------
# Background tasks
# ---------------------------------------------------------------------------

async def _load_market_from_db():
    """Return MarketResponse if a DB row exists at all, else None.

    2026-09 scheduling fix: this function is called by BOTH the live
    request path (`market._db_or_gemini`) and the background startup
    hydration path (`_task_market`) — it must serve whatever row exists
    REGARDLESS OF AGE. A calendar-day-aware "is this stale" check belongs
    ONLY in `_market_needs_refresh_today()` (background/startup-catchup
    path). Putting an age gate here (the pre-fix behaviour: None once the
    row turned 24h old) meant every cold-cache click between IST midnight
    and whenever the proactive refresh actually completed fell through to
    a live, BLOCKING Gemini call from `_db_or_gemini` — reproducing the
    exact multi-second page-load delay this scheduling redesign exists to
    eliminate, just shifted to a different time window. None is returned
    ONLY when literally no row exists at all (first-ever boot, empty DB)
    — `_db_or_gemini` falls through to a live inline Gemini call in that
    one case, by design.

    The `refreshed_at` field is derived FROM `generated_at` (the Postgres
    timestamp of when the content was actually written to the DB), not
    from the persisted `refreshed_at` string. Both values come from the
    same write moment originally, but tying the rendered stamp to the
    SQL column makes it unambiguous: the timestamp the operator sees
    is exactly when this content was last updated, even if a future
    code path (e.g. a background re-formatter) updates the string field
    independently."""
    from backend.api.database import async_session
    from backend.api.models import MarketReport
    from backend.api.schemas import MarketResponse
    from backend.shared.helpers.date_time_utils import format_dual_tz

    try:
        async with async_session() as s:
            row = await s.get(MarketReport, 1)
        if not row:
            return None
        return MarketResponse(
            content=row.content,
            cycle_date=row.cycle_date,
            refreshed_at=format_dual_tz(row.generated_at),
            generated_by=getattr(row, "generated_by", None),
        )
    except Exception as e:
        logger.error(f"Background: market DB load failed: {e}")
        return None


async def _market_needs_refresh_today() -> bool:
    """True when no MarketReport row exists yet, or its `generated_at`
    (converted to an IST calendar date) isn't today.

    Used ONLY by the background scheduled/startup-catchup path
    (`_daily_content_refresh_cycle` / `_task_market`'s startup check) —
    never by the live request path. See `_load_market_from_db` docstring
    for why the two checks must stay separate."""
    from backend.api.database import async_session
    from backend.api.models import MarketReport
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

    try:
        async with async_session() as s:
            row = await s.get(MarketReport, 1)
        if not row:
            return True
        return row.generated_at.astimezone(INDIAN_TIMEZONE).date() != timestamp_indian().date()
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] market freshness check failed (assume stale): {e}")
        return True


async def _save_market_to_db(resp) -> bool:
    """Upsert id=1 row with the latest market report.

    The async engine is bound to the main event loop. When this runs on
    another loop, hand the write to the main loop and await it here.
    """
    import asyncio
    from backend.api.persistence import write_queue
    main = write_queue.get_main_loop()
    if main is not None and main.is_running() and asyncio.get_running_loop() is not main:
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(_save_market_row(resp), main))
    return await _save_market_row(resp)


async def _save_market_row(resp) -> bool:
    """Upsert the id=1 row. Returns True when persisted, False on failure
    (the failure is logged, never raised)."""
    from datetime import datetime, timezone
    from backend.api.database import async_session
    from backend.api.models import MarketReport

    try:
        async with async_session() as s:
            row = await s.get(MarketReport, 1)
            now_utc = datetime.now(timezone.utc)
            if row:
                row.content = resp.content
                row.cycle_date = resp.cycle_date
                row.refreshed_at = resp.refreshed_at
                row.generated_at = now_utc
                row.generated_by = getattr(resp, "generated_by", None)
            else:
                s.add(MarketReport(
                    id=1, content=resp.content, cycle_date=resp.cycle_date,
                    refreshed_at=resp.refreshed_at, generated_at=now_utc,
                    generated_by=getattr(resp, "generated_by", None),
                ))
            await s.commit()
        from backend.api.helpers.market_history import write_market_history
        await write_market_history("report", resp)  # best-effort dated history; never raises
        logger.info("Background: market report saved to DB")
        return True
    except Exception as e:
        logger.error(f"Background: market DB save failed: {e}")
        return False


async def _market_row_today_info() -> "tuple[bool, str | None]":
    """(generated_today_ist, generated_by) for the market_report row.
    (False, None) when no row / on error. A legacy NULL generated_by is
    reported as 'ai' (every pre-2026-12-16 row was AI)."""
    from backend.api.database import async_session
    from backend.api.models import MarketReport
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

    try:
        async with async_session() as s:
            row = await s.get(MarketReport, 1)
        if not row:
            return False, None
        today = row.generated_at.astimezone(INDIAN_TIMEZONE).date() == timestamp_indian().date()
        return today, (getattr(row, "generated_by", None) or "ai")
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] market row info read failed: {e}")
        return False, None


# (symbol, exchange, display name) — index bars read from the DB-backed
# ohlcv_daily store (db_only: never a broker call).
_DIGEST_INDICES = (
    ("NIFTY 50", "NSE", "NIFTY 50"),
    ("NIFTY BANK", "NSE", "BANK NIFTY"),
    ("SENSEX", "BSE", "SENSEX"),
    ("INDIA VIX", "NSE", "INDIA VIX"),
)


async def _digest_one_index(sym: str, exch: str, name: str) -> "dict | None":
    """Last close + day change from the last two stored daily bars. None
    (item omitted) on any failure or when no bar exists."""
    from datetime import timedelta
    from backend.api.persistence.ohlcv_store import get_or_fetch_daily
    try:
        today = timestamp_indian().date()
        bars = await get_or_fetch_daily(sym, exch, today - timedelta(days=14), today, db_only=True)
        bars = [b for b in (bars or []) if b.get("close")]
        if not bars:
            return None
        last = bars[-1]
        chg = None
        if len(bars) >= 2 and bars[-2]["close"]:
            chg = (last["close"] / bars[-2]["close"] - 1.0) * 100.0
        return {"name": name, "last": float(last["close"]),
                "change_pct": chg, "as_of": last.get("date")}
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] digest: index {name} unavailable ({type(e).__name__})")
        return None


async def _digest_movers() -> "list[dict]":
    """Latest stored movers snapshot (DB read; symbols + percentages only)."""
    import json as _json
    try:
        from backend.api.routes.watchlist import _load_latest_movers_snapshot
        row = await _load_latest_movers_snapshot()
        if row is None:
            return []
        payload = row.payload_json
        rows = _json.loads(payload) if isinstance(payload, (str, bytes)) else payload
        return [{"tradingsymbol": r.get("tradingsymbol"), "change_pct": r.get("change_pct"),
                 "last_price": r.get("last_price")} for r in (rows or []) if isinstance(r, dict)]
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] digest: movers unavailable ({type(e).__name__})")
        return []


async def _digest_headlines() -> "list[dict]":
    try:
        from backend.api.routes.news import _build_news_response_from_db
        news = await _build_news_response_from_db()
        return [{"title": it.title, "source": it.source} for it in news.items[:8]]
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] digest: headlines unavailable ({type(e).__name__})")
        return []


async def _market_digest_inputs() -> dict:
    """Gather digest inputs from DB-backed sources only (no broker call).
    Each item degrades independently."""
    idx = await asyncio.gather(*[_digest_one_index(*t) for t in _DIGEST_INDICES])
    from backend.shared.helpers.utils import config as _cfg
    return {
        "indices": [i for i in idx if i],
        "movers": await _digest_movers(),
        "headlines": await _digest_headlines(),
        "macros": (_cfg.get("macros") or {}),
    }


async def _market_backup_context() -> "str | None":
    """Portfolio-free verified-data block for the backup AI provider, or
    None when the backup is not configured / nothing verified is available."""
    from backend.shared.helpers import genai_api
    from backend.shared.helpers.market_digest import render_backup_data_context
    if genai_api.backup_provider_config() is None:
        return None
    try:
        inputs = await _market_digest_inputs()
        ctx = render_backup_data_context(
            indices=inputs["indices"], headlines=inputs["headlines"])
        return ctx or None
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] backup context failed ({type(e).__name__})")
        return None


async def _publish_market_digest() -> bool:
    """Build and publish the deterministic non-AI digest into the market
    row (generated_by='digest'). Returns True when published. Never
    overwrites AI content generated today; never publishes an empty digest."""
    from backend.api import cache as _cache_mod
    from backend.api.schemas import MarketResponse
    from backend.shared.helpers.market_digest import has_substance, render_market_digest

    try:
        today_row, by = await _market_row_today_info()
        if today_row and by != "digest":
            logger.info("[DAILY-CONTENT] digest skipped - today's AI market report exists")
            return False
        inputs = await _market_digest_inputs()
        today = timestamp_indian().date()
        if not has_substance(today=today, **inputs):
            logger.warning("[DAILY-CONTENT] digest skipped - no source produced any data")
            return False
        resp = MarketResponse(
            content=render_market_digest(today=today, **inputs),
            cycle_date=str(get_cycle_date(hours=0, mins=0)),
            refreshed_at=timestamp_display(),
            generated_by="digest",
        )
        _cache_mod.put("market", resp, ttl_seconds=86400)
        saved = await _save_market_to_db(resp)
        if saved is False:
            return False
        logger.warning("[DAILY-CONTENT] AI market report unavailable - published auto-generated digest")
        try:
            from backend.api.routes.ws import broadcast
            import json
            broadcast(json.dumps({"event": "market_updated", "refreshed_at": timestamp_display()}))
        except Exception as e:
            logger.error(f"[DAILY-CONTENT] digest WS broadcast failed: {e}")
        return True
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] digest publish failed: {type(e).__name__}: {e}")
        return False


async def run_admin_market_refresh_attempt() -> str:
    """Admin-triggered: one AI-chain attempt (ignores the daily quota-block
    marker), then the digest if AI failed and today has no AI report.
    Returns 'ai' | 'digest' | 'none'. Rate limiting lives in the route."""
    if await _perform_market_refresh_once():
        return "ai"
    await _daily_content_note_quota_failure()
    if await _publish_market_digest():
        return "digest"
    return "none"


async def _task_market(state: dict) -> None:
    """
    Startup only: hydrate the in-process cache from whatever MarketReport
    DB row exists (a stale row beats a live Gemini call on first visit), then
    kick the shared daily content-refresh cycle in case today's report
    is missing (`_spawn_daily_content_refresh` — a no-op if that cycle
    is already running, e.g. this startup races the 05:30 wake-up).

    Startup: inside 05:30-08:00 IST spawn the cycle; outside it (#48) run ONE
    catch-up attempt when today has no AI market/outlook row (prod only).

    IMPORTANT — this coroutine returns almost immediately (hydrate +
    spawn, no loop). It MUST be scheduled as a plain one-shot
    `asyncio.create_task`, NOT `_supervised` (which would re-invoke a
    quickly-returning coroutine in a tight loop). Own try/except below.
    """
    from backend.api.cache import _store
    import time as _time

    try:
        cached = await _load_market_from_db()
        if cached:
            _store["market"] = (_time.monotonic() + 86400, cached)
            logger.info(f"Background: market cache hydrated from DB (cycle {cached.cycle_date})")
        else:
            logger.info("Background: no market report in DB yet (first-ever boot)")
        if await cycle_owns("day_start"):
            return
        if _startup_spawn_window_open(timestamp_indian()):
            _spawn_daily_content_refresh()
        else:
            from backend.api.background_tasks.market_startup_catchup import spawn_startup_catchup
            spawn_startup_catchup()  # #48: one AI attempt if today has none (prod only)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error(f"Background: market startup task failed: {e}")


# ═════════════════════════════════════════════════════════════════════════
#  Shared daily content-refresh cycle (2026-09) — market + news
# ═════════════════════════════════════════════════════════════════════════
#
# Legacy owner (mode off). ONE shared trigger: the 05:30 IST `_task_holiday_refresh`
# (and its restart catch-up), plus `_task_market` startup ONLY inside the
# 05:30-08:00 window. `_DAILY_CONTENT_TASK` guards against a second
# concurrent cycle (Gemini quota; news accumulate must never overlap).
# Fire-and-forget (create_task, not `_supervised`, which would loop forever);
# the body has its own try/except so a crash is logged, not silent.

_DAILY_CONTENT_TASK: "asyncio.Task | None" = None
_CONTENT_START = (5, 30)   # IST (hour, minute): earliest a cycle may start
_CONTENT_END_HOUR = 8      # retry loop hard-stops here


def _startup_spawn_window_open(now) -> bool:
    return _CONTENT_START <= (now.hour, now.minute) and now.hour < _CONTENT_END_HOUR


def _daily_content_generation_enabled() -> bool:
    """True on prod (main branch) only.

    2026-09: prod is the SOLE generator for market/news content — the
    Gemini market-summary call and the news RSS accumulate (and, as of
    2026-12, the Gemini market-outlook call) are public, non-account-specific,
    and identical between environments, so
    running them independently on both dev and prod (both waking on the
    same 05:30 IST trigger) doubled Gemini quota usage and duplicate RSS
    egress for no operator benefit. Dev's `/api/market` and `/api/news`
    routes instead proxy-read prod's already-generated content over
    loopback (`backend/api/helpers/dev_content_proxy.py`).

    Reuses the same `deploy_branch` config signal `_task_deploy_sync_check()`
    reads (and `is_prod_branch()` already exposes) — deliberately not a new
    flag. Pure function, no subprocess/DB access, safe to call every tick."""
    from backend.shared.helpers.utils import is_prod_branch
    return is_prod_branch()


def _spawn_daily_content_refresh() -> None:
    """Fire-and-forget spawn of `_daily_content_refresh_cycle`, guarded
    against double-spawn."""
    global _DAILY_CONTENT_TASK
    if _DAILY_CONTENT_TASK is not None and not _DAILY_CONTENT_TASK.done():
        logger.info("[DAILY-CONTENT] refresh already in flight — skip spawn")
        return

    async def _guarded() -> None:
        try:
            await _daily_content_refresh_cycle()
        except Exception as e:
            logger.error(f"[DAILY-CONTENT] cycle crashed: {e}")

    _DAILY_CONTENT_TASK = asyncio.create_task(_guarded())


async def _perform_market_refresh_once() -> bool:
    """One market-refresh attempt: Gemini fetch (offloaded to executor) +
    cache prime + best-effort DB persist. Returns True on success, False
    to signal the caller should retry.

    2026-09 audit fix: `_save_market_to_db` swallows every exception
    internally and never signals failure to its caller (defensive — a
    transient DB hiccup during a background save must not crash this
    cycle). Pre-fix, this function called `cache.invalidate("market")`
    after the (unchecked) DB save, so a DB write failure silently
    discarded the freshly-generated Gemini content: invalidate just
    clears the key, and the NEXT request's `_db_or_gemini` would then
    read the OLD (unsaved) DB row instead of the content just paid for
    with a real Gemini call. Fix: prime the cache DIRECTLY with the
    fresh result — `cache.put`, not `cache.invalidate` — BEFORE the DB
    save, so this process serves the fresh content regardless of
    whether persistence succeeds. `_save_market_to_db` still runs
    (best-effort persistence for other processes / the next restart);
    its own failure is logged but no longer discards anything."""
    from backend.api.routes.market import fetch_fresh
    from backend.api import cache as _cache_mod

    try:
        backup_ctx = await _market_backup_context()
        if backup_ctx:
            import functools
            result = await _run(functools.partial(fetch_fresh, backup_context=backup_ctx))
        else:
            result = await _run(fetch_fresh)
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] market fetch raised: {e}")
        return False
    if result is None:
        logger.warning("[DAILY-CONTENT] market: Gemini returned empty — will retry")
        return False

    _cache_mod.put("market", result, ttl_seconds=86400)
    try:
        # _save_market_to_db already swallows every exception internally
        # in production — this outer catch is pure defense-in-depth so a
        # pathological failure here can never turn "the cache is already
        # correctly primed" into an incorrectly-signalled retry.
        await _save_market_to_db(result)
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] market DB save raised unexpectedly: {e}")

    logger.info(f"[DAILY-CONTENT] market refreshed for cycle {get_cycle_date(hours=0, mins=0)}")
    try:
        from backend.api.routes.ws import broadcast
        import json
        broadcast(json.dumps({"event": "market_updated", "refreshed_at": timestamp_display()}))
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] market WS broadcast failed: {e}")
    return True


async def _perform_news_refresh_once() -> bool:
    """Thin wrapper around news.py's `_perform_news_daily_refresh_once` —
    kept here so `_daily_content_refresh_cycle` only imports from
    background module scope, matching `_perform_market_refresh_once`'s
    shape. Name kept as "refresh" (not renamed) — it never truncated,
    it's news.py's own inner function that was renamed off "reset"."""
    from backend.api.routes.news import _perform_news_daily_refresh_once
    return await _perform_news_daily_refresh_once()


async def _outlook_needs_refresh_today() -> bool:
    """True when no MarketOutlook row exists yet, or its `generated_at`
    (converted to an IST calendar date) isn't today. Same shape as
    `_market_needs_refresh_today` — background-path-only check."""
    from backend.api.database import async_session
    from backend.api.models import MarketOutlook
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

    try:
        async with async_session() as s:
            row = await s.get(MarketOutlook, 1)
        if not row:
            return True
        return row.generated_at.astimezone(INDIAN_TIMEZONE).date() != timestamp_indian().date()
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] outlook freshness check failed (assume stale): {e}")
        return True


async def _load_outlook_from_db():
    """Return MarketOutlookResponse if a DB row exists at all, else None.

    Mirrors `_load_market_from_db` — serves whatever row exists REGARDLESS
    OF AGE (the live `/api/market/outlook` route; freshness is solely the
    background cycle's job via `_outlook_needs_refresh_today`)."""
    from backend.api.database import async_session
    from backend.api.models import MarketOutlook
    from backend.api.schemas import MarketOutlookResponse
    from backend.shared.helpers.date_time_utils import format_dual_tz

    try:
        async with async_session() as s:
            row = await s.get(MarketOutlook, 1)
        if not row:
            return None
        return MarketOutlookResponse(
            content=row.content,
            cycle_date=row.cycle_date,
            refreshed_at=format_dual_tz(row.generated_at),
        )
    except Exception as e:
        logger.error(f"Background: outlook DB load failed: {e}")
        return None


async def _save_outlook_to_db(resp) -> None:
    """Upsert id=1 row with the latest market outlook. Same cross-loop
    hand-off shape as `_save_market_to_db` — see its docstring."""
    import asyncio as _asyncio
    from backend.api.persistence import write_queue
    main = write_queue.get_main_loop()
    if main is not None and main.is_running() and _asyncio.get_running_loop() is not main:
        await _asyncio.wrap_future(_asyncio.run_coroutine_threadsafe(_save_outlook_row(resp), main))
        return
    await _save_outlook_row(resp)


async def _save_outlook_row(resp) -> None:
    from datetime import datetime, timezone
    from backend.api.database import async_session
    from backend.api.models import MarketOutlook

    try:
        async with async_session() as s:
            row = await s.get(MarketOutlook, 1)
            now_utc = datetime.now(timezone.utc)
            if row:
                row.content = resp.content
                row.cycle_date = resp.cycle_date
                row.refreshed_at = resp.refreshed_at
                row.generated_at = now_utc
            else:
                s.add(MarketOutlook(
                    id=1, content=resp.content, cycle_date=resp.cycle_date,
                    refreshed_at=resp.refreshed_at, generated_at=now_utc,
                ))
            await s.commit()
        from backend.api.helpers.market_history import write_market_history
        await write_market_history("outlook", resp)  # best-effort dated history; never raises
        logger.info("Background: market outlook saved to DB")
    except Exception as e:
        logger.error(f"Background: outlook DB save failed: {e}")


async def _todays_market_report_content() -> "str | None":
    """Direct DB read of TODAY's MarketReport content only — used solely
    as the input to the outlook prompt. Distinct from `_load_market_from_db`
    (which serves the live route regardless of age): the outlook must only
    ever be generated from today's market report, never a stale one, since
    `_save_market_to_db` swallows save failures and the DB row could
    legitimately still be yesterday's. Returns None when no row exists, or
    the row isn't from today."""
    from backend.api.database import async_session
    from backend.api.models import MarketReport
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

    try:
        async with async_session() as s:
            row = await s.get(MarketReport, 1)
        if not row:
            return None
        if row.generated_at.astimezone(INDIAN_TIMEZONE).date() != timestamp_indian().date():
            return None
        return row.content
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] outlook: market report read failed: {e}")
        return None


async def _perform_outlook_refresh_once() -> bool:
    """One outlook-refresh attempt — Gemini fetch (offloaded to executor)
    + cache prime + best-effort DB persist, same shape as
    `_perform_market_refresh_once`. Consumes today's already-generated
    MarketReport content and recent news headlines as prompt inputs, so
    callers must only invoke this once both have succeeded for today (see
    `_attempt_outlook_refresh_if_ready`). Returns True on success, False
    to signal the caller should retry."""
    from backend.shared.helpers import genai_api
    from backend.api.routes.news import _build_news_response_from_db
    from backend.api.schemas import MarketOutlookResponse
    from backend.api import cache as _cache_mod

    market_content = await _todays_market_report_content()
    if market_content is None:
        logger.warning("[DAILY-CONTENT] outlook: today's market report not ready — will retry")
        return False

    try:
        news_resp = await _build_news_response_from_db()
        headlines = [it.title for it in news_resp.items[:50]]
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] outlook: news read failed ({e}) — proceeding with none")
        headlines = []

    try:
        content = await _run(genai_api.get_market_outlook, market_content, headlines, await _market_backup_context())
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] outlook fetch raised: {e}")
        return False
    if content is None:
        logger.warning("[DAILY-CONTENT] outlook: Gemini returned empty — will retry")
        from backend.api.background_tasks.market_backup_alert import maybe_alert_backup_failure
        await maybe_alert_backup_failure()
        return False

    result = MarketOutlookResponse(
        content=content,
        cycle_date=str(get_cycle_date(hours=0, mins=0)),
        refreshed_at=timestamp_display(),
    )
    _cache_mod.put("market_outlook", result, ttl_seconds=86400)
    try:
        # _save_outlook_to_db already swallows every exception internally
        # (mirrors _save_market_to_db) — this outer catch is pure
        # defense-in-depth, matching _perform_market_refresh_once's shape.
        await _save_outlook_to_db(result)
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] outlook DB save raised unexpectedly: {e}")

    logger.info(f"[DAILY-CONTENT] outlook refreshed for cycle {get_cycle_date(hours=0, mins=0)}")
    return True


async def _attempt_outlook_refresh_if_ready(market_done: bool, news_done: bool) -> bool:
    """Returns True once the outlook already exists for today, OR once it
    was just successfully generated this pass. Generation is attempted
    only after BOTH market and news have succeeded this day, since the
    outlook prompt consumes their content as input — if either isn't done
    yet, this simply reports whatever `_outlook_needs_refresh_today` says
    (never attempts, never silently marks itself done)."""
    outlook_done = not await _outlook_needs_refresh_today()
    if outlook_done or not (market_done and news_done):
        return outlook_done
    return await _perform_outlook_refresh_once()


_GIVEUP_MARKER_KEY = "task_markers.daily_content_giveup_alert_date"


_QUOTA_BLOCK_MARKER_KEY = "task_markers.daily_content_quota_block_date"


def _daily_content_quota_blocked_today() -> bool:
    """True when a Gemini quota-exhausted (429) failure already ended
    today's generation attempts. DB-backed marker so a restart/deploy never
    re-fires the Gemini call the same IST day; next IST day tries again."""
    from backend.shared.helpers.settings import get_string
    return get_string(_QUOTA_BLOCK_MARKER_KEY, "") == timestamp_indian().date().isoformat()


async def _daily_content_note_quota_failure() -> bool:
    """After a failed Gemini attempt: if it was quota exhaustion, persist
    today's block marker. Returns True when blocked."""
    from backend.shared.helpers import genai_api
    from backend.shared.helpers.settings import set_string
    from backend.api.background_tasks.market_backup_alert import maybe_alert_backup_failure
    await maybe_alert_backup_failure()
    if genai_api.last_genai_failure() != "quota_exhausted":
        return False
    try:
        await set_string(
            _QUOTA_BLOCK_MARKER_KEY, timestamp_indian().date().isoformat(),
            category="task_markers",
            description="IST date Gemini returned quota-exhausted (429) for the daily content cycle. No further Gemini attempts that IST day.",
        )
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] quota-block marker write failed: {e}")
    logger.warning("[DAILY-CONTENT] Gemini quota exhausted - no further attempts today")
    return True


from backend.shared.helpers.genai_errors import _FALLBACK_CAUSE_TEXT, _GENAI_CAUSE_TEXT  # noqa: E402


async def _daily_content_last_success_dates() -> "tuple[date | None, date | None]":
    """(market_report_date, market_outlook_date) - IST calendar date of the
    last successful generation, None when never generated / on error."""
    from backend.api.database import async_session
    from backend.api.models import MarketOutlook, MarketReport
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

    out: "list[date | None]" = []
    try:
        async with async_session() as s:
            for model in (MarketReport, MarketOutlook):
                row = await s.get(model, 1)
                out.append(
                    row.generated_at.astimezone(INDIAN_TIMEZONE).date()
                    if row and row.generated_at else None
                )
    except Exception as e:
        logger.warning(f"[DAILY-CONTENT] last-success lookup failed: {e}")
        return None, None
    return out[0], out[1]


def _build_daily_content_giveup_message(
    market_done: bool, news_done: bool, outlook_done: bool, today: date,
    market_last: "date | None", outlook_last: "date | None", cause: "str | None",
    market_digest: bool = False, fallback_cause: "str | None" = None,
) -> "tuple[str, int | None]":
    """(message, consecutive_failed_days). Failed days = today minus the
    oldest last-success date among the failed generated components
    (None if one never succeeded)."""
    failed = [n for n, ok in (("market", market_done), ("news", news_done),
                              ("outlook", outlook_done)) if not ok]
    lasts = []
    if not market_done and not market_digest:
        # A digest row's generated_at is today but is not an AI success, so
        # the failed-days count falls back to the outlook's last AI date.
        lasts.append(market_last)
    if not outlook_done:
        lasts.append(outlook_last)
    days: "int | None" = None
    if lasts and all(d is not None for d in lasts):
        days = (today - min(lasts)).days
    parts = [f"Daily content refresh gave up for today: {', '.join(failed)} not generated today."]
    if days is not None:
        parts.append(f"Consecutive failed days: {days}.")
    elif lasts:
        parts.append("A failed item has never been generated successfully.")
    if cause:
        parts.append(_GENAI_CAUSE_TEXT.get(cause, _GENAI_CAUSE_TEXT["other"]) + ".")
    if cause and fallback_cause in _FALLBACK_CAUSE_TEXT:
        parts.append(_FALLBACK_CAUSE_TEXT[fallback_cause] + ".")
    if not market_done and not outlook_done:
        parts.append("Outlook waits for market and news, so it was not attempted.")
    if market_digest:
        parts.append(
            "Only the auto-generated market snapshot (no AI summary) was published today."
        )
    parts.append("The public Market and Outlook pages are serving stale or placeholder content.")
    return " ".join(parts), days


async def _daily_content_giveup_alert(
    market_done: bool, news_done: bool, outlook_done: bool,
    market_digest: bool = False,
) -> bool:
    """Emit ONE actionable alert per IST day when the cycle gives up.
    Log-then-dispatch (never a direct sender); deduped across restarts by a
    DB task marker. Returns True when an alert was emitted."""
    from backend.shared.helpers import genai_api
    from backend.shared.helpers.settings import get_string, set_string

    today = timestamp_indian().date()
    if get_string(_GIVEUP_MARKER_KEY, "") == today.isoformat():
        return False
    market_last, outlook_last = await _daily_content_last_success_dates()
    cause = genai_api.last_genai_failure()
    msg, days = _build_daily_content_giveup_message(
        market_done, news_done, outlook_done, today, market_last, outlook_last, cause,
        market_digest=market_digest,
        fallback_cause=genai_api.last_genai_fallback_failure())
    msg = f"{msg} {genai_api._d.backup_cause_sentence()}".strip()
    try:
        await set_string(
            _GIVEUP_MARKER_KEY, today.isoformat(), category="task_markers",
            description="IST date the daily content-refresh give-up alert last fired. Restart-safety marker: at most one alert per IST day.",
        )
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] give-up marker write failed (alerting anyway): {e}")
    logger.critical(
        "[DAILY-CONTENT] %s", msg,
        extra={
            "tags": ["content", "alert"],
            "alert_event": "daily_content_giveup",
            "title": "Daily content refresh failed",
            "body": msg,
            "source_type": "process",
            "source_name": "Daily content refresh",
            "action_required": True,
            "genai_error_class": cause,
            "failed_days": days,
        },
    )
    return True


async def _daily_content_refresh_cycle() -> None:
    """Retry-every-30-min loop, hard stop at 08:00 IST — attempts whatever
    (market / news / outlook) hasn't succeeded yet each pass. Runs every
    calendar day, no trading-day gate (same shape as
    `_task_holiday_refresh`'s own retry loop). The news retention purge
    (2-year rolling window) also runs once per pass, unconditionally —
    it's a cheap marker check once the current year's purge has already
    run, and gating it behind the market/news/outlook give-up logic would
    mean it never runs at all on a day where everything else is already
    fresh at pass 1.

    2026-09: no-ops entirely on dev — see `_daily_content_generation_enabled`.
    Dev serves market/news/outlook via the loopback proxy to prod instead
    of ever calling Gemini or truncating its own news table. Safe to spawn
    repeatedly (every 05:30 wake-up, every `_task_market` startup) since
    each call just returns immediately."""
    if not _daily_content_generation_enabled():
        logger.info(
            "[DAILY-CONTENT] dev environment (deploy_branch != main) — "
            "generation skipped; market/news/outlook are served via "
            "loopback proxy from prod instead (see dev_content_proxy.py)"
        )
        return

    _n = timestamp_indian()
    if (_n.hour, _n.minute) < _CONTENT_START:
        logger.info("[DAILY-CONTENT] before 05:30 IST — cycle not started")
        return

    while True:
        quota_blocked = _daily_content_quota_blocked_today()
        market_done, quota_blocked = await _dc_market_step(quota_blocked)
        digest_only = await _dc_market_digest_only(market_done)
        news_done = await _dc_news_step()

        # The outlook needs a real AI market report: a digest-only day must
        # not feed digest text into an "AI analysis". (Documented gate.)
        ai_market_done = market_done and not digest_only
        outlook_done = await _attempt_outlook_refresh_if_ready(
            ai_market_done and not quota_blocked, news_done)
        if not outlook_done and ai_market_done and news_done and not quota_blocked:
            quota_blocked = await _daily_content_note_quota_failure()

        await _dc_retention_purge_step()

        if market_done and news_done and outlook_done:
            logger.info("[DAILY-CONTENT] cycle complete for today")
            return

        if quota_blocked or timestamp_indian().hour >= 8:
            await _dc_giveup(quota_blocked, market_done, news_done,
                             outlook_done, digest_only)
            return
        await gate_sleep(quota_blocked)


async def _dc_market_step(quota_blocked: bool) -> tuple[bool, bool]:
    """Market step of one cycle pass -> (market_done, quota_blocked)."""
    market_done = not await _market_needs_refresh_today()
    give_up_now = quota_blocked or timestamp_indian().hour >= 8
    # A digest row dated today is not a finished AI report (#31): before the
    # give-up point it must not suppress the AI attempts or the outlook.
    if market_done and not give_up_now and await _dc_market_digest_only(True):
        market_done = False
    if not market_done and not quota_blocked and not await claude_gate_active():
        market_done = await _perform_market_refresh_once()
        if not market_done:
            quota_blocked = await _daily_content_note_quota_failure()
    # Give-up point (quota-blocked, or past the 08:00 IST window): publish
    # the deterministic digest so the page never silently serves an
    # old report. NEVER earlier - a digest row makes today "done" and
    # would end the AI retries of a transient failure.
    give_up_now = quota_blocked or timestamp_indian().hour >= 8
    if not market_done and give_up_now:
        market_done = await _publish_market_digest()
    return market_done, quota_blocked


async def _dc_market_digest_only(market_done: bool) -> bool:
    """True when today's market row is the deterministic digest."""
    if not market_done:
        return False
    _, by = await _market_row_today_info()
    return by == "digest"


async def _dc_news_step() -> bool:
    from backend.api.routes.news import _news_needs_reset_today
    news_done = not await _news_needs_reset_today()
    if not news_done:
        news_done = await _perform_news_refresh_once()
    return news_done


async def _dc_retention_purge_step() -> None:
    try:
        from backend.api.routes.news import _perform_news_retention_purge_once
        await _perform_news_retention_purge_once()
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] news retention purge step failed: {e}")


async def _dc_giveup(quota_blocked: bool, market_done: bool, news_done: bool,
                     outlook_done: bool, digest_only: bool) -> None:
    logger.warning(
        f"[DAILY-CONTENT] give-up ({'quota exhausted' if quota_blocked else 'after 08:00 IST'}) — "
        f"market_done={market_done} news_done={news_done} "
        f"outlook_done={outlook_done} digest_only={digest_only}"
    )
    try:
        await _daily_content_giveup_alert(
            market_done and not digest_only, news_done, outlook_done,
            **({"market_digest": True} if digest_only else {}))
    except Exception as e:
        logger.error(f"[DAILY-CONTENT] give-up alert failed: {e}")


async def _task_news_keepwarm() -> None:
    """Recurring intraday keep-warm — re-primes the plain "news" cache
    key every 5 minutes so a visitor's request almost never hits a cold
    RSS fetch (which can take several seconds across the configured feeds).

    Scoped to the plain "news" key ONLY — never "news_scored" (that
    variant calls Gemini per-headline for sentiment tagging; the public
    /market page's fetchNews() never requests `sentiment=true`, so
    warming it would burn free-tier Gemini quota for a variant nobody
    asks for).

    5 minutes (not 10, not 60) is deliberate: the plain RSS-only path
    calls zero Gemini, so there is no AI-quota concern justifying a
    longer interval, and 5 minutes keeps the residual cold-cache window
    tight relative to the news route's own 60s in-process cache TTL.
    The cache.put TTL here (360s) is intentionally longer than the
    5-minute interval so a slightly-delayed warm cycle never lets the
    primed entry expire before the next one runs.

    Independent of `_daily_content_refresh_cycle` — this is its own
    supervised interval loop; the "one shared clock" rule applies only
    to the once-daily 05:30 wake-up, not this recurring keep-warm.

    2026-09: on dev, each iteration is a no-op (see
    `_daily_content_generation_enabled` / `_news_keepwarm_once`) — dev's
    "news" cache key is instead served by `NewsController`'s own loopback
    proxy to prod, which primes its own short-TTL cache on demand."""
    while True:
        try:
            await _news_keepwarm_once()
        except Exception as e:
            logger.error(f"[NEWS-KEEPWARM] failed: {e}")
        await asyncio.sleep(5 * 60)


async def _news_keepwarm_once() -> None:
    """One keep-warm iteration's body, factored out of `_task_news_keepwarm`'s
    while-loop so it's directly unit-testable (no sleep/loop to work around).

    No-ops on dev — see `_daily_content_generation_enabled`."""
    if not _daily_content_generation_enabled():
        logger.debug(
            "[NEWS-KEEPWARM] dev environment — skip (served via loopback "
            "proxy from prod instead)"
        )
        return

    from backend.api.routes.news import _fetch_and_accumulate
    from backend.api import cache as _cache_mod

    fresh = await _fetch_and_accumulate()
    # Never prime the cache with an empty result — _fetch_and_accumulate
    # returns items=[] on a DB read failure (e.g. a transient race against
    # _perform_news_daily_refresh_once's purge+insert), and priming that for
    # 360s would freeze the news feed BLANK for six minutes — the exact
    # "silently collapse to empty" failure CLAUDE.md's staleness-freeze
    # rule forbids. An empty fetch simply skips this cycle; the previous
    # good cache entry (or the route's own TTL) keeps serving until the
    # NEXT keep-warm cycle succeeds.
    if fresh.items:
        _cache_mod.put("news", fresh, ttl_seconds=360)
