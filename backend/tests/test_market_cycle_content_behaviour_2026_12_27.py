"""Behaviour carried over from the retired content loop and status tick, asserted on
the tasks: give-up digest, quota, retries, outlook ordering, send failures, the
Claude gate. Only the calls below the task bodies are mocked."""
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_start as ds
from backend.api.algo import market_cycle as ev
from backend.api.algo.market_cycle_types import Cycle
from backend.api.background_tasks import market_content as mc
from backend.api.background_tasks import session_cycle as sc
from backend.tests.market_cycle_helpers import DAY, Clock, make_engine, row, tick, when

pytestmark = pytest.mark.asyncio

CONTENT = ("content_market", "content_news", "content_outlook", "content_digest")


class Env:
    """`ai` = outcomes of successive market attempts; rows/markers follow success."""

    def __init__(self, *, ai=(True,), quota=False, gate=False, row_by=None):
        self.ai, self.quota_on_fail, self.gate = list(ai), quota, gate
        self.row_by, self.outlook, self.news, self.blocked = row_by, False, False, False
        self.gave_up = False

    async def _market(self):
        ok = self.ai.pop(0) if len(self.ai) > 1 else self.ai[0]
        if ok:
            self.row_by = "ai"
        return ok

    async def _outlook(self):
        self.outlook = True
        return True

    async def _news(self):
        self.news = True
        return True

    async def _note(self):
        self.blocked = self.quota_on_fail
        return self.blocked

    async def _digest(self):
        self.row_by = "digest"
        return True

    async def _market_stale(self):
        return not self.row_by

    async def _digest_only(self, _done):
        return self.row_by == "digest"

    async def _outlook_stale(self):
        return not self.outlook

    async def _news_stale(self):
        return not self.news

    async def _giveup(self, *a, **k):
        self.gave_up = True

    async def _marker(self, _key):
        if _key == mc._GIVEUP_MARKER_KEY:
            return DAY if self.gave_up else None
        return DAY if self.news and _key.startswith("news.") else None

    async def _gate(self, *a, **k):
        return self.gate

    def __enter__(self):
        self.m = {"market": AsyncMock(side_effect=self._market),
                  "outlook": AsyncMock(side_effect=self._outlook),
                  "digest": AsyncMock(side_effect=self._digest), "giveup": AsyncMock(side_effect=self._giveup)}
        self.ps = [
            patch.object(ev, "_is_prod", return_value=True),
            patch.object(cal, "refresh_schedule", AsyncMock()),
            patch.object(mc, "timestamp_indian", lambda: self.eng.clock.now),
            patch.object(mc, "_market_needs_refresh_today", self._market_stale),
            patch.object(mc, "_outlook_needs_refresh_today", self._outlook_stale),
            patch("backend.api.routes.news._news_needs_reset_today", self._news_stale),
            patch.object(ds, "marker_date", self._marker),
            patch.object(mc, "_perform_market_refresh_once", self.m["market"]),
            patch.object(mc, "_perform_outlook_refresh_once", self.m["outlook"]),
            patch.object(mc, "_perform_news_refresh_once", self._news),
            patch.object(mc, "_daily_content_note_quota_failure", self._note),
            patch.object(mc, "_daily_content_quota_blocked_today", lambda: self.blocked),
            patch.object(mc, "_publish_market_digest", self.m["digest"]),
            patch.object(mc, "_dc_market_digest_only", self._digest_only),
            patch.object(mc, "_dc_giveup", self.m["giveup"]),
            patch("backend.api.background_tasks.claude_market.claude_gate_active", self._gate),
        ]
        for p in self.ps:
            p.start()
        full = market_cycle.engine().cycle
        only = Cycle("c")
        only.stage("0530-all-start", at=ds.start.at, until=ds.start.until)
        for k in CONTENT:
            only.tasks[k] = full.tasks[k]
        self.eng = make_engine(only)
        return self

    def __exit__(self, *a):
        for p in self.ps:
            p.stop()

    async def at(self, hour, minute=0):
        await tick(self.eng, when(hour, minute), passes=4)


async def test_success_needs_no_retry_digest_or_alert():
    with Env() as e:
        for h in (6, 7, 9):
            await e.at(h)
    assert (e.m["market"].await_count, e.m["outlook"].await_count) == (1, 1)
    e.m["digest"].assert_not_awaited()
    e.m["giveup"].assert_not_awaited()


async def test_transient_failure_retries_every_30_minutes_without_an_early_digest():
    with Env(ai=(False, True)) as e:
        await e.at(6)
        await e.at(6, 29)
        assert e.m["market"].await_count == 1
        e.m["digest"].assert_not_awaited()
        e.m["outlook"].assert_not_awaited()          # waits for market and news
        await e.at(6, 31)
    assert (e.m["market"].await_count, e.m["outlook"].await_count) == (2, 1)
    e.m["digest"].assert_not_awaited()


async def test_quota_block_is_one_call_then_one_digest_and_one_giveup():
    with Env(ai=(False,), quota=True) as e:
        for h, m in ((6, 0), (6, 31), (7, 30), (8, 30), (12, 0)):
            await e.at(h, m)
    assert e.m["market"].await_count == 1
    e.m["digest"].assert_awaited_once()
    e.m["giveup"].assert_awaited_once()
    e.m["outlook"].assert_not_awaited()


async def test_failure_until_the_session_reset_stops_and_publishes_the_digest():
    with Env(ai=(False,)) as e:
        t = when(5, 30)
        while t <= when(10):
            await tick(e.eng, t, passes=2)
            t += (when(5, 45) - when(5, 30))
        calls = e.m["market"].await_count
        await e.at(11)
        assert e.m["market"].await_count == calls and row(e.eng, "content_market").status == "failed"
    e.m["digest"].assert_awaited_once()
    e.m["giveup"].assert_awaited_once()


async def test_a_digest_row_is_not_a_finished_report():
    with Env(row_by="digest") as e:
        await e.at(6)
    e.m["market"].assert_awaited_once()


async def test_claude_gate_holds_gemini_and_releases_on_the_next_pass():
    with Env(gate=True) as e:
        await e.at(6)
        e.m["market"].assert_not_awaited()
        e.gate = False
        await e.at(6, 1)
    e.m["market"].assert_awaited_once()


async def test_a_claude_row_today_is_done_without_gemini():
    with Env(row_by="claude") as e:
        await e.at(6)
    e.m["market"].assert_not_awaited()


class Report:
    def __init__(self, fails=0, active=True):
        self.marker, self.fails, self.active = None, fails, active
        self.send = AsyncMock(side_effect=self._send)

    async def _send(self, *a):
        if self.fails:
            self.fails -= 1
            raise RuntimeError("telegram")
        assert self.marker is None, "marker written before the send"

    async def run(self, minutes_after_six):
        async def mark(d):
            self.marker = d

        full = market_cycle.engine().cycle
        only = Cycle("s")
        only.stage("0530-all-start", at=ds.start.at, until=ds.start.until)
        only.tasks["market_status_report"] = full.tasks["market_status_report"]
        eng = make_engine(only, clock=Clock(when(6)))
        with patch.object(cal, "refresh_schedule", AsyncMock()), \
             patch.object(ds, "marker_date", AsyncMock(side_effect=lambda _k: self.marker)), \
             patch.object(sc, "_msr_mark_done", mark), \
             patch.object(sc, "_market_status_agent_is_active", AsyncMock(return_value=self.active)), \
             patch("backend.api.algo.actions_live._action_live_send_market_status", self.send), \
             patch("backend.shared.helpers.utils.is_engine_idle", return_value=False):
            for m in minutes_after_six:
                await tick(eng, when(6, m))
        return eng


async def test_status_report_failed_send_is_retried_and_marked_only_after_success():
    r = Report(fails=1)
    await r.run([0, 1, 6, 12])
    assert r.send.await_count == 2 and r.marker == DAY


async def test_status_report_retry_budget_is_bounded():
    r = Report(fails=99)
    eng = await r.run(range(0, 40, 6))
    assert r.send.await_count == 3 and r.marker is None
    assert row(eng, "market_status_report").status == "failed"


async def test_status_report_paused_marks_done_without_sending():
    r = Report(active=False)
    await r.run([0])
    r.send.assert_not_awaited()
    assert r.marker == DAY
