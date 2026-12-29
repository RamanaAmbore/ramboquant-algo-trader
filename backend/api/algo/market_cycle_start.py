"""Tasks of stage "0530-all-start" (every day, at the daily holiday-refresh time):
`calendar_refresh`, the daily market content tasks and `market_status_report`.

All bodies call the existing functions of `background_tasks.market_content` /
`holiday_calendar` / `session_cycle`. Content is prod only. `content_digest` runs only
at the give-up point (quota-blocked or past the session reset).

Restart rule (legacy startup catch-up): a restart outside 05:30-08:00 IST ignores the
day's Gemini quota-block marker; a restart inside it honours the marker."""
import asyncio
from datetime import date, datetime, timedelta

from backend.api.algo.market_cycle_stages import CYCLE, start
from backend.api.algo.market_cycle_types import (
    EVERY_DAY, ALWAYS, NEVER_REPEAT, LATE_ONCE, Ctx, FinalFailure, NotApplicableNow, offset)
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.settings_registry import (
    USES_CALENDAR_REFRESH, USES_CONTENT_DIGEST, USES_CONTENT_MARKET, USES_CONTENT_NEWS,
    USES_CONTENT_OUTLOOK, USES_MARKET_STATUS)

_QUOTA = "Gemini quota blocked today"
_MARK_TRIES, _MARK_TIMEOUT_S, _MARK_PAUSE_S = 3, 10.0, 2.0
# one content attempt: well past a slow AI call with its retries and backup provider (#143)
_CONTENT_LIMIT_S = 900
# NSE feed reads, the status prime and one broker login per account (#160)
_CALENDAR_LIMIT_S = 900
# the legacy loops made a last pass at ~08:00, so the window closes after it
_LAST_PASS = offset(CYCLE.at(lambda: _mt.SESSION_RESET), lambda: 30)


async def marker_fresh(key: str) -> "str | None":
    """One setting read straight from the DB (never the per-process cache). Raises on
    a DB error: an unreadable marker must block, not look unset."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import Setting
    async with async_session() as s:
        return (await s.execute(select(Setting.value).where(Setting.key == key))).scalar_one_or_none()


async def marker_date(key: str) -> "date | None":
    raw = await marker_fresh(key)
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _mc():
    from backend.api.background_tasks import market_content as mc
    return mc


def _msr():
    from backend.api.background_tasks import session_cycle
    return session_cycle


async def _market_done(d: date) -> bool:
    """A current AI report (a digest row is not done). Unreadable counts as stale."""
    mc = _mc()
    return (not await mc._market_needs_refresh_today()
            and not await mc._dc_market_digest_only(True))


async def _news_done() -> bool:
    from backend.api.routes.news import _news_needs_reset_today
    return not await _news_needs_reset_today()


async def _outlook_done(d: date) -> bool:
    return not await _mc()._outlook_needs_refresh_today()


async def _digest_done(d: date) -> bool:
    """Given up AND a market row of today is published, or all content is in. A failed
    digest publish leaves it open: the body retries, the alert is not repeated."""
    got = await marker_date(CYCLE.marker("content_giveup"))
    if got is not None and got >= d and not await _mc()._market_needs_refresh_today():
        return True
    return await _market_done(d) and await _news_done() and await _outlook_done(d)


async def _calendar_done(d: date) -> bool:
    got = await marker_date(CYCLE.marker("calendar_refresh"))
    return got is not None and got >= d


async def _status_report_done(d: date) -> bool:
    got = await marker_date(CYCLE.marker("market_status_report"))
    return got is not None and got >= d


def _startup_catchup(ctx: Ctx) -> bool:
    """A restart outside 05:30-08:00 IST: the legacy startup catch-up."""
    return (ctx.boot or ctx.resumed) and not _mc()._startup_spawn_window_open(ctx.now)


def _quota_blocked(ctx: Ctx) -> bool:
    """Today's quota block; only the startup catch-up ignores it."""
    return _mc()._daily_content_quota_blocked_today() and not _startup_catchup(ctx)


# past the content windows: the give-up of a normal day has run by then
_COVER_GRACE = timedelta(minutes=45)
_CUT = ("interrupted", "orphaned")       # a cut attempt is not a finished one


async def _giveup_sent(d: date) -> bool:
    """The content give-up alert of `d` is out (marker, or this process logged it)."""
    sent = _mc()._GIVEUP_SENT.get("date")
    if sent and date.fromisoformat(sent) >= d:
        return True
    got = await marker_date(CYCLE.marker("content_giveup"))
    return got is not None and got >= d


async def _digest_covered(row, rows: dict, now: datetime) -> bool:
    """`content_digest` failed: silent only when the give-up alert is already out."""
    return await _giveup_sent(row.cycle_date)


async def _content_covered(row, rows: dict, now: datetime) -> "bool | None":
    """A failed content task belongs to the give-up alert of `content_digest`: one alert.
    None while the digest may still raise it. False (the engine alerts) once the digest
    finished an attempt without it, or has not run by the grace deadline."""
    digest = rows.get((row.cycle_date, "content_digest"))
    try:
        if await _giveup_sent(row.cycle_date) or (digest is not None and digest.status == "done"):
            return True              # done: given up and published, or all content is in
    except Exception:
        digest = None                # unreadable: never "covered", alert at the deadline
    failed_at = row.updated_at or now
    tried = (digest is not None and digest.last_finished_at is not None
             and digest.last_finished_at > failed_at
             and not (digest.last_error or "").startswith(_CUT))
    if tried or (digest is not None and digest.status == "not_applicable"):
        return False
    return False if now >= max(failed_at, _LAST_PASS(row.cycle_date)) + _COVER_GRACE else None


async def _claude_gate_open(ctx: Ctx) -> bool:
    """Closed while the Claude publisher still owns today's market report."""
    from backend.api.background_tasks.claude_market import claude_gate_active
    return not await claude_gate_active(_quota_blocked(ctx))


async def _digest_gate(ctx: Ctx) -> bool:
    return _mc()._daily_content_quota_blocked_today() or ctx.now >= CYCLE.at(lambda: _mt.SESSION_RESET)(ctx.cycle_date)


@start.task("calendar_refresh", days=EVERY_DAY, catchup=ALWAYS, done=_calendar_done, until=_LAST_PASS,
            uses=USES_CALENDAR_REFRESH, limit_s=_CALENDAR_LIMIT_S)
async def calendar_refresh(ctx: Ctx) -> None:
    """One round of the legacy 05:30 wake-up body (`holiday_calendar`)."""
    from backend.api.background_tasks.holiday_calendar import calendar_refresh_pass
    await calendar_refresh_pass(ctx.cycle_date)


@start.task("content_market", days=EVERY_DAY, catchup=ALWAYS, done=_market_done, prod_only=True,
            gate=_claude_gate_open, until=_LAST_PASS, covered=_content_covered, uses=USES_CONTENT_MARKET,
            limit_s=_CONTENT_LIMIT_S)
async def content_market(ctx: Ctx):
    mc = _mc()
    if _startup_catchup(ctx):
        # not `_dc_market_step`: past 08:00 it counts a digest row as done, no AI retry
        blocked = (not await mc._perform_market_refresh_once()
                   and await mc._daily_content_note_quota_failure())
    else:
        _, blocked = await mc._dc_market_step(_quota_blocked(ctx))
    if blocked:
        return NotApplicableNow(_QUOTA)


# No done probe: `_dc_news_step` checks freshness itself.
@start.task("content_news", days=EVERY_DAY, catchup=ALWAYS, prod_only=True, until=_LAST_PASS,
            covered=_content_covered, uses=USES_CONTENT_NEWS,
            limit_s=_CONTENT_LIMIT_S)
async def content_news(ctx: Ctx) -> None:
    mc = _mc()
    if not await mc._dc_news_step():
        raise RuntimeError("news accumulate did not succeed")


@start.task("content_outlook", days=EVERY_DAY, catchup=ALWAYS,
            needs=["content_market", "content_news"], done=_outlook_done, prod_only=True,
            until=_LAST_PASS, covered=_content_covered, uses=USES_CONTENT_OUTLOOK,
            limit_s=_CONTENT_LIMIT_S)
async def content_outlook(ctx: Ctx):
    mc = _mc()
    # a first start outside the window is still the startup catch-up (it waited for market)
    late_first = ctx.first_run and not mc._startup_spawn_window_open(ctx.now)
    if _quota_blocked(ctx) and not late_first:
        return NotApplicableNow(_QUOTA)
    # `needs`: the AI market report and the news are both in
    if (not await mc._attempt_outlook_refresh_if_ready(True, True)
            and await mc._daily_content_note_quota_failure()):
        return NotApplicableNow(_QUOTA)


@start.task("content_digest", days=EVERY_DAY, catchup=ALWAYS, done=_digest_done, prod_only=True,
            after=["content_market", "content_news", "content_outlook"],
            gate=_digest_gate, until=CYCLE.end_of_day(0),
            covered=_digest_covered, uses=USES_CONTENT_DIGEST,
            limit_s=_CONTENT_LIMIT_S)
async def content_digest(ctx: Ctx) -> None:
    """Give-up point: the legacy market step with no AI call (publishes the digest when
    today has no report), then the marker-deduped give-up alert."""
    mc = _mc()
    market_done, _ = await mc._dc_market_step(True)
    digest_only = await mc._dc_market_digest_only(market_done)
    await mc._dc_giveup(mc._daily_content_quota_blocked_today(), market_done, await _news_done(),
                        await _outlook_done(ctx.cycle_date), digest_only)


@start.task("market_status_report", days=EVERY_DAY, catchup=NEVER_REPEAT, done=_status_report_done,
            at=CYCLE.at(lambda: _mt.market_status_report_start()), uses=USES_MARKET_STATUS,
            until=offset(CYCLE.open_of("NSE", "MCX", regular=True), lambda: -1 / 60))  # never AT the open
async def market_status_report(ctx: Ctx) -> None:
    """Daily NSE/MCX market-status message, once, between its start and the earliest
    segment open; never late. A paused agent or an idle engine is final for the day."""
    from backend.shared.helpers.utils import is_engine_idle
    sc = _msr()
    if is_engine_idle() or not await sc._market_status_agent_is_active():
        await sc._msr_mark_done(ctx.cycle_date)
        return
    from backend.api.algo.actions_live import _action_live_send_market_status
    await _action_live_send_market_status({}, {})
    await _mark_sent(ctx.cycle_date)


async def _mark_sent(d: date) -> None:
    """The report is out: only the marker write is retried, then the attempt is final."""
    for n in range(_MARK_TRIES):
        try:
            await asyncio.wait_for(_msr()._msr_mark_done(d), _MARK_TIMEOUT_S)
            return
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
            await asyncio.sleep(_MARK_PAUSE_S)
    raise FinalFailure(f"report sent, but its marker was not recorded ({error})")
