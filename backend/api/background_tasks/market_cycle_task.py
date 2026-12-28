"""Start the market cycles: per cycle, self-heal once, then its heartbeat. Supervised by
background.py. Import validates every registry (a broken one stops the API)."""
import asyncio

from backend.api.algo import market_cycle
from backend.api.algo.market_cycle_stages import CYCLES
from backend.shared.helpers.tasks import spawn_retained

for _code in CYCLES:
    market_cycle.engine(_code)
HYDRATION_WAIT_S = 60


async def run_market_cycle(hydration=None, code: str = "IN") -> None:
    """`hydration` is the one-shot `_task_market` task: self-heal waits for it (D.1).
    `wait` neither cancels it nor raises its error."""
    if hydration is not None:
        await asyncio.wait({hydration}, timeout=HYDRATION_WAIT_S)
    engine = market_cycle.engine(code)
    try:
        await engine.self_heal()
        await engine.heartbeat()
    except asyncio.CancelledError:
        await engine.cancel_all()
        raise


def start_tasks(supervised, hydration) -> list:
    """One supervised task per cycle for `on_startup`'s task list (IN keeps its name)."""
    tasks = []
    for code in CYCLES:
        name = "bg-market-cycle" if code == "IN" else f"bg-market-cycle-{code}"
        body = (lambda c=code: run_market_cycle(hydration, c))
        tasks.append(spawn_retained(supervised(body, name=name), name=name))
    return tasks
