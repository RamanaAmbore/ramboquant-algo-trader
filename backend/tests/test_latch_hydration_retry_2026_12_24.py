"""GAP-38 (#25): a failed latch hydration is retried on the next cycle."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from backend.api.algo import agent_engine


def _reset():
    agent_engine._V2_LATCH.clear()
    agent_engine._V2_LATCH_HYDRATED = False
    agent_engine._V2_HYDRATE_FAILS = 0
    agent_engine._V2_LAST_RESET_DATE = None


def _session(fail: bool):
    cm = MagicMock()
    if fail:
        cm.__aenter__.side_effect = RuntimeError("db hiccup")
    else:
        sess = MagicMock()

        async def _exec(*a, **k):
            r = MagicMock()
            r.all.return_value = []
            return r
        sess.execute = _exec
        cm.__aenter__.return_value = sess
    cm.__aexit__.return_value = False
    return MagicMock(return_value=cm)


@pytest.mark.asyncio
async def test_failure_then_success_rehydrates_on_next_call():
    _reset()
    with patch.object(agent_engine, "async_session", _session(True)):
        await agent_engine._v2_hydrate_latch()
    assert agent_engine._V2_LATCH_HYDRATED is False
    assert agent_engine._V2_HYDRATE_FAILS == 1
    with patch.object(agent_engine, "async_session", _session(False)):
        await agent_engine._v2_hydrate_latch()
    assert agent_engine._V2_LATCH_HYDRATED is True
    assert agent_engine._V2_LAST_RESET_DATE is not None
    _reset()


@pytest.mark.asyncio
async def test_persistent_failure_gives_up_after_max_tries():
    _reset()
    with patch.object(agent_engine, "async_session", _session(True)):
        for _ in range(agent_engine._V2_HYDRATE_MAX_TRIES):
            await agent_engine._v2_hydrate_latch()
    assert agent_engine._V2_LATCH_HYDRATED is True  # starts cold, stops retrying
    _reset()
