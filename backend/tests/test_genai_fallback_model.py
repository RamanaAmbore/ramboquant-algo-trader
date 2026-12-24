"""Backup Gemini model (genai.fallback_model, default gemini-3.5-flash-lite)
for the market update and outlook: used once on quota/overload only."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api import background as bg
from backend.shared.helpers import genai_api

_CFG = {
    "genai_system_msg": "sys", "genai_user_msg": "u {{PORTFOLIO_SYMBOLS}}",
    "genai_outlook_system_msg": "osys",
    "genai_outlook_user_msg": "o {{PORTFOLIO_SYMBOLS}} {{MARKET_REPORT}} {{RECENT_HEADLINES}}",
    "genai_model": "gemini-2.5-flash", "genai_temperature": 0.8,
    "genai_max_tokens": 8000, "market": "Market Report static",
}


class _Err(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


def _run(fn, side_effect, fallback="gemini-3.5-flash-lite", cfg=None):
    genai_api._LAST_FAILURE["kind"] = None
    with patch.object(genai_api, "is_enabled", return_value=True), \
         patch.object(genai_api, "genai"), \
         patch.object(genai_api, "secrets", {"gemini_api_key": "x"}), \
         patch.object(genai_api, "ramboq_config", cfg or dict(_CFG)), \
         patch.object(genai_api, "get_string", lambda k, d="": fallback), \
         patch.object(genai_api, "_get_portfolio_details", return_value=("(none)", [])), \
         patch.object(genai_api, "_generate_content", side_effect=side_effect) as gen:
        out = fn()
    return out, gen


def _update():
    return genai_api.get_market_update(strict=True)


def _outlook():
    return genai_api.get_market_outlook("report", ["h"])


OK = SimpleNamespace(text="Fallback content")


@pytest.mark.parametrize("fn", [_update, _outlook])
class TestFallback:
    def test_quota_uses_fallback_and_returns_content(self, fn):
        out, gen = _run(fn, [_Err("429 RESOURCE_EXHAUSTED", 429), OK])
        assert out == "Fallback content"
        assert [c.kwargs["model"] for c in gen.call_args_list] == [
            "gemini-2.5-flash", "gemini-3.5-flash-lite"]
        assert genai_api.last_genai_failure() is None

    def test_overload_uses_fallback(self, fn):
        out, gen = _run(fn, [_Err("unavailable", 503), OK])
        assert out == "Fallback content" and gen.call_count == 2

    def test_non_quota_error_not_retried(self, fn):
        out, gen = _run(fn, [ValueError("safety block")])
        assert out is None and gen.call_count == 1
        assert genai_api.last_genai_failure() == "other"

    def test_both_quota_returns_none_and_classifies_quota(self, fn):
        out, gen = _run(fn, [_Err("429", 429), _Err("429", 429)])
        assert out is None and gen.call_count == 2
        assert genai_api.last_genai_failure() == "quota_exhausted"

    def test_fallback_other_error_keeps_primary_quota_class(self, fn):
        # 2026-12-24 (#31): the primary's 429 is the day's real cause; the
        # fallback's own failure must not hide it from the quota-block marker.
        out, _ = _run(fn, [_Err("429", 429), ValueError("bad")])
        assert out is None
        assert genai_api.last_genai_failure() == "quota_exhausted"

    def test_empty_setting_disables_fallback(self, fn):
        out, gen = _run(fn, [_Err("429", 429)], fallback="")
        assert out is None and gen.call_count == 1
        assert genai_api.last_genai_failure() == "quota_exhausted"

    def test_fallback_same_as_primary_disabled(self, fn):
        out, gen = _run(fn, [_Err("429", 429)], fallback="gemini-2.5-flash")
        assert out is None and gen.call_count == 1


def test_fallback_request_config_has_no_thinking_and_keeps_tools():
    _, gen = _run(_update, [_Err("429", 429), OK])
    prim, fb = gen.call_args_list[0].kwargs, gen.call_args_list[1].kwargs
    assert prim["config"].thinking_config.thinking_budget == 512
    assert fb["config"].thinking_config is None
    assert fb["config"].tools and fb["config"].system_instruction == "sys"
    assert fb["config"].max_output_tokens == 8000
    assert fb["contents"] == prim["contents"]


def test_outlook_fallback_uses_outlook_system_msg():
    _, gen = _run(_outlook, [_Err("429", 429), OK])
    assert gen.call_args_list[1].kwargs["config"].system_instruction == "osys"


def test_setting_registered_with_default():
    from backend.shared.helpers.settings import SEEDS
    row = [r for r in SEEDS if r[1] == "genai.fallback_model"][0]
    assert row[2] == "string" and row[3] == "gemini-3.5-flash-lite"
    from backend.shared.helpers.utils import ramboq_config
    assert ramboq_config["genai_fallback_model"] == "gemini-3.5-flash-lite"


class TestCycleQuotaBlockOnlyWhenFallbackAlsoFails:
    @pytest.mark.asyncio
    async def test_successful_fallback_does_not_block(self):
        _run(_update, [_Err("429", 429), OK])
        with patch.object(bg, "set_string", new=AsyncMock(), create=True) as ss:
            assert await bg._daily_content_note_quota_failure() is False
        ss.assert_not_called()

    @pytest.mark.asyncio
    async def test_both_quota_blocks(self):
        _run(_update, [_Err("429", 429), _Err("429", 429)])
        import backend.shared.helpers.settings as st
        with patch.object(st, "set_string", new=AsyncMock()) as ss:
            assert await bg._daily_content_note_quota_failure() is True
        ss.assert_called()
