"""Cold-schedule guard for the startup EOD snapshot (GAP-73, #25)."""
from backend.api.helpers import exchange_clock
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


async def schedule_cold() -> bool:
    """True when the exchange_schedule cache is still empty after one reload.

    With a cold cache ``is_trading_day_today`` fails open and
    ``is_exchange_open`` fails closed, so a mid-session restart would see
    "markets closed" and store live prices as the EOD ``ltp``. The caller
    skips the startup snapshot instead (the scheduled gate snapshots still
    fire once the schedule loads).
    """
    if not exchange_clock._CACHE:
        await exchange_clock.refresh()
    if exchange_clock._CACHE:
        return False
    logger.warning("Background: skipping startup snapshot - exchange schedule not loaded")
    return True
