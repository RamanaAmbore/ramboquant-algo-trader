"""Start the market cycle: self-heal once, then the heartbeat. Supervised by
background.py. Import validates the registry (a broken one stops the API)."""
import asyncio

from backend.api.algo import market_cycle
from backend.shared.helpers.tasks import spawn_retained

market_cycle.engine()
HYDRATION_WAIT_S = 60


async def run_market_cycle(hydration=None) -> None:
    """`hydration` is the one-shot `_task_market` task: self-heal waits for it (D.1).
    `wait` neither cancels it nor raises its error."""
    if hydration is not None:
        await asyncio.wait({hydration}, timeout=HYDRATION_WAIT_S)
    engine = market_cycle.engine()
    try:
        await engine.self_heal()
        await engine.heartbeat()
    except asyncio.CancelledError:
        await engine.cancel_all()
        raise


def start_tasks(supervised, hydration) -> list:
    """`bg-market-cycle`, supervised, for `on_startup`'s task list."""
    return [spawn_retained(supervised(lambda: run_market_cycle(hydration), name="bg-market-cycle"),
                           name="bg-market-cycle")]
