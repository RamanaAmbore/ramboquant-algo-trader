"""GAP-02 / GAP-59: the 08:00 prev-close transition never fetches the broker
settlement map nor rewrites daily_book; it only writes the restart marker."""
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest


@pytest.mark.asyncio
async def test_transition_marks_without_fetch_or_update():
    from backend.api.background_tasks import session_cycle as sc
    with patch.object(sc, "_pcf_mark_done", new_callable=AsyncMock) as m_mark, \
         patch.object(sc, "_build_settlement_map", new_callable=AsyncMock) as m_build:
        await sc._pcf_transition(date(2026, 12, 24))
    m_build.assert_not_awaited()
    m_mark.assert_awaited_once_with(date(2026, 12, 24))


def test_callers_do_not_reach_the_rewriting_job():
    import inspect
    from backend.api.background_tasks import session_cycle as sc
    for fn in (sc._sg_recover_close_reset, sc._ds_tick_prev_close_fix):
        src = inspect.getsource(fn)
        assert "fix_daily_book_prev_close" not in src
        assert "_build_settlement_map" not in src
