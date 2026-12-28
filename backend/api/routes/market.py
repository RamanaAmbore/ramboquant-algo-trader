"""Market update endpoint — AI-generated report; DB cache; no YAML fallback.

Also exposes /api/market/status — holiday-aware open/closed state per
exchange. Frontend `marketHours.js` polls this so the popup that fires
on RefreshButton click ("Both NSE and MCX are currently closed") works
on Indian-market holidays where weekday+time alone would say "open".
"""

import asyncio

import msgspec
from litestar import Controller, get, post
from litestar.exceptions import HTTPException
from backend.api.helpers.http_errors import internal_http_error

from backend.api.auth_guard import admin_guard
from backend.api.cache import get_or_fetch
from backend.api.schemas import MarketOutlookResponse, MarketResponse
from backend.shared.helpers import genai_api
from backend.shared.helpers.market_digest import digest_figures_status
from backend.shared.helpers.date_time_utils import (
    _segment_is_open,
    timestamp_display,
    timestamp_indian,
)
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import config as app_config, get_cycle_date, is_enabled, is_prod_branch


class MarketStatusResponse(msgspec.Struct):
    """Holiday-aware market-session state for the two Indian segments.

    Fields:
      nse_open    — True iff NSE/BSE equity + derivatives are in session.
      mcx_open    — True iff MCX commodity is in session.
      any_open    — convenience: nse_open OR mcx_open.
      is_holiday  — True iff today is an NSE-recognised holiday (covers
                    Republic Day, Diwali, etc. where weekday+time alone
                    would falsely report "open").
      checked_at  — IST timestamp the status was computed; lets the
                    frontend invalidate its cache at session-boundary
                    transitions.
    """
    nse_open: bool
    mcx_open: bool
    any_open: bool
    is_holiday: bool
    checked_at: str
    # Additive 2026-12-16: CDS/BCD currency derivatives (09:00-17:00 IST).
    cds_open: bool = False
    nfo_open: bool = False
    sessions: "dict | None" = None   # GAP-79: today's resolved window per segment
logger = get_logger(__name__)

# Flow: in-process cache → DB row (<24h old) → Gemini. Never YAML.
_TTL = 86400  # 24 hours


_UNAVAILABLE = "Market report is temporarily unavailable. Please try again shortly."


def fetch_fresh(backup_context: "str | None" = None) -> MarketResponse | None:
    """Call Gemini for a fresh market update. None if Gemini returned empty/failed.

    `get_cycle_date(hours=0, mins=0)` — a midnight IST cutoff, not the
    function's 8am default. The proactive daily refresh now runs from a
    05:30 IST wake-up (2026-09 scheduling redesign); with the old 8am
    default a report generated at 05:30 would mislabel itself as
    YESTERDAY's cycle (`now < today_cutoff` at 05:30 < 08:00), even
    though it represents the session about to open."""
    if backup_context:
        content = genai_api.get_market_update(strict=True, backup_context=backup_context)
    else:
        content = genai_api.get_market_update(strict=True)
    if content is None:
        return None
    return MarketResponse(
        content=content,
        cycle_date=str(get_cycle_date(hours=0, mins=0)),
        refreshed_at=timestamp_display(),
        generated_by="ai",
    )


#: IST hour at which the daily content cycle (market update + outlook,
#: 05:30-08:00 IST) is considered finished. Before it, a missing "today"
#: report is `pending`, not `stale`. Shared by the market-update and outlook
#: status computations so the two windows can never drift apart.
_CONTENT_WINDOW_END_HOUR = 8


def _content_window_open(now) -> bool:
    return now.hour < _CONTENT_WINDOW_END_HOUR


def compute_market_status(resp: MarketResponse, now=None) -> MarketResponse:
    """Set `status`/`age_days` from `cycle_date` vs today's IST date. Pure, never
    cached. "ok" = today's cycle (but "stale" for a digest whose index figures
    are a session or more old, #49), "pending" = before 08:00 IST, "stale" =
    older than today's cycle. The unavailable placeholder = never generated."""
    from datetime import date as _date

    now = now or timestamp_indian()
    today = now.date()
    last = None
    if resp.content != _UNAVAILABLE:
        try:
            last = _date.fromisoformat(resp.cycle_date)
        except Exception:
            last = None
    window_open = _content_window_open(now)
    if last is None:
        return msgspec.structs.replace(
            resp, status="pending" if window_open else "stale", age_days=None)
    behind = (today - last).days
    if behind <= 0:
        st, age = digest_figures_status(resp.content, resp.generated_by, today) or ("ok", 0)
        return msgspec.structs.replace(resp, status=st, age_days=age)
    if behind - (1 if window_open else 0) <= 0:
        return msgspec.structs.replace(resp, status="pending", age_days=behind)
    return msgspec.structs.replace(resp, status="stale", age_days=behind)


async def _db_or_gemini() -> MarketResponse:
    """Serve the DB row regardless of its age (see `_load_market_from_db`
    docstring); fall through to a live, blocking Gemini call ONLY when
    literally no row exists at all (first-ever boot, empty DB)."""
    from backend.api.background import _load_market_from_db, _save_market_to_db

    cached = await _load_market_from_db()
    if cached:
        return cached

    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, fetch_fresh)
    if result is None:
        return MarketResponse(
            content=_UNAVAILABLE,
            cycle_date=str(get_cycle_date(hours=0, mins=0)),
            refreshed_at=timestamp_display(),
        )
    await _save_market_to_db(result)
    return result


async def _dev_final_fallback() -> MarketResponse:
    """Dev's last resort when the loopback proxy to prod has no
    last-known-good payload yet (e.g. a fresh dev boot racing a prod
    outage) — serves dev's own historical `market_report` DB row if one
    exists (whatever content dev itself generated before the 2026-09
    shared-generation migration, however stale), and NEVER calls Gemini
    (dev must never generate). Falls through to the same static
    `_UNAVAILABLE` string `_db_or_gemini` uses for its own cold-boot case
    only when even that DB row doesn't exist.

    Always marks `stale=True, source="snapshot-fallback"` — this branch is
    only reached when the live proxy to prod has already failed AND no
    frozen proxy copy exists either, so whatever is served here is by
    definition not live."""
    from backend.api.background import _load_market_from_db

    cached = await _load_market_from_db()
    if cached:
        return compute_market_status(
            msgspec.structs.replace(cached, stale=True, source="snapshot-fallback"))
    return compute_market_status(MarketResponse(
        content=_UNAVAILABLE,
        cycle_date=str(get_cycle_date(hours=0, mins=0)),
        refreshed_at=timestamp_display(),
        stale=True,
        source="snapshot-fallback",
    ))


async def _dev_market_content() -> MarketResponse:
    """Dev-only: proxy-read prod's already-generated market report over
    loopback. See `backend.api.helpers.dev_content_proxy` for the
    short-TTL + freeze-to-last-good design."""
    from backend.api.helpers.dev_content_proxy import (
        ProdProxyUnavailable,
        fetch_from_prod,
    )

    try:
        return await fetch_from_prod(
            "/api/market", MarketResponse, persist="market",
            is_valid=lambda m: bool(m.content) and m.content != _UNAVAILABLE,
        )
    except ProdProxyUnavailable:
        return await _dev_final_fallback()


_OUTLOOK_UNAVAILABLE = (
    "Market outlook has not been generated yet — check back after today's "
    "05:30–08:00 IST content-refresh window."
)


def compute_outlook_status(resp: MarketOutlookResponse, now=None) -> MarketOutlookResponse:
    """Return `resp` with `status`/`unavailable_days` set from its
    `cycle_date` vs today's IST date. Pure, never cached (the 24h response
    cache would otherwise freeze the status). The not-yet-generated
    placeholder counts as "never generated"."""
    from datetime import date as _date

    now = now or timestamp_indian()
    today = now.date()
    last = None
    if resp.content != _OUTLOOK_UNAVAILABLE:
        try:
            last = _date.fromisoformat(resp.cycle_date)
        except Exception:
            last = None
    window_open = _content_window_open(now)  # today's 05:30-08:00 IST cycle may still run
    if last is None:
        return msgspec.structs.replace(
            resp, status="pending" if window_open else "unavailable", unavailable_days=None)
    behind = (today - last).days
    missed = behind - (1 if window_open else 0)
    if behind <= 0:
        return msgspec.structs.replace(resp, status="ok", unavailable_days=None)
    if missed <= 0:
        return msgspec.structs.replace(resp, status="pending", unavailable_days=None)
    return msgspec.structs.replace(resp, status="unavailable", unavailable_days=missed)


async def _db_only_outlook() -> MarketOutlookResponse:
    """DB-read-only — deliberately NO live-Gemini fallback branch (unlike
    `_db_or_gemini`). The outlook is generated ONLY from inside
    `background._perform_outlook_refresh_once` (the daily content-refresh
    cycle); a live request must never trigger a real Gemini call for this
    content. On a cold/missing row, returns a clear 'not yet generated'
    placeholder rather than erroring."""
    from backend.api.background import _load_outlook_from_db

    cached = await _load_outlook_from_db()
    if cached:
        return cached
    return MarketOutlookResponse(
        content=_OUTLOOK_UNAVAILABLE,
        cycle_date=str(get_cycle_date(hours=0, mins=0)),
        refreshed_at=timestamp_display(),
    )


async def _dev_outlook_final_fallback() -> MarketOutlookResponse:
    """Dev's last resort when the loopback proxy to prod has no
    last-known-good payload yet — mirrors `_dev_final_fallback`. Serves
    dev's own `market_outlook` DB row if one exists, however stale, and
    NEVER calls Gemini. Always marks `stale=True, source="snapshot-fallback"`."""
    from backend.api.background import _load_outlook_from_db

    cached = await _load_outlook_from_db()
    if cached:
        return msgspec.structs.replace(cached, stale=True, source="snapshot-fallback")
    return MarketOutlookResponse(
        content=_OUTLOOK_UNAVAILABLE,
        cycle_date=str(get_cycle_date(hours=0, mins=0)),
        refreshed_at=timestamp_display(),
        stale=True,
        source="snapshot-fallback",
    )


async def _dev_outlook_content() -> MarketOutlookResponse:
    """Dev-only: proxy-read prod's already-generated outlook over
    loopback. See `backend.api.helpers.dev_content_proxy` for the
    short-TTL + freeze-to-last-good design — same generic `fetch_from_prod`
    helper `_dev_market_content`/`_dev_news_content` already use."""
    from backend.api.helpers.dev_content_proxy import (
        ProdProxyUnavailable,
        fetch_from_prod,
    )

    try:
        return await fetch_from_prod(
            "/api/market/outlook", MarketOutlookResponse, persist="outlook",
            is_valid=lambda m: bool(m.content) and m.content != _OUTLOOK_UNAVAILABLE,
        )
    except ProdProxyUnavailable:
        return await _dev_outlook_final_fallback()


async def _compute_market_status() -> MarketStatusResponse:
    """Probe the configured market_segments for current open state. Holiday-
    aware via the shared fetch_holidays cache (per (exchange, today's date),
    so a single fetch per day across the whole process). Weekends + holidays
    return False without hitting the broker."""
    from backend.brokers.broker_apis import fetch_holidays
    from backend.api.helpers.market_status_sessions import today_session_windows
    now = timestamp_indian()
    segments = app_config.get("market_segments", {}) or {}

    # equity (NSE/BSE/derivatives) — 09:15-15:30 default
    eq = segments.get("equity", {}) or {}
    # commodity (MCX) — 09:00-23:30 default
    co = segments.get("commodity", {}) or {}

    try:
        nse_holidays = await asyncio.to_thread(fetch_holidays, eq.get("holiday_exchange", "NSE"))
    except Exception:
        nse_holidays = set()
    try:
        mcx_holidays = await asyncio.to_thread(fetch_holidays, co.get("holiday_exchange", "MCX"))
    except Exception:
        mcx_holidays = set()

    # 2026-10-20 fix (Defect 2 unification) — route through _segment_is_open
    # (the same canonical helper is_any_segment_open() already uses) so
    # sessions=/evening_open_on_holidays= are threaded correctly. The
    # legacy direct is_market_open() call here never passed either kwarg,
    # so /market/status's mcx_open disagreed with MarketLifecycle's own
    # verdict during an MCX evening session on an equity holiday.
    # _segment_is_open does its own (separately cached) fetch_holidays —
    # the nse_holidays/mcx_holidays fetched above are kept only for the
    # is_holiday field below.
    nse_open = await asyncio.to_thread(_segment_is_open, eq, now)
    mcx_open = await asyncio.to_thread(_segment_is_open, co, now)
    is_holiday = (now.date() in nse_holidays) or (now.date() in mcx_holidays)

    cds_cfg = app_config.get("currency_hours", None)
    cds_open = False
    if cds_cfg:
        try:
            cds_open = bool(await asyncio.to_thread(_segment_is_open, cds_cfg, now))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"market status: cds_open failed ({e}); falling back to nse_open")
            cds_open = bool(nse_open)
    else:
        cds_open = bool(nse_open)

    fo_cfg = app_config.get("derivatives_hours", None)  # #140
    nfo_open = (bool(await asyncio.to_thread(_segment_is_open, fo_cfg, now))
                if fo_cfg else bool(nse_open))

    return MarketStatusResponse(
        nse_open=bool(nse_open),
        mcx_open=bool(mcx_open),
        any_open=bool(nse_open or nfo_open or mcx_open or cds_open),
        is_holiday=bool(is_holiday),
        checked_at=timestamp_display(),
        cds_open=cds_open,
        nfo_open=nfo_open,
        sessions=await today_session_windows(now),
    )


async def _run_market_dry_run() -> MarketResponse:
    """B7 preview logic, factored out of the route handler so it's
    directly unit-testable without a Litestar Controller instance.

    Runs the CURRENT (possibly not-yet-merged) Gemini prompt through
    `fetch_fresh()` exactly ONCE and returns the generated text directly
    — does NOT write to the `market_report` DB table, does NOT call
    `cache.put`/`invalidate` for the "market" key, and does NOT go
    through `_perform_market_refresh_once` (the only function that
    persists). This is how the operator previews a reworked prompt (e.g.
    B7) before requesting `/dprod`: with shared generation, prod-as-
    sole-generator otherwise means dev could never produce a
    fresh-prompt sample before merge, and dev-as-generator would leak
    unreviewed output onto prod's live public page.

    Requires the `genai` capability enabled for THIS environment
    (`notifications.genai_enabled` DB override, or `cap_in_dev.genai` in
    backend_config.yaml — dev defaults this to False to avoid burning
    Gemini quota on an idle dev box). Raises a clear 400 — not an opaque
    502 — when that precondition isn't met, since a dev operator
    previewing B7 needs to know to flip the setting, not just that
    "Gemini returned nothing"."""
    if not is_enabled('genai'):
        raise HTTPException(
            status_code=400,
            detail=(
                "GenAI capability is disabled for this environment — enable "
                "notifications.genai_enabled (or cap_in_dev.genai) before "
                "running a dry-run preview."
            ),
        )
    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, fetch_fresh)
    if result is None:
        raise HTTPException(status_code=502, detail="Gemini returned no content for dry-run")
    return result


class MarketController(Controller):
    path = "/api/market"

    @get("/")
    async def get_market(self) -> MarketResponse:
        try:
            if is_prod_branch():
                # status/age_days are per-request (never frozen by the 24h cache).
                return compute_market_status(
                    await get_or_fetch("market", _db_or_gemini, ttl_seconds=_TTL))
            # Dev: proxy-read prod's already-generated content over
            # loopback instead of ever calling Gemini locally. Short TTL
            # (not prod's 24h _TTL) — see dev_content_proxy.TTL_SECONDS.
            # Prod's status/age_days/generated_by pass through unchanged.
            from backend.api.helpers.dev_content_proxy import TTL_SECONDS as _DEV_TTL
            return await get_or_fetch("market_dev_proxy", _dev_market_content, ttl_seconds=_DEV_TTL)
        except Exception as e:
            logger.error(f"Market API error: {e}")
            raise internal_http_error(e, context="market")

    @post("/dry-run", guards=[admin_guard])
    async def dry_run_market(self) -> MarketResponse:
        """Admin-only B7 preview — see `_run_market_dry_run` for the full
        design/rationale."""
        return await _run_market_dry_run()

    @get("/outlook")
    async def get_market_outlook(self) -> MarketOutlookResponse:
        """DB-read-only — never calls Gemini from a live request. See
        `_db_only_outlook` (prod) / `_dev_outlook_content` (dev) and
        `background._perform_outlook_refresh_once` (the sole generator)."""
        try:
            if is_prod_branch():
                resp = await get_or_fetch("market_outlook", _db_only_outlook, ttl_seconds=_TTL)
            else:
                from backend.api.helpers.dev_content_proxy import TTL_SECONDS as _DEV_TTL
                resp = await get_or_fetch(
                    "market_outlook_dev_proxy", _dev_outlook_content, ttl_seconds=_DEV_TTL
                )
            return compute_outlook_status(resp)
        except Exception as e:
            logger.error(f"Market outlook API error: {e}")
            raise internal_http_error(e, context="market")

    @get("/status")
    async def get_market_status(self) -> MarketStatusResponse:
        """Holiday-aware open/closed state. 60s in-process cache —
        the holiday calendar is already cached by fetch_holidays,
        but the session-window check itself is sub-ms so caching
        anything more isn't useful. Unauthenticated; no sensitive
        data and every page may consult it."""
        return await get_or_fetch("market_status", _compute_market_status, ttl_seconds=60)


# ── Admin: manual market refresh (2026-12-16) ───────────────────────────
_ADMIN_REFRESH_MIN_INTERVAL_S = 600
_ADMIN_REFRESH_MARKER_KEY = "task_markers.market_admin_refresh_last_at"
_ADMIN_REFRESH_LOCK: "asyncio.Lock | None" = None


class AdminMarketRefreshResponse(msgspec.Struct):
    outcome: str            # "ai" | "digest" | "none"
    status: str
    age_days: int | None = None
    generated_by: str | None = None
    backup_failure: str | None = None   # #51: class of the last backup-provider failure


async def run_admin_market_refresh() -> AdminMarketRefreshResponse:
    """One provider-chain + digest attempt, ignoring the daily quota-block
    marker, at most once per 10 minutes. Prod only (dev never generates).
    Raises 403 (dev), 409 (already running), 429 (rate-limited)."""
    from datetime import datetime, timedelta, timezone
    from backend.api import background as bg
    from backend.shared.helpers.settings import get_string, set_string

    global _ADMIN_REFRESH_LOCK
    if not is_prod_branch():
        raise HTTPException(status_code=403,
                            detail="Market refresh is prod-only: dev never generates content.")
    if _ADMIN_REFRESH_LOCK is None:
        _ADMIN_REFRESH_LOCK = asyncio.Lock()
    if _ADMIN_REFRESH_LOCK.locked():
        raise HTTPException(status_code=409, detail="A market refresh is already running.")
    async with _ADMIN_REFRESH_LOCK:
        now = datetime.now(timezone.utc)
        last_raw = get_string(_ADMIN_REFRESH_MARKER_KEY, "")
        try:
            last = datetime.fromisoformat(last_raw) if last_raw else None
        except ValueError:
            last = None
        if last is not None and now - last < timedelta(seconds=_ADMIN_REFRESH_MIN_INTERVAL_S):
            wait = int((_ADMIN_REFRESH_MIN_INTERVAL_S - (now - last).total_seconds()) + 1)
            raise HTTPException(status_code=429,
                                detail=f"Market refresh was run recently; retry in {wait}s.")
        # Stamp BEFORE running so a failing attempt is rate-limited too.
        await set_string(_ADMIN_REFRESH_MARKER_KEY, now.isoformat(),
                         category="task_markers",
                         description="UTC time of the last admin-triggered market refresh (10-min rate limit).")
        outcome = await bg.run_admin_market_refresh_attempt()
    cached = await bg._load_market_from_db()
    if cached is None:
        return AdminMarketRefreshResponse(outcome=outcome, status="stale")
    st = compute_market_status(cached)
    return AdminMarketRefreshResponse(outcome=outcome, status=st.status, age_days=st.age_days,
        generated_by=st.generated_by, backup_failure=genai_api.last_backup_failure())


class MarketAdminController(Controller):
    path = "/api/admin/market"
    guards = [admin_guard]

    @post("/refresh")
    async def refresh_market(self) -> AdminMarketRefreshResponse:
        """Run one AI-chain + digest attempt now (admin; rate-limited to
        once per 10 min; prod only). The AuditMiddleware logs the POST."""
        return await run_admin_market_refresh()
