"""Start the market cycles: per cycle, self-heal once, then its heartbeat. Supervised by
background.py. Import validates every registry (a broken one stops the API)."""
import asyncio

from backend.api.algo import market_cycle
from backend.api.algo.market_cycle_stages import CYCLES
from backend.shared.helpers.tasks import spawn_retained

for _code in CYCLES:
    market_cycle.engine(_code)


async def run_market_cycle(startup: "dict | None" = None, code: str = "IN") -> None:
    """`startup` maps a name to a one-shot startup task. Self-heal waits for the one the
    cycle declares (D.1); `wait` neither cancels it nor raises its error."""
    engine = market_cycle.engine(code)
    waits_for = engine.cycle.waits_for
    if startup is not None and waits_for:
        await asyncio.wait({startup[waits_for]}, timeout=engine.cycle.wait_s)
    try:
        await engine.self_heal()
        await engine.heartbeat()
    except asyncio.CancelledError:
        await engine.cancel_all()
        raise


def start_tasks(supervised, startup: dict) -> list:
    """One supervised task per cycle for `on_startup`'s task list (IN keeps its name)."""
    tasks = []
    for code, cycle in CYCLES.items():
        if cycle.waits_for and cycle.waits_for not in startup:
            raise KeyError(f"market cycle {code}: no startup task named {cycle.waits_for!r}")
        name = "bg-market-cycle" if code == "IN" else f"bg-market-cycle-{code}"
        body = (lambda c=code: run_market_cycle(startup, c))
        tasks.append(spawn_retained(supervised(body, name=name), name=name))
    return tasks
