"""Market cycle bucket `day_start` (every day, at the exchange-schedule's daily
holiday-refresh time): the daily market content activities.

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

from backend.api.algo.market_cycle import Bucket, Ctx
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


@day_start.activity("content_market", done=_market_done, prod_only=True,
                    retry_s=1800, retry_until=_retry_until)
async def content_market(ctx: Ctx) -> None:
    from backend.api.background_tasks.claude_market import claude_gate_active
    mc = _mc()
    if _quota_blocked(ctx) or await claude_gate_active():
        return
    if not await mc._perform_market_refresh_once():
        await mc._daily_content_note_quota_failure()


@day_start.activity("content_news", done=_news_done, prod_only=True,
                    retry_s=1800, retry_until=_retry_until)
async def content_news(ctx: Ctx) -> None:
    mc = _mc()
    await mc._dc_news_step()
    await mc._dc_retention_purge_step()


@day_start.activity("content_outlook", needs=["content_market", "content_news"],
                    done=_outlook_done, prod_only=True, retry_s=1800,
                    retry_until=_retry_until,
                    gate=lambda ctx: not _quota_blocked(ctx))
async def content_outlook(ctx: Ctx) -> None:
    mc = _mc()
    if not await mc._perform_outlook_refresh_once():
        await mc._daily_content_note_quota_failure()


@day_start.activity("content_digest", after=["content_market", "content_news"],
                    done=_digest_done, prod_only=True, gate=_digest_gate)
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
