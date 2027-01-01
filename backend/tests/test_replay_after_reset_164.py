"""#164: a start after the 08:00 reset must not write the previous session's
close or settle into the new session."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from backend.tests.test_market_lifecycle import (  # noqa: F401  (fixtures)
    _FakeHydrateSession, freeze_audit, freeze_now, lifecycle, stub_holidays, stub_segments,
)

IST = timezone(timedelta(hours=5, minutes=30))


def _at(day, hour, minute):
    return datetime(2026, 6, day, hour, minute, tzinfo=IST)


async def _run(lifecycle, freeze_now, start, polls=None):
    from backend.api.algo import market_lifecycle as ml_mod

    seen = []

    async def cb(_exchange, event):
        seen.append(event)
    lifecycle.register("mcx:close", cb)
    lifecycle.register("mcx:close_settled", cb)
    ml_mod._test_state_fn = lambda exch, now: False
    rows = [("mcx", "open", _at(29, 9, 0))]
    with patch("backend.api.database.async_session", _FakeHydrateSession(rows)):
        for now in polls or [start + timedelta(minutes=i) for i in range(21)]:
            freeze_now["now"] = now
            await lifecycle.poll()
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [_at(30, 8, 0), _at(30, 8, 1), _at(30, 8, 30)])
async def test_start_after_the_reset_replays_nothing(
    lifecycle, stub_segments, stub_holidays, freeze_audit, freeze_now, start,
):
    assert await _run(lifecycle, freeze_now, start) == []
    assert not lifecycle.is_replay_close("mcx")


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [_at(29, 23, 40), _at(30, 0, 30), _at(30, 7, 30)])
async def test_start_inside_the_session_still_replays(
    lifecycle, stub_segments, stub_holidays, freeze_audit, freeze_now, start,
):
    assert await _run(lifecycle, freeze_now, start) == ["close", "close_settled"]


@pytest.mark.asyncio
async def test_probe_failure_across_the_reset_replays_nothing(
    lifecycle, stub_segments, stub_holidays, freeze_audit, freeze_now,
):
    from backend.api.algo import market_lifecycle as ml_mod

    real, calls = ml_mod._exchange_is_open, []

    def flaky(segment, now):
        if now.hour == 7:
            calls.append(now)
            raise RuntimeError("calendar unavailable")
        return real(segment, now)
    with patch.object(ml_mod, "_exchange_is_open", flaky):
        seen = await _run(lifecycle, freeze_now, None, [_at(30, 7, 59), _at(30, 8, 1)])
    assert calls and seen == []
