"""Daily content cycle: give-up alert (one per IST day), Gemini quota
classification, quota-blocked retry suppression, outlook endpoint status."""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from unittest.mock import AsyncMock, patch

import pytest

from backend.api import background as bg
from backend.shared.helpers import genai_api


class _Err(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


@pytest.fixture
def store(monkeypatch):
    """Dict-backed settings (survives a simulated restart: same dict)."""
    d: dict = {}
    import backend.shared.helpers.settings as st
    monkeypatch.setattr(st, "get_string", lambda k, default="": d.get(k, default))

    async def _set(k, v, **kw):
        d[k] = v
    monkeypatch.setattr(st, "set_string", _set)
    genai_api._LAST_FAILURE["kind"] = None
    yield d
    genai_api._LAST_FAILURE["kind"] = None


class TestClassify:
    def test_quota(self):
        assert genai_api.classify_genai_error(_Err("x", 429)) == "quota_exhausted"
        assert genai_api.classify_genai_error(
            Exception("429 RESOURCE_EXHAUSTED quota")) == "quota_exhausted"

    def test_server_and_other(self):
        assert genai_api.classify_genai_error(_Err("boom", 503)) == "server_overloaded"
        assert genai_api.classify_genai_error(ValueError("nope")) == "other"

    def test_get_market_update_records_kind_keeps_none_contract(self):
        with patch.object(genai_api, "is_enabled", return_value=True), \
             patch.object(genai_api, "_get_portfolio_details", side_effect=_Err("q", 429)):
            assert genai_api.get_market_update(strict=True) is None
        assert genai_api.last_genai_failure() == "quota_exhausted"


class TestGiveUpAlert:
    def test_message_has_failed_items_days_and_quota_hint(self):
        msg, days = bg._build_daily_content_giveup_message(
            False, True, False, date(2026, 12, 15),
            date(2026, 12, 3), date(2026, 12, 3), "quota_exhausted")
        assert days == 12
        assert "market, outlook" in msg and "news" not in msg.split("not generated")[0]
        assert "aistudio.google.com/rate-limit" in msg

    @pytest.mark.asyncio
    async def test_exactly_one_alert_per_day_across_restart(self, store):
        genai_api._LAST_FAILURE["kind"] = "quota_exhausted"
        with patch.object(bg, "_daily_content_last_success_dates",
                          new=AsyncMock(return_value=(date(2026, 12, 3), None))), \
             patch.object(bg.logger, "critical") as crit:
            assert await bg._daily_content_giveup_alert(False, True, False) is True
            assert await bg._daily_content_giveup_alert(False, True, False) is False
        crit.assert_called_once()
        extra = crit.call_args.kwargs["extra"]
        assert extra["alert_event"] == "daily_content_giveup"
        assert extra["source_type"] == "process"
        assert extra["source_name"] == "Daily content refresh"
        assert extra["action_required"] is True
        assert extra["genai_error_class"] == "quota_exhausted"

    @pytest.mark.asyncio
    async def test_cycle_giveup_emits_alert(self, store):
        with patch.object(bg, "_market_needs_refresh_today", new=AsyncMock(return_value=True)), \
             patch.object(bg, "_perform_market_refresh_once", new=AsyncMock(return_value=False)), \
             patch("backend.api.routes.news._news_needs_reset_today", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_attempt_outlook_refresh_if_ready", new=AsyncMock(return_value=False)), \
             patch("backend.api.routes.news._perform_news_retention_purge_once", new=AsyncMock()), \
             patch.object(bg, "timestamp_indian", return_value=datetime(2026, 12, 15, 8, 30)), \
             patch.object(bg, "_daily_content_giveup_alert", new=AsyncMock()) as alert, \
             patch.object(bg, "_daily_content_generation_enabled", return_value=True):
            await bg._daily_content_refresh_cycle()
        alert.assert_awaited_once_with(False, True, False)


class TestQuotaRetrySuppression:
    def _patches(self, market_mock, now_hour=5):
        return [
            patch.object(bg, "_market_needs_refresh_today", new=AsyncMock(return_value=True)),
            patch.object(bg, "_perform_market_refresh_once", new=market_mock),
            patch("backend.api.routes.news._news_needs_reset_today", new=AsyncMock(return_value=False)),
            patch.object(bg, "_attempt_outlook_refresh_if_ready", new=AsyncMock(return_value=False)),
            patch("backend.api.routes.news._perform_news_retention_purge_once", new=AsyncMock()),
            patch.object(bg, "timestamp_indian", return_value=datetime(2026, 12, 15, now_hour, 30)),
            patch.object(bg, "_daily_content_giveup_alert", new=AsyncMock()),
            patch.object(bg, "_daily_content_generation_enabled", return_value=True),
        ]

    async def _run(self, market_mock, sleep_mock, hour=5):
        from contextlib import ExitStack
        with ExitStack() as es:
            for p in self._patches(market_mock, hour):
                es.enter_context(p)
            es.enter_context(patch("asyncio.sleep", new=sleep_mock))
            await bg._daily_content_refresh_cycle()

    @pytest.mark.asyncio
    async def test_quota_one_attempt_then_blocked_across_restart(self, store):
        async def _fail():
            genai_api._LAST_FAILURE["kind"] = "quota_exhausted"
            return False
        market = AsyncMock(side_effect=_fail)
        sleep = AsyncMock()
        await self._run(market, sleep)
        assert market.await_count == 1
        sleep.assert_not_awaited()  # gave up at once, no 30-min loop
        assert store[bg._QUOTA_BLOCK_MARKER_KEY] == "2026-12-15"
        # simulated restart / redeploy same IST day: no further Gemini call
        genai_api._LAST_FAILURE["kind"] = None
        await self._run(market, sleep)
        assert market.await_count == 1
        # next IST day tries again
        store[bg._QUOTA_BLOCK_MARKER_KEY] = "2026-12-14"
        await self._run(market, sleep)
        assert market.await_count == 2

    @pytest.mark.asyncio
    async def test_non_quota_failure_keeps_30min_retries(self, store):
        calls = {"n": 0}

        async def _fail():
            calls["n"] += 1
            genai_api._LAST_FAILURE["kind"] = "other"
            return False
        sleeps = {"n": 0}

        async def _sleep(_s):
            sleeps["n"] += 1
        # hour stays 5 until 3 sleeps happened, then 8 => give up
        market = AsyncMock(side_effect=_fail)
        from contextlib import ExitStack
        with ExitStack() as es:
            for p in self._patches(market)[:5] + self._patches(market)[6:]:
                es.enter_context(p)
            es.enter_context(patch.object(
                bg, "timestamp_indian",
                side_effect=lambda: datetime(2026, 12, 15, 5 if sleeps["n"] < 3 else 8, 30)))
            es.enter_context(patch("asyncio.sleep", new=_sleep))
            await bg._daily_content_refresh_cycle()
        assert calls["n"] == 4 and sleeps["n"] == 3


class TestOutlookStatus:
    def _resp(self, cycle, content="real"):
        from backend.api.schemas import MarketOutlookResponse
        return MarketOutlookResponse(content=content, cycle_date=cycle, refreshed_at="r")

    def test_ok_today(self):
        from backend.api.routes.market import compute_outlook_status as c
        r = c(self._resp("2026-12-15"), datetime(2026, 12, 15, 12, 0))
        assert (r.status, r.unavailable_days) == ("ok", None)

    def test_pending_before_window_closes(self):
        from backend.api.routes.market import compute_outlook_status as c
        r = c(self._resp("2026-12-14"), datetime(2026, 12, 15, 6, 0))
        assert (r.status, r.unavailable_days) == ("pending", None)

    def test_unavailable_after_window(self):
        from backend.api.routes.market import compute_outlook_status as c
        r = c(self._resp("2026-12-03"), datetime(2026, 12, 15, 12, 0))
        assert (r.status, r.unavailable_days) == ("unavailable", 12)
        r = c(self._resp("2026-12-03"), datetime(2026, 12, 15, 6, 0))
        assert r.unavailable_days == 11

    def test_placeholder_is_never_generated(self):
        from backend.api.routes.market import compute_outlook_status as c, _OUTLOOK_UNAVAILABLE
        r = c(self._resp("2026-12-15", _OUTLOOK_UNAVAILABLE), datetime(2026, 12, 15, 12, 0))
        assert (r.status, r.unavailable_days) == ("unavailable", None)
        r = c(self._resp("2026-12-15", _OUTLOOK_UNAVAILABLE), datetime(2026, 12, 15, 6, 0))
        assert r.status == "pending"
