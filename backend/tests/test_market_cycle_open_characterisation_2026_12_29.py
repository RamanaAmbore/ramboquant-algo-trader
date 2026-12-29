"""S5 (#133): what the 08:00 close reset (prev-close marker) and the draft sweep do, when.
Written and first run against the legacy schedulers (SessionGuard at startup and the 30 s
tick); only `drive` and `year_verdicts` change when the market cycle takes over."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import date, datetime, time as dtime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.background_tasks import session_cycle as sc
from backend.shared.helpers import settings
from backend.tests.test_market_status_resolver_2026_12_28 import (  # noqa: F401
    _row, world as calendar_world)

pytestmark = pytest.mark.asyncio

IST = ZoneInfo("Asia/Kolkata")
MON, TUE, SAT, SUN = (date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 26),
                      date(2026, 12, 27))
XMAS = date(2026, 12, 25)                       # a Friday holiday
KEY = "task_markers.prev_close_fix_date"


def at(day, h, m=0):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


class World:
    """Marker store, today's EOD evidence and the sweep; everything else real."""

    def __init__(self):
        self.markers, self.sweeps, self.eod = {}, 0, False

    async def set_string(self, key, value, **_):
        self.markers[key] = value

    async def sweep(self):
        self.sweeps += 1
        return 0


@pytest.fixture
def world():
    w = World()

    async def eod(_today):
        return w.eod

    with ExitStack() as stack:
        for p in (patch.object(settings, "get_string", lambda k, d="": w.markers.get(k, d)),
                  patch.object(settings, "set_string", w.set_string),
                  patch.object(sc, "_pcf_eod_already_fired_today", eod),
                  patch.object(sc, "_sweep_stale_drafts", w.sweep),
                  patch.object(sc, "day_override", lambda *a: None),
                  patch.object(sc.exchange_clock, "refresh", AsyncMock()),
                  patch.object(sc.exchange_clock, "get_nse_open_time", lambda: dtime(8, 0)),
                  patch("backend.brokers.broker_apis.fetch_holidays", lambda e: {XMAS})):
            stack.enter_context(p)
        yield w


class Process:
    """One server process: `drive(now)` is what runs at that instant."""

    def __init__(self, world):
        self.world, self.booted = world, False
        self.marked, self.swept = [None], [None]

    async def drive(self, now):
        if not self.booted:
            self.booted = True
            await sc._sg_recover_close_reset(now, now.time())
        await sc._ds_tick_prev_close_fix(now, now.date(), self.marked)
        await sc._ds_tick_draft_sweep(now, now.date(), self.swept)


@pytest.mark.parametrize("now", [at(MON, 8), at(MON, 10, 30), at(MON, 23, 59)])
async def test_a_start_from_0800_marks_and_sweeps(world, now):
    await Process(world).drive(now)
    assert world.markers[KEY] == MON.isoformat() and world.sweeps == 1


async def test_nothing_before_0800_then_both_at_0800(world):
    server = Process(world)
    await server.drive(at(MON, 5))
    await server.drive(at(MON, 7, 59))
    assert KEY not in world.markers and world.sweeps == 0
    await server.drive(at(MON, 8))
    assert world.markers[KEY] == MON.isoformat() and world.sweeps == 1


@pytest.mark.parametrize("day", [SAT, SUN, XMAS])
async def test_no_marker_and_no_sweep_on_a_weekend_or_holiday(world, day):
    server = Process(world)
    await server.drive(at(day, 8))
    await server.drive(at(day, 15))
    assert KEY not in world.markers and world.sweeps == 0


async def test_one_running_server_does_each_once_a_day(world):
    server = Process(world)
    for hour in (8, 9, 16, 23):
        await server.drive(at(MON, hour))
    assert world.sweeps == 1
    world.markers[KEY] = "stale"
    await server.drive(at(TUE, 8))
    assert world.markers[KEY] == TUE.isoformat() and world.sweeps == 2


async def test_a_marker_already_set_is_not_rewritten(world):
    world.markers[KEY] = MON.isoformat()
    with patch.object(sc, "_pcf_mark_done", AsyncMock()) as mark:
        await Process(world).drive(at(MON, 10))
    mark.assert_not_awaited()


async def test_after_todays_eod_snapshot_the_day_is_marked_without_a_transition(world):
    world.eod = True
    with patch.object(sc, "_pcf_transition", AsyncMock()) as transition:
        await Process(world).drive(at(MON, 16))
    transition.assert_not_awaited()
    assert world.markers[KEY] == MON.isoformat()


async def test_a_restart_after_0800_leaves_the_marker_alone(world):
    await Process(world).drive(at(MON, 8))
    with patch.object(sc, "_pcf_mark_done", AsyncMock()) as mark:
        await Process(world).drive(at(MON, 11))
    mark.assert_not_awaited()


async def test_how_often_the_sweep_runs_across_a_restart(world):
    await Process(world).drive(at(MON, 8))
    await Process(world).drive(at(MON, 11))
    assert world.sweeps == 2            # legacy: the done flag lived in the process


# -- which days: a whole year, the market-day answer both ways ---------------------
YEAR_HOLIDAYS = {date(2027, 1, 26), date(2027, 3, 22), date(2027, 8, 15), date(2027, 11, 5)}
OPEN_SATURDAY = date(2027, 2, 6)          # operator date row
CLOSED_WEEKDAY = date(2027, 2, 9)         # operator date row
SPECIAL_SUNDAY = date(2027, 11, 7)        # Muhurat-style special session
EXTRA_DAY = date(2027, 7, 3)              # market.extra_trading_days, a Saturday


async def year_verdicts(days):
    return {d: await sc._draft_sweep_is_trading_day(d) for d in days}


async def test_the_market_days_of_a_year(calendar_world, monkeypatch):
    from backend.api.helpers import exchange_clock_holidays as ech
    from backend.shared.helpers import date_time_utils as dtu
    db, specials, holidays = calendar_world
    holidays |= YEAR_HOLIDAYS
    monkeypatch.setattr(ech, "_HOLIDAYS", {"NSE": frozenset(holidays), "MCX_FULL": frozenset()})
    monkeypatch.setattr(dtu, "_parse_extra_trading_days", lambda: {EXTRA_DAY})
    db += [_row(OPEN_SATURDAY), _row(CLOSED_WEEKDAY, is_open=False)]
    specials.append({"date": SPECIAL_SUNDAY, "start": dtime(18, 0), "end": dtime(19, 0),
                     "exchange": "NSE"})
    days = [date(2027, 1, 1) + timedelta(days=n) for n in range(365)]
    got = await year_verdicts(days)
    opened = {OPEN_SATURDAY, SPECIAL_SUNDAY, EXTRA_DAY}
    closed = YEAR_HOLIDAYS | {CLOSED_WEEKDAY}
    assert got == {d: d in opened or (d.weekday() < 5 and d not in closed) for d in days}
