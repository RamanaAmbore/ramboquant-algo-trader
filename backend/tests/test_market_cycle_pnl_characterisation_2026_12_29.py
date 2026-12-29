"""S6 (#138): what the daily P&L sync does, when. Written and first run against the legacy
scheduler (the 05:30 spawn and its session-roll gate); only the adapter `drive` and the
expectations marked CHANGED differ after the market cycle took over."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import entry_baseline_reconcile as ebr
from backend.api.background_tasks import pnl_sync as ps
from backend.api.background_tasks import pnl_sync_guard as guard
from backend.api.background_tasks import session_cycle as sc

pytestmark = pytest.mark.asyncio

IST = ZoneInfo("Asia/Kolkata")
DAY = date(2026, 12, 28)                       # a Monday


def at(h, m=0, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=IST)


@dataclass
class Day:
    """What one day did. `script` maps a step to the results of its successive runs."""
    script: dict = field(default_factory=dict)
    marker_at: "datetime | None" = field(default_factory=lambda: at(8))
    events: list = field(default_factory=list)          # (datetime, step)
    now: datetime = None

    def record(self, name: str) -> bool:
        self.events.append((self.now, name))
        left = self.script.get(name)
        return left.pop(0) if left else True

    def names(self):
        return [n for _, n in self.events]

    def times(self, name):
        return [t.strftime("%H:%M") for t, n in self.events if n == name]

    def first(self, name):
        return self.names().index(name)


def step_name(argv):
    line = " ".join(argv)
    if "kite_console_pnl_sync" in line:
        return "kite"
    return "derive" if "derive-pnl" in line else "dhan"


def fakes(world: Day, stack: ExitStack):
    async def step(label, argv, *, root, timeout_s=None):
        return world.record(step_name(argv))

    async def baseline():
        world.record("baseline")

    async def gap():
        world.record("gap")

    async def stale():
        world.record("stale")

    async def marker():
        m = world.marker_at
        return m.date() if m and world.now >= m else None

    for p in (patch.object(ps, "_run_pnl_sync_step", step),
              patch.object(ebr, "run_entry_baseline_reconciliation", baseline),
              patch.object(ps, "_check_tradebook_month_coverage_gap", gap),
              patch.object(ps, "_check_pnl_sync_staleness", stale),
              patch.object(sc, "_pcf_marker_date", marker)):
        stack.enter_context(p)


class _DayOver(BaseException):
    pass


async def drive(world: Day, start: datetime) -> Day:
    """The legacy adapter: the 05:30 spawn's body, over a clock that its sleeps move."""
    world.now = start
    real_sleep = asyncio.sleep

    async def sleep(seconds, *a):
        world.now += timedelta(seconds=seconds)
        if world.now.date() > start.date() + timedelta(days=1):
            raise _DayOver
        await real_sleep(0)

    async def no_write(*a, **k):
        return None

    with ExitStack() as stack:
        fakes(world, stack)
        stack.enter_context(patch.object(ps, "timestamp_indian", lambda: world.now))
        stack.enter_context(patch("backend.shared.helpers.settings.set_string", no_write))
        stack.enter_context(patch.object(asyncio, "sleep", sleep))
        # the gate binds its default sleeper at import, so it is handed the fake one
        if await guard.wait_for_session_roll(lambda: world.now, sleep=sleep):
            await ps._daily_pnl_sync_cycle()
    return world


ALL = {"kite", "baseline", "gap", "dhan", "derive", "stale"}


async def test_a_healthy_day_runs_every_step_once_in_dependency_order():
    w = await drive(Day(), at(5, 30))
    assert sorted(w.names()) == sorted(ALL)
    assert w.first("kite") < w.first("baseline") and w.first("kite") < w.first("gap")
    assert w.first("dhan") < w.first("derive")
    assert w.first("stale") > max(w.first("kite"), w.first("dhan"))


async def test_nothing_starts_before_the_previous_close_marker():
    w = await drive(Day(marker_at=at(9, 40)), at(5, 30))
    assert min(t for t, _ in w.events) >= at(9, 40) and set(w.names()) == ALL


async def test_a_day_without_a_close_reset_runs_nothing():
    w = await drive(Day(marker_at=None), at(5, 30))
    assert w.events == []


async def test_a_start_after_the_deadline_runs_nothing():
    w = await drive(Day(), at(22, 5))
    assert w.events == []


async def test_kite_is_tried_five_times_half_an_hour_apart():
    w = await drive(Day(script={"kite": [False] * 9}), at(5, 30))
    assert w.times("kite") == ["08:00", "08:30", "09:00", "09:30", "10:00"]
    # the other sources never wait for the retries
    assert w.times("dhan") == ["08:00"] and w.times("derive") == ["08:00"]
    # gap check and staleness watchdog still happen when Kite failed
    assert w.names().count("gap") == 1 and w.names().count("stale") == 1
    assert w.first("stale") > max(i for i, n in enumerate(w.names()) if n == "kite")
    assert w.names().count("baseline") == 1


async def test_a_late_kite_success_stops_the_retries():
    w = await drive(Day(script={"kite": [False, False, True]}), at(5, 30))
    assert w.times("kite") == ["08:00", "08:30", "09:00"]
    assert w.names().count("baseline") == 2 and w.names().count("gap") == 1
    assert w.names().count("stale") == 1


async def test_a_failed_dhan_sync_is_not_retried():
    w = await drive(Day(script={"dhan": [False] * 9}), at(5, 30))
    assert w.names().count("dhan") == 1 and w.names().count("derive") == 1
    assert w.names().count("kite") == 1 and w.names().count("stale") == 1
