"""#56 G4: a kill answered pending is persisted; restart recovery skips it."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo.kill_intent import (
    KILL_INTENT_MARKER, has_kill_intent, persist_kill_intent)


def _sess(row):
    res = MagicMock()
    res.scalar_one_or_none.return_value = row
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    s.execute = AsyncMock(return_value=res)
    s.commit = AsyncMock()
    return s


@pytest.mark.asyncio
async def test_persist_writes_the_marker_once():
    row = SimpleNamespace(detail="live")
    s = _sess(row)
    with patch("backend.api.database.async_session", return_value=s):
        assert await persist_kill_intent(5) is True
        assert await persist_kill_intent(5) is True
    assert row.detail.count(KILL_INTENT_MARKER) == 1 and has_kill_intent(row)
    assert s.commit.await_count == 1


@pytest.mark.asyncio
async def test_persist_missing_row_or_failure_is_false():
    with patch("backend.api.database.async_session", return_value=_sess(None)):
        assert await persist_kill_intent(5) is False
    with patch("backend.api.database.async_session", side_effect=RuntimeError("x")):
        assert await persist_kill_intent(5) is False


@pytest.mark.asyncio
async def test_recovery_skips_a_row_with_a_kill_intent():
    import backend.api.background_tasks.order_tasks as ot
    killed = SimpleNamespace(id=1, detail=f"x · {KILL_INTENT_MARKER}")
    live = SimpleNamespace(id=2, detail="x")
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    res = MagicMock()
    res.scalars.return_value.all.return_value = [killed, live]
    s.execute = AsyncMock(return_value=res)
    one = AsyncMock()
    with patch.object(ot, "async_session", return_value=s), \
         patch.object(ot, "_recover_one_live_chase_row", one), \
         patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.shared.helpers.settings.get_bool_fresh", AsyncMock(return_value=False)):
        await ot.recover_live_chases()
    called = [c.args[0].id for c in one.await_args_list]
    assert 1 not in called and 2 in called
