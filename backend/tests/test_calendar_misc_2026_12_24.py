"""GAP-52 / GAP-54 / GAP-77 (#25 Sprint 3)."""
from datetime import date, datetime, time
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.background_tasks import session_cycle as sc
from backend.api.helpers import exchange_clock as ec

FRI, SAT = date(2026, 12, 25), date(2026, 12, 26)


class _Row:
    open_time, close_time = time(8, 0), time(23, 30)


def test_mcx_stop_after_midnight_uses_previous_session_rows():
    """Sat 00:30 has no gate rows today (weekday filter) but Friday's session does: the
    stop task's trigger reads the rows of its own session date."""
    from backend.api.algo import market_cycle_day_end as mde
    rows_by_date = {FRI: [_Row()], SAT: []}
    with patch.object(ec, "_effective_gate_rows", lambda g: rows_by_date[SAT]), \
         patch.object(ec, "_effective_gate_rows_for_date", lambda g, d: rows_by_date[d]):
        at = mde._after_close("MCX", "MCX")(FRI)
    assert (at.date(), at.time()) == (FRI, time(23, 31))


def test_docstring_states_restart_requirement():
    from backend.shared.helpers import date_time_utils as d
    doc = d.is_any_segment_open.__doc__
    assert "restart" in doc and "without a service restart" not in doc


@pytest.mark.asyncio
async def test_weekend_0800_transition_makes_no_broker_call():
    boom = AsyncMock(side_effect=AssertionError("broker fetch on weekend"))
    mark = AsyncMock()
    with patch.object(sc, "_build_settlement_map", boom), \
         patch.object(sc, "_fetch_settlement_closes", boom, create=True), \
         patch.object(sc, "_pcf_mark_done", mark):
        await sc._pcf_transition(SAT)
    boom.assert_not_awaited()
    mark.assert_awaited_once_with(SAT)
