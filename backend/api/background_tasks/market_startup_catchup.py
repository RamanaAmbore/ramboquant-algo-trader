"""Out-of-window startup catch-up for the daily market content (#48 b).

On a PROD restart outside the 05:30-08:00 IST window, `_task_market` used to
spawn nothing, so a restart at e.g. 14:00 with no AI-generated market summary
or outlook for today generated nothing (and a digest-only day was never
retried). `spawn_startup_catchup` runs ONE attempt per process start:

- prod only (`_daily_content_generation_enabled`), single flight (shares the
  cycle's `_DAILY_CONTENT_TASK` slot), skipped while the Claude-publish gate is
  active. A quota-blocked day does NOT skip it: a restart is treated as the server
  having been down for the window, so Gemini then the backup provider are tried again;
- needs work when today has no AI (non-digest) market row or no outlook row;
- no loop: one market attempt, news, then one outlook attempt;
- the digest and the give-up alert keep their rules: only at the give-up point
  (>= 08:00 IST or quota blocked; never before 05:30), and the alert is
  already marker-deduped to once per IST day.
"""
from backend.api.background_tasks._common import logger
from backend.shared.helpers.date_time_utils import timestamp_indian


async def _needs_work() -> "tuple[bool, bool]":
    """(market_needs_ai, outlook_needs)."""
    from backend.api.background_tasks import market_content as mc
    today_row, by = await mc._market_row_today_info()
    return (not today_row) or by == "digest", await mc._outlook_needs_refresh_today()


async def startup_catchup_once() -> None:
    from backend.api.background_tasks import market_content as mc
    from backend.api.background_tasks.claude_market import claude_gate_active

    if not mc._daily_content_generation_enabled():
        return
    market_needs, outlook_needs = await _needs_work()
    if not (market_needs or outlook_needs):
        return
    logger.info(f"[DAILY-CONTENT] startup catch-up: market_needs_ai={market_needs} outlook_needs={outlook_needs}")

    quota_blocked = False
    market_ai = not market_needs
    if market_needs and not await claude_gate_active():
        market_ai = await mc._perform_market_refresh_once()
        if not market_ai:
            quota_blocked = await mc._daily_content_note_quota_failure()
    news_done = await mc._dc_news_step()
    outlook_done = not outlook_needs
    if outlook_needs and market_ai and news_done and not quota_blocked:
        outlook_done = await mc._perform_outlook_refresh_once()
        if not outlook_done:
            quota_blocked = await mc._daily_content_note_quota_failure()
    now = timestamp_indian()
    past_start = (now.hour, now.minute) >= mc._CONTENT_START
    if (market_ai and outlook_done) or not (
            now.hour >= mc._CONTENT_END_HOUR or (quota_blocked and past_start)):
        return
    # Give-up point (quota or past 08:00 IST): digest, then the
    # marker-deduped alert. The 05:30 cycle owns anything earlier.
    market_done, digest_only = market_ai, False
    if not market_ai:
        market_done = await mc._publish_market_digest()
        digest_only = market_done and await mc._dc_market_digest_only(True)
    await mc._dc_giveup(quota_blocked, market_done, news_done, outlook_done, digest_only)


def spawn_startup_catchup() -> None:
    """Fire-and-forget, single flight on the cycle's own task slot."""
    from backend.api.background_tasks import market_content as mc
    task = mc._DAILY_CONTENT_TASK
    if task is not None and not task.done():
        logger.info("[DAILY-CONTENT] refresh already in flight - skip startup catch-up")
        return

    async def _guarded() -> None:
        try:
            await startup_catchup_once()
        except Exception as e:
            logger.error(f"[DAILY-CONTENT] startup catch-up crashed: {e}")

    from backend.shared.helpers.tasks import spawn_retained
    mc._DAILY_CONTENT_TASK = spawn_retained(_guarded(), name="market-startup-catchup")
