"""#31: a fallback-model 404 after a primary 429 must not hide the 429."""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from backend.shared.helpers import genai_api
from backend.tests.test_genai_fallback_model import _Err, _outlook, _run, _update


@pytest.mark.parametrize("fn", [_update, _outlook])
def test_primary_429_then_fallback_404_stays_quota_exhausted(fn):
    out, gen = _run(fn, [_Err("429 RESOURCE_EXHAUSTED", 429),
                         _Err("404 NOT_FOUND model no longer available", 404)])
    assert out is None and gen.call_count == 2
    assert genai_api.last_genai_failure() == "quota_exhausted"
    assert genai_api.last_genai_fallback_failure() == "model_not_found"


def test_fallback_failure_cleared_on_next_success():
    from types import SimpleNamespace
    _run(_update, [_Err("429", 429), _Err("404 NOT_FOUND", 404)])
    _run(_update, [SimpleNamespace(text="fine")])
    assert genai_api.last_genai_fallback_failure() is None


def test_giveup_message_names_the_fallback_cause():
    import backend.api.background_tasks.market_content as mc
    from datetime import date
    msg, _ = mc._build_daily_content_giveup_message(
        False, True, False, date(2026, 12, 24), None, None, "quota_exhausted",
        fallback_cause="model_not_found")
    assert "429" in msg and "genai.fallback_model" in msg


async def test_quota_marker_written_when_fallback_404(monkeypatch):
    import backend.api.background_tasks.market_content as mc
    genai_api._LAST_FAILURE["kind"] = "quota_exhausted"   # as the fixed classifier records it
    setter = AsyncMock()
    monkeypatch.setattr("backend.shared.helpers.settings.set_string", setter)
    assert await mc._daily_content_note_quota_failure() is True
    setter.assert_awaited_once()
