"""#197 stage 4: order calls run on threads reserved for their level."""
import asyncio
import contextvars
import inspect
import threading
from concurrent.futures import ThreadPoolExecutor

from backend.api.algo import actions_live, actions_preflight, order_release
from backend.brokers.priority import at_level, current_level, order_to_thread
from backend.shared.helpers import order_pool


def _where():
    return current_level(), threading.current_thread().name.rsplit("_", 1)[0]


def test_level_picks_the_pool_and_travels_with_the_call():
    var = contextvars.ContextVar("v", default="")

    async def go():
        var.set("kept")
        out = [await order_pool.run_order(_where), await order_to_thread(_where),
               await order_pool.run_safety(_where)]
        with at_level(1):
            out.append(await order_to_thread(_where))
        with at_level(4):
            out.append(await order_pool.run_order(_where))
        return out, await order_pool.run_order(var.get), current_level()

    out, seen, after = asyncio.run(go())
    assert out == [(2, "ramboq-order"), (2, "ramboq-order"), (1, "ramboq-safety"),
                   (1, "ramboq-safety"), (2, "ramboq-order")]
    assert (seen, after) == ("kept", 3)


def test_cancel_runs_while_the_default_and_order_pools_are_full(monkeypatch):
    release = threading.Event()
    small = {lvl: ThreadPoolExecutor(max_workers=1) for lvl in (1, 2)}
    monkeypatch.setattr(order_pool, "POOLS", small)

    async def go():
        default = ThreadPoolExecutor(max_workers=1)
        loop = asyncio.get_running_loop()
        loop.set_default_executor(default)
        parked = [loop.run_in_executor(None, release.wait, 5),
                  asyncio.ensure_future(order_to_thread(release.wait, 5)),
                  asyncio.ensure_future(order_to_thread(release.wait, 5))]
        await asyncio.sleep(0.02)
        got = await asyncio.wait_for(order_pool.run_safety(current_level), 1)
        release.set()
        await asyncio.gather(*parked)
        return got

    try:
        assert asyncio.run(go()) == 1
    finally:
        release.set()
        for pool in small.values():
            pool.shutdown()


def test_no_order_call_is_left_on_the_default_pool():
    for mod in (actions_live, actions_preflight, order_release):
        src = inspect.getsource(mod)
        assert "run_in_executor(None, as_" not in src, mod.__name__
        assert "None, as_" not in src, mod.__name__
    assert "run_safety(broker.cancel_order" in inspect.getsource(actions_live)
