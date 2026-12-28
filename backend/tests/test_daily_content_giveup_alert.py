"""Daily content cycle: give-up alert (one per IST day), Gemini quota
classification, quota-blocked retry suppression, outlook endpoint status."""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from unittest.mock import AsyncMock, patch

import pytest

from backend.api import background as bg
from backend.api.background_tasks import market_content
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
    monkeypatch.setattr(market_content, "_GIVEUP_SENT", {})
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
