"""Market cycle bucket `day_start` (every day, at the exchange-schedule's daily
holiday-refresh time): `calendar_refresh` and the daily market content activities.

`content_market`, `content_news` -> `content_outlook`; `content_digest` runs only at
the give-up point (quota-blocked or past the session reset time), never earlier and
never over a same-day AI report. All bodies are the existing functions of
`background_tasks.market_content`; their behaviour, retry window and alerts are kept.
Prod only (`_daily_content_generation_enabled` is the single prod gate).

Restart rule (kept from the retired startup catch-up): a self-heal pass ignores the
day's Gemini quota-block marker once, so a restart retries the AI chain (Gemini,
fallback model, backup provider) before the digest.
"""
from datetime import date

from backend.api.algo.market_cycle import NOT_APPLICABLE_NOW, Bucket, Ctx
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.settings import get_string

day_start = Bucket("day_start", lambda d: _mt.holiday_refresh_time())


def _retry_until(d: date):
    return _mt.SESSION_RESET


def _mc():
    from backend.api.background_tasks import market_content as mc
    return mc


def _quota_blocked(ctx: Ctx) -> bool:
    return _mc()._daily_content_quota_blocked_today() and not ctx.self_heal


def _giveup_point(ctx: Ctx) -> bool:
    return _mc()._daily_content_quota_blocked_today() or ctx.now.time() >= _mt.SESSION_RESET


async def _market_done(day: date) -> bool:
    today, by = await _mc()._market_row_today_info()
    return bool(today) and by != "digest"


async def _news_done(day: date) -> bool:
    from backend.api.routes.news import _news_needs_reset_today
    return not await _news_needs_reset_today()


async def _outlook_done(day: date) -> bool:
    return not await _mc()._outlook_needs_refresh_today()


async def _digest_done(day: date) -> bool:
    mc = _mc()
    if get_string(mc._GIVEUP_MARKER_KEY, "") == day.isoformat():
        return True
    return await _market_done(day) and await _news_done(day) and await _outlook_done(day)


async def _digest_gate(ctx: Ctx) -> bool:
    return _giveup_point(ctx)


async def _calendar_done(day: date) -> bool:
    from backend.api.background_tasks.holiday_calendar import _hr_marker_date
    return await _hr_marker_date() == day


@day_start.activity("calendar_refresh", done=_calendar_done, retry_s=1800,
                    retry_until=_retry_until, max_attempts=20, late_ok=True)
async def calendar_refresh(ctx: Ctx) -> None:
    """Holiday fetch/upsert per exchange, open-time load, special-sessions warm,
    market-status prime and token refresh; the done marker is written only when every
    exchange refreshed (a failed pass is retried every 30 min until SESSION_RESET)."""
    from backend.api.background_tasks.holiday_calendar import calendar_refresh_pass
    await calendar_refresh_pass(ctx.day)


@day_start.activity("content_market", done=_market_done, prod_only=True,
                    retry_s=1800, retry_until=_retry_until, max_attempts=20, late_ok=True)
async def content_market(ctx: Ctx) -> None:
    from backend.api.background_tasks.claude_market import claude_gate_active
    mc = _mc()
    if _quota_blocked(ctx) or await claude_gate_active():
        return NOT_APPLICABLE_NOW   # quota-blocked or the Claude publisher owns it: no failure, no alert
    if not await mc._perform_market_refresh_once():
        await mc._daily_content_note_quota_failure()


@day_start.activity("content_news", done=_news_done, prod_only=True,
                    retry_s=1800, retry_until=_retry_until, max_attempts=20, late_ok=True)
async def content_news(ctx: Ctx) -> None:
    mc = _mc()
    await mc._dc_news_step()
    await mc._dc_retention_purge_step()


@day_start.activity("content_outlook", needs=["content_market", "content_news"],
                    done=_outlook_done, prod_only=True, retry_s=1800,
                    retry_until=_retry_until, max_attempts=20, late_ok=True)
async def content_outlook(ctx: Ctx) -> None:
    mc = _mc()
    if not await mc._perform_outlook_refresh_once():
        await mc._daily_content_note_quota_failure()


@day_start.activity("content_digest", after=["content_market", "content_news", "content_outlook"],
                    done=_digest_done, prod_only=True, gate=_digest_gate,
                    late_ok=True)
async def content_digest(ctx: Ctx) -> None:
    """Give-up point: publish the deterministic digest when today has no AI market
    report, then the marker-deduped give-up alert (once per IST day)."""
    mc = _mc()
    day = ctx.day
    market_ok, news_ok, outlook_ok = (await _market_done(day), await _news_done(day),
                                      await _outlook_done(day))
    market_done, digest_only = market_ok, False
    if not market_ok:
        market_done = await mc._publish_market_digest()
        digest_only = market_done and await mc._dc_market_digest_only(True)
    await mc._dc_giveup(mc._daily_content_quota_blocked_today(), market_done, news_ok,
                        outlook_ok, digest_only)


def _msr():
    from backend.api.background_tasks import session_cycle
    return session_cycle


async def _status_report_done(day: date) -> bool:
    return await _msr()._msr_marker_date() == day


def _status_report_window_end(day: date):
    return _msr()._market_status_window_end()


@day_start.activity("market_status_report", done=_status_report_done,
                    starts_at=lambda d: _mt.market_status_report_start(),
                    window_end=_status_report_window_end, late_ok=False,
                    unknown_blocks=True, retry_s=300, max_attempts=3,
                    retry_until=_status_report_window_end)
async def market_status_report(ctx: Ctx):
    """Daily NSE/MCX market-status message, once, between holiday_refresh_time + 5 min and
    the earliest segment open; never late (a stale report hours into the session is wrong).
    Not applicable while the engine is idle (dev without a picked mode); an operator pause
    of the agent is final for the day."""
    sc = _msr()
    from backend.shared.helpers.utils import is_engine_idle
    if is_engine_idle():
        return NOT_APPLICABLE_NOW
    if await sc._market_status_agent_is_active():
        from backend.api.algo.actions_live import _action_live_send_market_status
        await _action_live_send_market_status({}, {})
    await sc._msr_mark_done(ctx.day)
