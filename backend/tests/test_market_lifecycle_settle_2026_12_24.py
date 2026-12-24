"""GAP-49 (#25): close_settled is never lost when the exchange reopens inside the window."""
from datetime import timedelta
from unittest.mock import patch

import pytest

from backend.tests.test_market_lifecycle import (  # noqa: F401  (fixtures)
    freeze_audit, freeze_now, lifecycle, stub_holidays, stub_segments,
)


@pytest.mark.asyncio
async def test_settle_after_reopen_and_second_close(
    lifecycle, stub_segments, stub_holidays, freeze_audit, freeze_now,
):
    from backend.api.algo import market_lifecycle as ml_mod
    settled = []

    async def cb(e, t): settled.append(e)
    lifecycle.register("nse:close_settled", cb)
    with patch.object(ml_mod, "_settled_offset_minutes", lambda: 15):
        ml_mod._test_state_fn = lambda exch, now: True
        await lifecycle.poll()
        ml_mod._test_state_fn = lambda exch, now: False
        await lifecycle.poll()                                   # close
        freeze_now["now"] += timedelta(minutes=5)
        ml_mod._test_state_fn = lambda exch, now: True
        await lifecycle.poll()                                   # reopen
        freeze_now["now"] += timedelta(minutes=30)
        ml_mod._test_state_fn = lambda exch, now: False
        await lifecycle.poll()                                   # second close
        assert settled == []
        freeze_now["now"] += timedelta(minutes=16)
        await lifecycle.poll()
    assert settled == ["nse"]


@pytest.mark.asyncio
async def test_probe_flicker_does_not_suppress_settle(
    lifecycle, stub_segments, stub_holidays, freeze_audit, freeze_now,
):
    from backend.api.algo import market_lifecycle as ml_mod
    settled = []

    async def cb(e, t): settled.append(e)
    lifecycle.register("nse:close_settled", cb)
    with patch.object(ml_mod, "_settled_offset_minutes", lambda: 15):
        ml_mod._test_state_fn = lambda exch, now: True
        await lifecycle.poll()
        ml_mod._test_state_fn = lambda exch, now: False
        await lifecycle.poll()                                   # close
        freeze_now["now"] += timedelta(minutes=16)
        calls = []

        def flicker(exch, now):
            calls.append(1)
            return len(calls) == 2                               # re-probe sees open once
        ml_mod._test_state_fn = flicker
        await lifecycle.poll()
        assert settled == []
        ml_mod._test_state_fn = lambda exch, now: False
        await lifecycle.poll()
    assert settled == ["nse"]
