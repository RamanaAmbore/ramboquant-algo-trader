"""Restart of the 0530-all-start content tasks through the market cycle (#48 rules as
amended by section I: run what never started; a terminal failure stays)."""
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle as cyc
from backend.api.algo import market_cycle_calendar as cal
from backend.api.algo import market_cycle_start as ds
from backend.api.algo import market_cycle as ev
from backend.api.background_tasks import market_content as mc
from backend.tests.market_cycle_helpers import in_cycle, DAY, make_engine, row, tick, when

pytestmark = pytest.mark.asyncio


class Env:
    def __init__(self, *, ai=False, news=True, outlook=False, prod=True, quota=False,
                 market_ok=True, gate=False, row_by="ai", today=DAY):
        self.f = {"market": ai, "news": news, "outlook": outlook}
        self.row_by, self.prod, self.quota, self.gate, self.today = row_by, prod, quota, gate, today
        self.gave_up = False

        async def giveup(*a, **k):
            self.gave_up = True

        async def digest(*a, **k):
            self.row_by = "digest"
            return True

        def eff(flag, ok):
            async def _run(*a, **k):
                if ok:
                    self.f[flag] = True
                    if flag == "market":
                        self.row_by = "ai"
                return ok
            return AsyncMock(side_effect=_run)

        self.m = {"market": eff("market", market_ok), "outlook": eff("outlook", True),
                  "news": eff("news", True), "note": AsyncMock(return_value=False),
                  "digest": AsyncMock(side_effect=digest),
                  "giveup": AsyncMock(side_effect=giveup),
                  "purge": AsyncMock()}

    async def _market_stale(self):
        return not (self.f["market"] or self.row_by == "digest")

    async def _digest_only(self, _done):
        return self.row_by == "digest"

    async def _outlook_stale(self):
        return not self.f["outlook"]

    async def _news_stale(self):
        return not self.f["news"]

    async def _marker(self, key):
        if key == mc._GIVEUP_MARKER_KEY:
            return self.today if self.gave_up else None
        return self.today if key.startswith("news.") and self.f["news"] else None

    def __enter__(self):
        m = self.m
        self.ps = [
            patch.object(mc, "_market_needs_refresh_today", self._market_stale),
            patch.object(mc, "_outlook_needs_refresh_today", self._outlook_stale),
            patch("backend.api.routes.news._news_needs_reset_today", self._news_stale),
            patch.object(ds, "marker_date", self._marker),
            patch.object(mc, "_perform_market_refresh_once", m["market"]),
            patch.object(mc, "_perform_outlook_refresh_once", m["outlook"]),
            patch.object(mc, "_perform_news_refresh_once", m["news"]),
            patch.object(mc, "_dc_retention_purge_step", m["purge"]),
            patch.object(mc, "_daily_content_note_quota_failure", m["note"]),
            patch.object(mc, "_publish_market_digest", m["digest"]),
            patch.object(mc, "_dc_market_digest_only", self._digest_only),
            patch.object(mc, "_dc_giveup", m["giveup"]),
            patch.object(mc, "_daily_content_quota_blocked_today", return_value=self.quota),
            patch.object(ev, "_is_prod", return_value=self.prod),
            patch.object(cal, "refresh_schedule", AsyncMock()),
            patch.object(mc, "timestamp_indian", lambda: self.eng.clock.now),
            patch("backend.api.background_tasks.claude_market.claude_gate_active",
                  new=AsyncMock(return_value=self.gate)),
        ]
        for p in self.ps:
            p.start()
        full = cyc.engine().cycle
        only = in_cycle("content")            # calendar / status report are covered elsewhere
        b = only.stage("0530-all-start", at=ds.start.at, until=ds.start.until)
        for k, a in full.tasks.items():
            if k.startswith("content_"):
                only.tasks[k] = a
        assert b.key == "0530-all-start"
        self.eng = make_engine(only)
        return self

    def __exit__(self, *a):
        for p in self.ps:
            p.stop()

    async def restart(self, hour, minute=0):
        await tick(self.eng, when(hour, minute), passes=4, boot=True)


@pytest.mark.parametrize("hour", [6, 14, 22])
async def test_no_ai_row_today_triggers_generation_at_any_hour_after_day_start(hour):
    with Env() as e:
        await e.restart(hour)
    e.m["market"].assert_awaited_once()
    e.m["outlook"].assert_awaited_once()
    e.m["giveup"].assert_not_awaited()


async def test_before_day_start_nothing_runs():
    with Env() as e:
        await e.restart(2)
        assert row(e.eng, "content_market").status == "pending"
    e.m["market"].assert_not_awaited()


async def test_digest_only_day_still_triggers_ai_attempt():
    with Env(row_by="digest") as e:
        await e.restart(14)
    e.m["market"].assert_awaited_once()


async def test_everything_present_generates_nothing():
    with Env(ai=True, news=True, outlook=True) as e:
        await e.restart(14)
    for k in ("market", "outlook", "news", "digest", "giveup"):
        e.m[k].assert_not_awaited()


async def test_the_start_stage_does_not_purge_news():
    with Env(news=True) as e:
        await e.restart(14)
    e.m["news"].assert_not_awaited()
    e.m["purge"].assert_not_awaited()          # its own maintenance task (#136)


async def test_only_outlook_missing_skips_market_call():
    with Env(ai=True) as e:
        await e.restart(14)
    e.m["market"].assert_not_awaited()
    e.m["outlook"].assert_awaited_once()


async def test_quota_blocked_day_still_retries_on_restart():
    with Env(row_by="digest", quota=True) as e:
        await e.restart(14)
    e.m["market"].assert_awaited_once()
    e.m["outlook"].assert_awaited_once()


async def test_dev_never_generates():
    with Env(prod=False) as e:
        await e.restart(14)
        assert row(e.eng, "content_market").status == "skipped"
    e.m["market"].assert_not_awaited()


async def test_claude_gate_active_skips_market_generation():
    with Env(gate=True) as e:
        await e.restart(14)
    e.m["market"].assert_not_awaited()


async def test_failed_afternoon_attempt_is_single_then_digest_and_one_giveup():
    with Env(market_ok=False) as e:
        await e.restart(14)
        await e.restart(15)              # a second restart: terminal failure stays
    e.m["market"].assert_awaited_once()
    e.m["outlook"].assert_not_awaited()
    e.m["digest"].assert_awaited_once()
    e.m["giveup"].assert_awaited()


async def test_failed_early_attempt_retries_after_30_minutes_and_no_early_digest():
    with Env(market_ok=False) as e:
        await e.restart(6)
        await tick(e.eng, when(6, 10))
        e.m["market"].assert_awaited_once()
        e.m["digest"].assert_not_awaited()
        await tick(e.eng, when(6, 40))
    assert e.m["market"].await_count == 2
    e.m["giveup"].assert_not_awaited()


async def test_giveup_alert_not_resent_same_day():
    store = {mc._GIVEUP_MARKER_KEY: "2026-12-24"}
    with patch("backend.shared.helpers.settings.get_string", lambda k, d="": store.get(k, d)), \
         patch.object(mc, "timestamp_indian", return_value=when(14, day=date(2026, 12, 24))):
        assert await mc._daily_content_giveup_alert(False, True, False) is False


async def test_outlook_hitting_quota_is_not_called_again_all_day():
    with Env(ai=True) as e:
        blocked = []

        async def fail():
            blocked.append(1)
            return False

        e.m["outlook"].side_effect = fail
        e.m["note"].return_value = True
        with patch.object(mc, "_daily_content_quota_blocked_today", lambda: bool(blocked)):
            for hour, minute in ((6, 0), (6, 31), (14, 0)):
                await tick(e.eng, when(hour, minute), passes=3)
    e.m["outlook"].assert_awaited_once()


@pytest.mark.parametrize("hour,calls", [(6, 1), (14, 2)])   # in the window the block holds
async def test_only_a_late_restart_retries_a_persisted_quota_blocked_row(hour, calls):
    with Env(market_ok=False) as e:
        blocked = []
        e.m["note"].return_value = True

        async def fail(*a, **k):
            blocked.append(1)
            return False

        e.m["market"].side_effect = fail
        with patch.object(mc, "_daily_content_quota_blocked_today", lambda: bool(blocked)):
            await tick(e.eng, when(6), passes=3)
            assert row(e.eng, "content_market").status == "not_applicable"
            restarted = make_engine(e.eng.cycle, clock=e.eng.clock, store=e.eng.store)
            await tick(restarted, when(hour, 10), boot=True)
            await tick(restarted, when(hour, 11))
    assert e.m["market"].await_count == calls
