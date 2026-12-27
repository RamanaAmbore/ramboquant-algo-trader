"""Start the market cycle: self-heal once, then the heartbeat. Supervised by
background.py. Import validates the registry (a broken one stops the API)."""
import asyncio

from backend.api.algo import market_cycle
from backend.api.algo.market_cycle_mode import load_modes
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.tasks import spawn_retained

market_cycle.engine()


async def run_market_cycle() -> None:
    engine = market_cycle.engine()
    engine.modes = await load_modes(engine.cycle, timestamp_indian())
    try:
        await engine.self_heal()
        await engine.heartbeat()
    except asyncio.CancelledError:
        await engine.cancel_all()
        raise


def start_tasks(supervised) -> list:
    """`bg-market-cycle`, supervised, for `on_startup`'s task list."""
    return [spawn_retained(supervised(run_market_cycle, name="bg-market-cycle"), name="bg-market-cycle")]
