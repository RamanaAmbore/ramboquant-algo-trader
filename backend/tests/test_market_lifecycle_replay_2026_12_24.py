"""GAP-72 (#25): a hydrated open-with-no-close close is flagged as a late replay."""
from unittest.mock import patch

import pytest

from backend.tests.test_market_lifecycle import (  # noqa: F401  (fixtures)
    _FakeHydrateSession, freeze_audit, freeze_now, lifecycle, stub_holidays, stub_segments,
)


@pytest.mark.asyncio
async def test_hydrate_open_pending_flags_replay_close_gap72(
    lifecycle, stub_segments, stub_holidays, freeze_audit, freeze_now,
):
    """GAP-72: the close fired by hydrating an open-with-no-close exchange is a
    late replay; handlers must see is_replay_close() during that dispatch."""
    from backend.api.algo import market_lifecycle as ml_mod

    freeze_now["now"] = freeze_now["now"].replace(hour=23, minute=50)
    rows = [("mcx", "open", freeze_now["now"].replace(hour=9, minute=0))]
    seen = []

    async def cb(e, t):
        seen.append(lifecycle.is_replay_close(e))
    lifecycle.register("mcx:close", cb)
    with patch("backend.api.database.async_session", _FakeHydrateSession(rows)):
        ml_mod._test_state_fn = lambda exch, now: False
        await lifecycle.poll()
    assert seen == [True]
