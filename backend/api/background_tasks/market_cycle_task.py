"""Start the market cycle: self-heal once after the caches are hydrated, then the
heartbeat (docs/features/market-cycle.md). Supervised by background.py."""
from backend.api.background_tasks._common import logger


def register_buckets() -> None:
    """Import the bucket declarations (each module registers its own activities)."""
    from backend.api.algo import market_cycle_day_start  # noqa: F401


async def run_market_cycle(hydration=None) -> None:
    """`hydration` is the one-shot `_task_market` task (cache hydrate from DB)."""
    from backend.api.algo import market_cycle
    from backend.shared.helpers.date_time_utils import timestamp_indian
    from backend.shared.helpers import market_times as _mt
    register_buckets()
    if hydration is not None:
        try:
            await hydration
        except Exception as e:
            logger.warning(f"[MARKET-CYCLE] cache hydration failed before self-heal: {e}")
    started = await market_cycle.self_heal()
    if "calendar_refresh" not in started:
        # P&L restart-resume stays here until sprint S2 moves it into close_reset.
        try:
            from backend.api.background_tasks.holiday_calendar import _hr_marker_date
            from backend.api.background_tasks.pnl_sync import _pnl_sync_resume_after_restart
            await _pnl_sync_resume_after_restart(
                timestamp_indian(), await _hr_marker_date(), _mt.holiday_refresh_time())
        except Exception as e:
            logger.warning(f"[PNL-SYNC] resume-after-restart check failed: {e}")
    await market_cycle.heartbeat()
