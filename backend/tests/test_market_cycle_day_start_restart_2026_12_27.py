"""Restart (self-heal) of the day_start content activities: the rules of the retired
startup catch-up (#48), now expressed through the market cycle."""
import asyncio
from datetime import date, datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import market_cycle as cyc
from backend.api.algo import market_cycle_day_start as ds  # noqa: F401  (registers the bucket)
from backend.api.background_tasks import market_content as mc

IST = ZoneInfo("Asia/Kolkata")


def _at(h, m=0):
    return datetime(2026, 12, 24, h, m, tzinfo=IST)


class Env:
    def __init__(self, *, ai=False, row_by="ai", row_today=None, news=True, outlook=False,
                 prod=True, quota=False, market_ok=True, outlook_ok=True, gate=False, note=False):
        self.f = {"market": ai, "news": news, "outlook": outlook}
        self.row_today = ai if row_today is None else row_today
        self.row_by, self.prod, self.quota, self.gate = row_by, prod, quota, gate

        def eff(name, ok, flag):
            async def _run(*a, **k):
                if ok:
                    self.f[flag] = True
                    if flag == "market":
                        self.row_today, self.row_by = True, "ai"
                return ok
            return AsyncMock(side_effect=_run)

        async def _news_step():
            self.f["news"] = True
            return True

        self.m = {
            "market": eff("market", market_ok, "market"),
            "outlook": eff("outlook", outlook_ok, "outlook"),
            "news": AsyncMock(side_effect=_news_step),
            "note": AsyncMock(return_value=note),
            "digest": AsyncMock(return_value=True),
            "digest_only": AsyncMock(return_value=True),
            "giveup": AsyncMock(),
        }

    async def _row(self):
        return self.row_today, self.row_by

    def __enter__(self):
        m = self.m

        async def outlook_needed():
            return not self.f["outlook"]

        async def news_needs_reset():
            return not self.f["news"]

        self.ps = [
            patch.object(mc, "_market_row_today_info", self._row),
            patch.object(mc, "_outlook_needs_refresh_today", outlook_needed),
            patch("backend.api.routes.news._news_needs_reset_today", news_needs_reset),
            patch.object(mc, "_perform_market_refresh_once", m["market"]),
            patch.object(mc, "_perform_outlook_refresh_once", m["outlook"]),
            patch.object(mc, "_dc_news_step", m["news"]),
            patch.object(mc, "_dc_retention_purge_step", AsyncMock()),
            patch.object(mc, "_daily_content_note_quota_failure", m["note"]),
            patch.object(mc, "_publish_market_digest", m["digest"]),
            patch.object(mc, "_dc_market_digest_only", m["digest_only"]),
            patch.object(mc, "_dc_giveup", m["giveup"]),
            patch.object(mc, "_daily_content_quota_blocked_today", return_value=self.quota),
            patch.object(ds, "get_string", return_value=""),
            patch.object(cyc, "_is_prod", return_value=self.prod),
            patch("backend.api.background_tasks.claude_market.claude_gate_active",
                  new=AsyncMock(return_value=self.gate)),
        ]
        for p in self.ps:
            p.start()
        cyc._STATES.clear(); cyc._ALERTED.clear()
        # only the content activities are under test (calendar_refresh is covered elsewhere)
        self._off = {k: cyc.ACTIVITIES.pop(k) for k in ("calendar_refresh", "market_status_report")
                     if k in cyc.ACTIVITIES}
        cyc._healed = False
        return self

    def __exit__(self, *a):
        for p in self.ps:
            p.stop()
        cyc.ACTIVITIES.update(self._off)
        cyc._STATES.clear()

    async def restart(self, hour, minute=0, *, passes=4):
        await cyc.self_heal(_at(hour, minute), stagger_s=0)
        for _ in range(passes):
            while cyc._TASKS:
                await asyncio.gather(*list(cyc._TASKS.values()), return_exceptions=True)
            await cyc.reconcile(_at(hour, minute))
        while cyc._TASKS:
            await asyncio.gather(*list(cyc._TASKS.values()), return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("hour", [6, 14, 22])
async def test_no_ai_row_today_triggers_generation_at_any_hour_after_day_start(hour):
    with Env(outlook=False) as e:
        await e.restart(hour)
    e.m["market"].assert_awaited_once()
    e.m["outlook"].assert_awaited_once()
    e.m["giveup"].assert_not_awaited()


@pytest.mark.asyncio
async def test_before_day_start_nothing_runs():
    with Env() as e:
        await e.restart(2)
        state = cyc.state_of("content_market")
    e.m["market"].assert_not_awaited()
    assert state == cyc.PENDING


@pytest.mark.asyncio
async def test_digest_only_day_still_triggers_ai_attempt():
    with Env(row_today=True, row_by="digest") as e:
        await e.restart(14)
    e.m["market"].assert_awaited_once()


@pytest.mark.asyncio
async def test_everything_present_generates_nothing():
    with Env(ai=True, news=True, outlook=True) as e:
        await e.restart(14)
    for k in ("market", "outlook", "news", "digest", "giveup"):
        e.m[k].assert_not_awaited()


@pytest.mark.asyncio
async def test_only_outlook_missing_skips_market_call():
    with Env(ai=True, outlook=False) as e:
        await e.restart(14)
    e.m["market"].assert_not_awaited()
    e.m["outlook"].assert_awaited_once()


@pytest.mark.asyncio
async def test_quota_blocked_day_still_retries_on_restart():
    with Env(row_today=True, row_by="digest", quota=True) as e:
        await e.restart(14)
    e.m["market"].assert_awaited_once()
    e.m["outlook"].assert_awaited_once()


@pytest.mark.asyncio
async def test_dev_never_generates():
    with Env(prod=False) as e:
        await e.restart(14)
        e.state = cyc.state_of("content_market")
    e.m["market"].assert_not_awaited()
    assert e.state == cyc.SKIPPED


@pytest.mark.asyncio
async def test_claude_gate_active_skips_market_generation():
    with Env(gate=True) as e:
        await e.restart(14)
    e.m["market"].assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_afternoon_attempt_is_single_then_digest_and_one_giveup():
    with Env(market_ok=False) as e:
        await e.restart(14)
    e.m["market"].assert_awaited_once()
    e.m["outlook"].assert_not_awaited()
    e.m["digest"].assert_awaited_once()
    e.m["giveup"].assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_early_attempt_publishes_no_digest_and_no_alert():
    with Env(market_ok=False) as e:
        await e.restart(6)
    e.m["market"].assert_awaited_once()
    e.m["digest"].assert_not_awaited()
    e.m["giveup"].assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_early_attempt_retries_after_30_minutes_before_session_reset():
    with Env(market_ok=False) as e:
        await e.restart(6)
        await cyc.reconcile(_at(6, 10))
        e.m["market"].assert_awaited_once()
        await cyc.reconcile(_at(6, 40))
        while cyc._TASKS:
            await asyncio.gather(*list(cyc._TASKS.values()), return_exceptions=True)
    assert e.m["market"].await_count == 2


@pytest.mark.asyncio
async def test_giveup_alert_not_resent_same_day():
    store = {mc._GIVEUP_MARKER_KEY: "2026-12-24"}
    with patch("backend.shared.helpers.settings.get_string", lambda k, d="": store.get(k, d)), \
         patch.object(mc, "timestamp_indian", return_value=_at(14)):
        assert await mc._daily_content_giveup_alert(False, True, False) is False


@pytest.mark.asyncio
async def test_task_market_only_hydrates_cache():
    from backend.api import background as bg
    row = AsyncMock()
    with patch.object(bg, "_load_market_from_db", new=AsyncMock(return_value=None)):
        await bg._task_market({})
    assert not hasattr(mc, "_spawn_daily_content_refresh")
    assert not hasattr(mc, "_daily_content_refresh_cycle")
