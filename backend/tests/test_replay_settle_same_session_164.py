"""#164: a late start replays a close just before the session reset; the settle
pass must write the same session as the close, not the next one."""
from datetime import timedelta
from unittest.mock import patch

import pytest

from backend.shared.helpers.session_anchor import session_date_of
from backend.tests.test_market_lifecycle import (  # noqa: F401  (fixtures)
    _FakeHydrateSession, freeze_audit, freeze_now, lifecycle, stub_holidays, stub_segments,
)


def _session_open(start):
    """09:00 of the session *start* falls into: when its `open` was recorded."""
    return start.replace(day=session_date_of(start).day, hour=9, minute=0)


async def _run(lifecycle, freeze_now, start_h, start_m):
    from backend.api.algo import market_lifecycle as ml_mod

    start = freeze_now["now"].replace(hour=start_h, minute=start_m)
    rows = [("mcx", "open", _session_open(start))]
    freeze_now["now"] = start
    seen = []

    async def cb(_exchange, event):
        seen.append((event, session_date_of(freeze_now["now"])))
    lifecycle.register("mcx:close", cb)
    lifecycle.register("mcx:close_settled", cb)
    ml_mod._test_state_fn = lambda exch, now: False
    with patch("backend.api.database.async_session", _FakeHydrateSession(rows)):
        # 30 s polls for 20 minutes, across the 08:00 reset.
        for i in range(41):
            freeze_now["now"] = start + timedelta(seconds=30 * i)
            await lifecycle.poll()
    return seen, session_date_of(start)


@pytest.mark.asyncio
@pytest.mark.parametrize("hour,minute", [(7, 50), (7, 45), (7, 59), (6, 0)])
async def test_close_and_settle_replay_into_one_session(
    lifecycle, stub_segments, stub_holidays, freeze_audit, freeze_now, hour, minute,
):
    seen, session = await _run(lifecycle, freeze_now, hour, minute)
    assert seen == [("close", session), ("close_settled", session)]


@pytest.mark.asyncio
async def test_settle_is_dropped_when_the_close_handlers_overrun_the_reset(
    lifecycle, stub_segments, stub_holidays, freeze_audit, freeze_now,
):
    from backend.api.algo import market_lifecycle as ml_mod

    start = freeze_now["now"].replace(hour=7, minute=59)
    freeze_now["now"] = start
    seen = []

    async def slow_close(_exchange, event):
        seen.append(event)
        freeze_now["now"] = start + timedelta(minutes=20)

    async def settled(_exchange, event):
        seen.append(event)
    lifecycle.register("mcx:close", slow_close)
    lifecycle.register("mcx:close_settled", settled)
    ml_mod._test_state_fn = lambda exch, now: False
    rows = [("mcx", "open", _session_open(start))]
    with patch("backend.api.database.async_session", _FakeHydrateSession(rows)):
        await lifecycle.poll()
        await lifecycle.poll()
    assert seen == ["close"]
