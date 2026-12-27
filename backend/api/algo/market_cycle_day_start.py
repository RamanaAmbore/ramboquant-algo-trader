"""Market cycle bucket `day_start` (every day, at the daily holiday-refresh time):
`calendar_refresh`, the daily market content activities and `market_status_report`.

All bodies are the existing functions of `background_tasks.market_content` /
`holiday_calendar` / `session_cycle`. Content is prod only. `content_digest` runs only
at the give-up point (quota-blocked or past the session reset), never earlier and never
over a same-day AI report. Every done probe honours its `cycle_date` and reads the DB.

Restart rule: the boot pass ignores the day's Gemini quota-block marker once, so a
restart retries the AI chain before the digest (only for content never started or with
attempts left: a terminally failed row stays failed until the operator resets it)."""
import asyncio
from datetime import date, datetime

from backend.api.algo.market_cycle_buckets import day_start
from backend.api.algo.market_cycle_types import (
    Ctx, FinalFailure, NotApplicableNow, Retry, at, end_of_day, offset)
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

_CONTENT_RETRY = Retry(interval_s=1800, max_attempts=20)
_DIGEST_RETRY = Retry(interval_s=1800, max_attempts=40)   # reaches midnight from 05:30
_QUOTA = "Gemini quota blocked today"
_MARK_TRIES, _MARK_TIMEOUT_S, _MARK_PAUSE_S = 3, 10.0, 2.0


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


async def _row_date(model_name: str) -> "tuple[date | None, str | None]":
    """(IST date, generated_by) of the single content row; raises when unreadable."""
    from backend.api import models
    from backend.api.database import async_session
    async with async_session() as s:
        row = await s.get(getattr(models, model_name), 1)
    if row is None:
        return None, None
    return (row.generated_at.astimezone(INDIAN_TIMEZONE).date(),
            getattr(row, "generated_by", None) or "ai")


async def _market_done(d: date) -> bool:
    day, by = await _row_date("MarketReport")
    return day is not None and day >= d and by != "digest"


async def _news_done(d: date) -> bool:
    from backend.api.routes.news import _NEWS_RESET_MARKER_KEY
    got = await marker_date(_NEWS_RESET_MARKER_KEY)
    return got is not None and got >= d


async def _outlook_done(d: date) -> bool:
    day, _ = await _row_date("MarketOutlook")
    return day is not None and day >= d


async def _digest_done(d: date) -> bool:
    """Given up AND something of the date is published, or all content is in. A failed
    digest publish leaves it open: the body retries, the alert is not repeated."""
    got = await marker_date(_mc()._GIVEUP_MARKER_KEY)
    if got is not None and got >= d:
        day, _ = await _row_date("MarketReport")
        if day is not None and day >= d:
            return True
    return await _market_done(d) and await _news_done(d) and await _outlook_done(d)


async def _calendar_done(d: date) -> bool:
    from backend.api.background_tasks.holiday_calendar import _MARKER_KEY
    got = await marker_date(_MARKER_KEY)
    return got is not None and got >= d


async def _status_report_done(d: date) -> bool:
    got = await marker_date("task_markers.market_status_report_date")
    return got is not None and got >= d


def _quota_blocked(ctx: Ctx) -> bool:
    return _mc()._daily_content_quota_blocked_today() and not (ctx.boot or ctx.resumed)


def _session_reset(d: date) -> datetime:
    return datetime.combine(d, _mt.SESSION_RESET, tzinfo=INDIAN_TIMEZONE)


async def _claude_gate_open(ctx: Ctx) -> bool:
    """Closed while the Claude publisher still owns today's market report."""
    from backend.api.background_tasks.claude_market import claude_gate_active
    return not await claude_gate_active()


async def _digest_gate(ctx: Ctx) -> bool:
    return _mc()._daily_content_quota_blocked_today() or ctx.now >= _session_reset(ctx.cycle_date)


@day_start.activity("calendar_refresh", done=_calendar_done, timeout_s=900,
                    retry=_CONTENT_RETRY, late_ok=True, late_until=end_of_day(0),
                    retry_on_boot=True)
async def calendar_refresh(ctx: Ctx) -> None:
    """Holiday fetch/upsert per exchange, open-time load, special-sessions warm,
    market-status prime and token refresh; the marker is written only when every
    exchange refreshed."""
    from backend.api.background_tasks.holiday_calendar import calendar_refresh_pass
    await calendar_refresh_pass(ctx.cycle_date)


@day_start.activity("content_market", done=_market_done, prod_only=True, timeout_s=900,
                    retry=_CONTENT_RETRY, late_ok=True, late_until=end_of_day(0),
                    retry_on_boot=True, gate=_claude_gate_open)
async def content_market(ctx: Ctx):
    mc = _mc()
    if _quota_blocked(ctx):
        return NotApplicableNow(_QUOTA)
    if not await mc._perform_market_refresh_once() and await mc._daily_content_note_quota_failure():
        return NotApplicableNow(_QUOTA)


@day_start.activity("content_news", done=_news_done, prod_only=True, timeout_s=900,
                    retry=_CONTENT_RETRY, late_ok=True, late_until=end_of_day(0),
                    retry_on_boot=True)
async def content_news(ctx: Ctx) -> None:
    await _mc()._dc_news_step()


# Its own activity: `content_news` is done (body never runs) once today's news is in.
@day_start.activity("news_purge", after=["content_news"], prod_only=True, late_ok=True,
                    late_until=end_of_day(0))
async def news_purge(ctx: Ctx) -> None:
    await _mc()._dc_retention_purge_step()


@day_start.activity("content_outlook", needs=["content_market", "content_news"],
                    done=_outlook_done, prod_only=True, timeout_s=900,
                    retry=_CONTENT_RETRY, late_ok=True, late_until=end_of_day(0),
                    retry_on_boot=True)
async def content_outlook(ctx: Ctx):
    mc = _mc()
    if _quota_blocked(ctx) and not ctx.first_run:
        return NotApplicableNow(_QUOTA)
    if not await mc._perform_outlook_refresh_once() and await mc._daily_content_note_quota_failure():
        return NotApplicableNow(_QUOTA)


@day_start.activity("content_digest", after=["content_market", "content_news", "content_outlook"],
                    done=_digest_done, prod_only=True, gate=_digest_gate, timeout_s=900,
                    window=end_of_day(0), retry=_DIGEST_RETRY,
                    late_until=end_of_day(0), retry_on_boot=True)
async def content_digest(ctx: Ctx) -> None:
    """Give-up point: publish the deterministic digest when the cycle date has no AI
    market report, then the marker-deduped give-up alert."""
    mc = _mc()
    d = ctx.cycle_date
    market_ok, news_ok, outlook_ok = (await _market_done(d), await _news_done(d),
                                      await _outlook_done(d))
    market_done, digest_only = market_ok, False
    if not market_ok:
        market_done = await mc._publish_market_digest()
        digest_only = market_done and await mc._dc_market_digest_only(True)
    await mc._dc_giveup(mc._daily_content_quota_blocked_today(), market_done, news_ok,
                        outlook_ok, digest_only)


@day_start.activity("market_status_report", done=_status_report_done,
                    starts_at=at(lambda: _mt.market_status_report_start()),
                    window=offset(at(lambda: _msr()._market_status_window_end()), lambda: -1 / 60),  # never AT the open
                    retry=Retry(interval_s=300, max_attempts=3), on_interrupt="fail",
                    idle_gate=True)
async def market_status_report(ctx: Ctx) -> None:
    """Daily NSE/MCX market-status message, once, between its start and the earliest
    segment open; never late. An operator pause of the agent is final for the day."""
    sc = _msr()
    if not await sc._market_status_agent_is_active():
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
