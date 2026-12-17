import asyncio
import gc
import inspect

import pytest

from backend.shared.helpers import tasks as T


@pytest.mark.asyncio
async def test_task_retained_until_done_then_discarded():
    ev = asyncio.Event()
    ran = []

    async def work():
        await ev.wait()
        ran.append(1)

    t = T.spawn_retained(work())
    assert t in T._RETAINED
    gc.collect()
    ev.set()
    await t
    await asyncio.sleep(0)
    assert ran == [1]
    assert t not in T._RETAINED


@pytest.mark.asyncio
async def test_failed_task_is_discarded_too():
    async def boom():
        raise RuntimeError("x")

    t = T.spawn_retained(boom())
    with pytest.raises(RuntimeError):
        await t
    await asyncio.sleep(0)
    assert t not in T._RETAINED


@pytest.mark.parametrize("mod", [
    "backend.api.algo.order_release", "backend.api.algo.market_lifecycle",
    "backend.api.algo.actions", "backend.api.algo.chase",
])
def test_algo_modules_use_spawn_retained(mod):
    import importlib
    m = importlib.import_module(mod)
    assert m.spawn_retained is T.spawn_retained
    import re
    assert not re.search(r"^\s+(_?asyncio)\.create_task\(_(chase_released|resume_chase_after_hold)",
                         inspect.getsource(m), re.M)
