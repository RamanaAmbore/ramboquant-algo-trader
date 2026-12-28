"""#25 OBS-01: on_shutdown must not block on a task that ignores
cancellation (prod API hit the stop timeout and was SIGKILLed)."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from backend.api import background as bg


async def _stubborn(release: "asyncio.Event | None" = None):
    """Swallows cancellation until `release` is set (so the test can end it)."""
    release = release or _RELEASE
    while not release.is_set():
        try:
            await asyncio.wait_for(release.wait(), 3600)
        except asyncio.CancelledError:
            continue  # swallows cancellation


_RELEASE = None


async def _well_behaved():
    await asyncio.sleep(3600)


async def test_stubborn_task_does_not_block_shutdown(monkeypatch):
    monkeypatch.setattr(bg, "_SHUTDOWN_CANCEL_TIMEOUT_S", 0.3)
    # never shut the shared executor down: later tests in the same run use it
    monkeypatch.setattr(bg, "_executor", SimpleNamespace(shutdown=lambda **_: None))
    release = asyncio.Event()
    stubborn = asyncio.create_task(_stubborn(release), name="stubborn")
    good = asyncio.create_task(_well_behaved(), name="good")
    await asyncio.sleep(0)
    app = SimpleNamespace(state=SimpleNamespace(bg_tasks=[stubborn, good]))
    t0 = time.monotonic()
    await bg.on_shutdown(app)
    assert time.monotonic() - t0 < 2.0
    assert good.cancelled()
    assert not stubborn.done()
    release.set()
    await asyncio.wait_for(stubborn, 2)


async def test_cancel_and_wait_shares_one_deadline():
    release = asyncio.Event()
    tasks = [asyncio.create_task(_stubborn(release)) for _ in range(5)]
    await asyncio.sleep(0)
    t0 = time.monotonic()
    still = await bg._cancel_and_wait(tasks, 0.3)
    assert len(still) == 5
    assert time.monotonic() - t0 < 1.0  # not 5 x 0.3 sequential
    release.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 2)


async def test_cancel_and_wait_handles_none_and_done():
    done = asyncio.create_task(asyncio.sleep(0))
    await done
    assert await bg._cancel_and_wait([None, done], 0.1) == []
