"""#110 D1: cycle windows hang off the RESOLVED close, not `now + whole minutes`.

The minutes-to-close value the agent sees is whole minutes. Deriving the close
as `now + minutes` moved it by up to a minute between two fires, so a leg
staged by one fire could fall outside the cycle the next fire computed and be
staged again (overriding an operator cancel made in that cycle).
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_cycles as ec

IST = ZoneInfo("Asia/Kolkata")
CLOSE = datetime(2026, 12, 29, 23, 55, tzinfo=IST)
SYM = "GOLDM26DEC130000CE"


def _pos():
    return SimpleNamespace(account="ZG0790", tradingsymbol=SYM, exchange="MCX", residual_qty=2)


def _row(created):
    return SimpleNamespace(id=1, account="ZG0790", symbol=SYM, transaction_type="SELL",
                           exchange="MCX", created_at=created, status="CANCELLED")


async def _fire(now, floored_mins, rows, resolver=lambda e, d: CLOSE):
    engine = SimpleNamespace(close_positions=AsyncMock())
    ran = await ec.run_close_cycles(
        SimpleNamespace(id=7, slug="x", name="x"), engine, [_pos()], SimpleNamespace(now=now),
        fetch_rows=AsyncMock(return_value=list(rows)),
        minutes_resolvers={"MCX": lambda ctx, row: float(floored_mins)},
        close_resolver=resolver)
    return ran["MCX"], engine.close_positions


@pytest.mark.asyncio
@pytest.mark.parametrize("secs_early", [0, 20, 59])
async def test_row_staged_at_a_non_aligned_fire_stays_in_its_cycle(secs_early):
    """Fire 1 at T-70 min and `secs_early` s (countdown still reads 70) stages
    the leg. Fire 2, 15 min 40 s later (countdown 54), must see it as staged."""
    fire1 = CLOSE - timedelta(minutes=70, seconds=secs_early)
    c1, call1 = await _fire(fire1, 70, [])
    assert c1 == 1 and call1.await_count == 1
    policy = call1.call_args.kwargs["release_policy"]
    assert policy["cycle_start"] == CLOSE - timedelta(minutes=71)
    fire2 = fire1 + timedelta(minutes=15, seconds=40)
    c2, call2 = await _fire(fire2, 54, [_row(fire1.astimezone(timezone.utc))])
    assert c2 == 1 and call2.await_count == 0


@pytest.mark.asyncio
async def test_cycle_start_is_the_same_instant_for_every_fire_in_a_cycle():
    starts = set()
    for offset_s in (0, 7, 31, 59, 400, 1900):
        now = CLOSE - timedelta(minutes=70) + timedelta(seconds=offset_s)
        mins = int((CLOSE - now).total_seconds() // 60)
        _, call = await _fire(now, mins, [])
        starts.add(call.call_args.kwargs["release_policy"]["cycle_start"])
    assert starts == {CLOSE - timedelta(minutes=71)}


def test_windows_carry_one_minute_slack_and_do_not_overlap():
    s1, e1 = ec.cycle_window_utc(1, CLOSE, slack=True)
    s2, e2 = ec.cycle_window_utc(2, CLOSE, slack=True)
    assert ec.cycle_window_utc(1, CLOSE) == (CLOSE - timedelta(minutes=70),
                                             CLOSE - timedelta(minutes=25))  # nominal schedule
    assert (s1, e1) == (CLOSE - timedelta(minutes=71), CLOSE - timedelta(minutes=26))
    assert (s2, e2) == (e1, CLOSE)
    assert ec.cycle_of_instant(CLOSE - timedelta(minutes=70, seconds=59), CLOSE) == 1
    assert ec.cycle_of_instant(CLOSE - timedelta(minutes=25, seconds=59), CLOSE) == 2
    assert ec.cycle_of_instant(CLOSE - timedelta(minutes=71, seconds=1), CLOSE) is None


def test_resolver_failure_or_disagreement_falls_back_to_the_countdown():
    now = (CLOSE - timedelta(minutes=40, seconds=30)).astimezone(timezone.utc)

    def boom(e, d):
        raise RuntimeError("no schedule")
    assert ec.resolve_cycle_close_utc("MCX", now, 40, boom) == now + timedelta(minutes=40)
    far = lambda e, d: CLOSE - timedelta(minutes=25)  # noqa: E731  (other close source)
    assert ec.resolve_cycle_close_utc("MCX", now, 40, far) == now + timedelta(minutes=40)
    assert ec.resolve_cycle_close_utc("MCX", now, 40, lambda e, d: CLOSE) == CLOSE


def test_resolver_gets_the_ist_date_of_now():
    seen = []
    now = datetime(2026, 12, 29, 17, 0, tzinfo=timezone.utc)  # 22:30 IST
    ec.resolve_cycle_close_utc("MCX", now, 85, lambda e, d: seen.append((e, d)) or CLOSE)
    assert seen == [("MCX", CLOSE.date())]
