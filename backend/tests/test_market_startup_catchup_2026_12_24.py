"""#48(b): prod startup at ANY hour generates the market summary / outlook when
today has no AI-generated row (a digest does not count); single flight, quota
block honoured, never on dev, one attempt per start, no second give-up alert."""
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api import background as bg
from backend.api.background_tasks import market_content as mc
from backend.api.background_tasks import market_startup_catchup as cu


def _at(h, m=0):
    return datetime(2026, 12, 24, h, m, tzinfo=ZoneInfo("Asia/Kolkata"))


class Env:
    """Patches every collaborator; returns mocks for assertions."""

    def __init__(self, hour, *, row=(True, "ai"), outlook_needed=False, prod=True,
                 quota_blocked=False, market_ok=True, outlook_ok=True, gate=False):
        self.hour = hour
        self.m = {
            "row": AsyncMock(return_value=row),
            "outlook_needed": AsyncMock(return_value=outlook_needed),
            "market": AsyncMock(return_value=market_ok),
            "outlook": AsyncMock(return_value=outlook_ok),
            "news": AsyncMock(return_value=True),
            "note": AsyncMock(return_value=False),
            "digest": AsyncMock(return_value=True),
            "digest_only": AsyncMock(return_value=True),
            "giveup": AsyncMock(),
        }
        self.prod, self.quota, self.gate = prod, quota_blocked, gate

    def __enter__(self):
        m = self.m
        self.ps = [
            patch.object(mc, "_market_row_today_info", m["row"]),
            patch.object(mc, "_outlook_needs_refresh_today", m["outlook_needed"]),
            patch.object(mc, "_perform_market_refresh_once", m["market"]),
            patch.object(mc, "_perform_outlook_refresh_once", m["outlook"]),
            patch.object(mc, "_dc_news_step", m["news"]),
            patch.object(mc, "_daily_content_note_quota_failure", m["note"]),
            patch.object(mc, "_publish_market_digest", m["digest"]),
            patch.object(mc, "_dc_market_digest_only", m["digest_only"]),
            patch.object(mc, "_dc_giveup", m["giveup"]),
            patch.object(mc, "_daily_content_generation_enabled", return_value=self.prod),
            patch.object(mc, "_daily_content_quota_blocked_today", return_value=self.quota),
            patch.object(cu, "timestamp_indian", return_value=_at(self.hour)),
            patch("backend.api.background_tasks.claude_market.claude_gate_active",
                  new=AsyncMock(return_value=self.gate)),
        ]
        for p in self.ps:
            p.start()
        return self.m

    def __exit__(self, *a):
        for p in self.ps:
            p.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("hour", [2, 14, 22])
async def test_no_ai_row_today_triggers_generation_at_any_hour(hour):
    with Env(hour, row=(False, None), outlook_needed=True) as m:
        await cu.startup_catchup_once()
    m["market"].assert_awaited_once()
    m["outlook"].assert_awaited_once()
    m["giveup"].assert_not_awaited()


@pytest.mark.asyncio
async def test_digest_only_day_still_triggers_ai_attempt():
    with Env(14, row=(True, "digest"), outlook_needed=True) as m:
        await cu.startup_catchup_once()
    m["market"].assert_awaited_once()


@pytest.mark.asyncio
async def test_everything_present_generates_nothing():
    with Env(14, row=(True, "ai"), outlook_needed=False) as m:
        await cu.startup_catchup_once()
    m["market"].assert_not_awaited()
    m["outlook"].assert_not_awaited()
    m["news"].assert_not_awaited()


@pytest.mark.asyncio
async def test_only_outlook_missing_skips_market_call():
    with Env(14, row=(True, "ai"), outlook_needed=True) as m:
        await cu.startup_catchup_once()
    m["market"].assert_not_awaited()
    m["outlook"].assert_awaited_once()


@pytest.mark.asyncio
async def test_quota_blocked_day_still_retries_on_restart():
    """A restart on a quota-blocked day with no AI row retries the chain (Gemini, then the
    backup provider inside the same call), as if the server had been down for the window."""
    with Env(14, row=(True, "digest"), outlook_needed=True, quota_blocked=True) as m:
        await cu.startup_catchup_once()
    m["market"].assert_awaited_once()
    m["outlook"].assert_awaited_once()


@pytest.mark.asyncio
async def test_dev_never_generates():
    with Env(14, row=(False, None), outlook_needed=True, prod=False) as m:
        await cu.startup_catchup_once()
    m["market"].assert_not_awaited()
    m["row"].assert_not_awaited()


@pytest.mark.asyncio
async def test_claude_gate_active_skips_market_generation():
    with Env(14, row=(False, None), outlook_needed=False, gate=True) as m:
        await cu.startup_catchup_once()
    m["market"].assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_afternoon_attempt_is_single_then_digest_and_one_giveup():
    with Env(14, row=(False, None), outlook_needed=True, market_ok=False) as m:
        await cu.startup_catchup_once()
    m["market"].assert_awaited_once()          # no loop
    m["outlook"].assert_not_awaited()          # outlook needs an AI market
    m["digest"].assert_awaited_once()          # give-up point: digest published
    m["giveup"].assert_awaited_once()          # marker-deduped inside _dc_giveup


@pytest.mark.asyncio
async def test_failed_pre_dawn_attempt_publishes_no_digest_and_no_alert():
    with Env(2, row=(False, None), outlook_needed=True, market_ok=False) as m:
        await cu.startup_catchup_once()
    m["market"].assert_awaited_once()
    m["digest"].assert_not_awaited()
    m["giveup"].assert_not_awaited()


@pytest.mark.asyncio
async def test_quota_failure_after_dawn_goes_to_giveup_path():
    with Env(10, row=(False, None), market_ok=False) as m:
        m["note"].return_value = True
        await cu.startup_catchup_once()
    m["digest"].assert_awaited_once()
    m["giveup"].assert_awaited_once()


@pytest.mark.asyncio
async def test_giveup_alert_not_resent_same_day():
    """The real alert function dedups on its IST-day marker."""
    store = {mc._GIVEUP_MARKER_KEY: "2026-12-24"}
    with patch("backend.shared.helpers.settings.get_string", lambda k, d="": store.get(k, d)), \
         patch.object(mc, "timestamp_indian", return_value=_at(14)):
        assert await mc._daily_content_giveup_alert(False, True, False) is False


@pytest.mark.asyncio
async def test_spawn_is_single_flight():
    ran = []

    async def _slow():
        ran.append(1)

    inflight = MagicMock()
    inflight.done.return_value = False
    with patch.object(mc, "_DAILY_CONTENT_TASK", inflight), \
         patch.object(cu, "startup_catchup_once", _slow):
        cu.spawn_startup_catchup()
    assert ran == []


@pytest.mark.asyncio
async def test_task_market_out_of_window_runs_catchup_not_cycle():
    row = MagicMock(content="old", cycle_date="2026-12-23")
    with patch.object(bg, "_load_market_from_db", new=AsyncMock(return_value=row)), \
         patch.object(bg, "timestamp_indian", return_value=_at(14)), \
         patch.object(mc, "timestamp_indian", return_value=_at(14)), \
         patch.object(cu, "spawn_startup_catchup") as sp, \
         patch.object(bg, "_spawn_daily_content_refresh") as cycle:
        await bg._task_market({})
    sp.assert_called_once()
    cycle.assert_not_called()
