"""#48(a): the optional backup provider also covers the market OUTLOOK, with a
fail-closed portfolio-free prompt. All clients mocked; no network."""
from __future__ import annotations

import json
import re
from unittest.mock import patch

import httpx
import pytest

from backend.shared.helpers import genai_api
from backend.tests.test_market_resilience_2026_12_16 import (  # noqa: F401  (fixtures)
    PORTFOLIO_SENTINEL, SECRET, _Err, _mock_backup_http, backup_on, store,
)

MARKET_WITH_PORTFOLIO = "### Portfolio Highlights\nZZTESTSYM holding up 3%"


def _ok(request):
    return httpx.Response(200, json={"choices": [{"message": {"content": "### NSE/Nifty Outlook\nBackup body"}}]})


def _run(backup_context="- NIFTY 50: 24,000.00", exc=None):
    exc = exc or _Err("429 RESOURCE_EXHAUSTED", 429)
    with patch.object(genai_api, "is_enabled", return_value=True), \
         patch.object(genai_api, "genai"), \
         patch.object(genai_api, "_get_portfolio_details",
                      return_value=(PORTFOLIO_SENTINEL, ["ZZTESTSYM"])), \
         patch.object(genai_api, "_generate_with_fallback", side_effect=exc):
        return genai_api.get_market_outlook(
            MARKET_WITH_PORTFOLIO, ["Rupee steady", "Crude slips"], backup_context=backup_context)


def test_quota_then_backup_produces_outlook(backup_on, monkeypatch):
    reqs = _mock_backup_http(monkeypatch, _ok)
    out = _run()
    assert out and "Backup body" in out
    assert len(reqs) == 1
    assert genai_api.last_genai_failure() is None


def test_request_body_is_portfolio_free(backup_on, monkeypatch):
    reqs = _mock_backup_http(monkeypatch, _ok)
    _run()
    body = reqs[0].content.decode()
    assert PORTFOLIO_SENTINEL not in body and "ZZTESTSYM" not in body
    assert "Portfolio Highlights" not in body
    assert not re.search(r"portfolio|holding", body, re.I)
    assert "Rupee steady" in body
    assert "backup model" in json.loads(body)["messages"][1]["content"]
    assert "Gemini" not in json.loads(body)["messages"][1]["content"]


def test_failure_keeps_gemini_quota_class(backup_on, monkeypatch):
    _mock_backup_http(monkeypatch, lambda r: httpx.Response(500, text="boom"))
    assert _run() is None
    assert genai_api.last_genai_failure() == "quota_exhausted"


def test_no_context_means_no_backup_call(backup_on, monkeypatch):
    reqs = _mock_backup_http(monkeypatch, _ok)
    assert _run(backup_context=None) is None
    assert reqs == []


def test_disabled_backup_makes_no_call(backup_on, monkeypatch):
    backup_on["genai.backup_provider_enabled"] = False
    reqs = _mock_backup_http(monkeypatch, _ok)
    assert _run() is None
    assert reqs == []


def test_config_drift_fails_closed(backup_on, monkeypatch):
    cfg = dict(genai_api.ramboq_config)
    cfg["genai_outlook_system_msg"] += " Consider the user's holdings."
    monkeypatch.setattr(genai_api, "ramboq_config", cfg)
    reqs = _mock_backup_http(monkeypatch, _ok)
    assert _run() is None
    assert reqs == []


def test_builder_has_no_portfolio_parameter_and_real_config_is_clean():
    import inspect
    from backend.shared.helpers import genai_backup_outlook as m
    params = inspect.signature(m.build_backup_outlook_prompt).parameters
    assert not [p for p in params if "portfolio" in p.lower() or "market_report" in p.lower()]
    system, prompt = m.build_backup_outlook_prompt("now", "- NIFTY 50: 1", ["h1"])
    for t in (system, prompt):
        assert not re.search(r"portfolio|\{\{|holding", t, re.I)
    assert "NSE/Nifty Outlook" in prompt and "Sector & Stock Themes" in prompt


@pytest.mark.asyncio
async def test_outlook_refresh_passes_portfolio_free_backup_context():
    from unittest.mock import AsyncMock, MagicMock
    import sys
    from backend.api.background_tasks import market_content as _mc
    mc = sys.modules[_mc._perform_outlook_refresh_once.__module__]  # robust to module reloads in other tests
    seen = {}

    def _gen(market_content, headlines, backup_context=None):
        seen["ctx"] = backup_context
        return None

    async def _inline(fn, *a, **k):  # avoid the shared executor (shut down by other tests)
        return fn(*a, **k)

    news = MagicMock(items=[MagicMock(title="Rupee steady")])
    with patch.object(mc, "_run", _inline), \
         patch.object(mc, "_todays_market_report_content", new=AsyncMock(return_value="m")), \
         patch("backend.api.routes.news._build_news_response_from_db", new=AsyncMock(return_value=news)), \
         patch.object(mc, "_market_backup_context", new=AsyncMock(return_value="- NIFTY 50: 1")), \
         patch.object(genai_api, "get_market_outlook", side_effect=_gen):
        assert await _mc._perform_outlook_refresh_once() is False
    assert seen["ctx"] == "- NIFTY 50: 1"
