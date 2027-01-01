"""#61: the alert latch belongs to a trading session: it survives midnight and
restarts inside an MCX session, and clears at the 08:00 reset."""
import json
from contextlib import ExitStack
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import agent_engine as ae
from backend.shared.helpers.session_anchor import session_date_of

IST = ZoneInfo("Asia/Kolkata")
MATCH = {"metric": "day_val", "scope": "positions", "account": "TEST001", "value": -100}


def _at(day, hour, minute):
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


@pytest.fixture(autouse=True)
def _latch():
    saved = (dict(ae._V2_LATCH), ae._V2_LAST_RESET_DATE, ae._V2_LATCH_HYDRATED)
    ae._V2_LATCH.clear()
    yield
    ae._V2_LATCH.clear()
    ae._V2_LATCH.update(saved[0])
    ae._V2_LAST_RESET_DATE, ae._V2_LATCH_HYDRATED = saved[1], saved[2]


@pytest.mark.parametrize("first,then,kept", [
    (_at(29, 23, 50), _at(30, 0, 10), True),
    (_at(30, 7, 59), _at(30, 8, 1), False),
])
def test_latch_rolls_at_the_session_reset(first, then, kept):
    ae._maybe_reset_v2_state(session_date_of(first))
    ae._V2_LATCH[("k",)] = {"ts": first, "val": -1}
    ae._maybe_reset_v2_state(session_date_of(then))
    assert (("k",) in ae._V2_LATCH) is kept


@pytest.mark.asyncio
async def test_restart_after_midnight_hydrates_the_running_session():
    rows = [("a", json.dumps({"matches": [MATCH]}), _at(29, 23, 50)),
            ("old", json.dumps({"matches": [MATCH]}), _at(29, 7, 30))]
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.execute.return_value = MagicMock(all=MagicMock(return_value=rows))
    ae._V2_LATCH_HYDRATED = False
    with ExitStack() as st:
        st.enter_context(patch.object(ae, "async_session", return_value=session))
        st.enter_context(patch("backend.shared.helpers.date_time_utils.timestamp_indian",
                               return_value=_at(30, 0, 10)))
        await ae._v2_hydrate_latch()
    assert [k[0] for k in ae._V2_LATCH] == ["a"]
    assert ae._V2_LAST_RESET_DATE == session_date_of(_at(29, 12, 0))
    stmt = session.execute.await_args.args[0]
    assert _at(29, 8, 0) in stmt.compile().params.values()


@pytest.mark.asyncio
async def test_the_cycle_passes_the_session_date_to_the_reset():
    class Stop(Exception):
        pass
    with ExitStack() as st:
        st.enter_context(patch.object(ae, "_cycle_maybe_expire_lifespan",
                                      AsyncMock(return_value=False)))
        st.enter_context(patch.object(ae, "_ae_cycle_pre_gates_pass", return_value=True))
        reset = st.enter_context(patch.object(ae, "_maybe_reset_v2_state", side_effect=Stop))
        with pytest.raises(Stop):
            await ae._cycle_process_agent(
                MagicMock(), agents=[], context={}, cfg={}, now=_at(30, 0, 10),
                any_market_open=True, bypass_schedule=False, bypass_suppression=False,
                broadcast_fn=None, pending_dispatches=[])
    assert reset.call_args.args[0] == session_date_of(_at(29, 12, 0))
