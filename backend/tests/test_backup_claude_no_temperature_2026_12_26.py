"""Claude 5.x rejects `temperature` (HTTP 400, classified bad_model), so the backup call
omits it for claude-* models and keeps it for other providers. HTTP layer faked."""
import json

import httpx
import pytest

from backend.shared.helpers import genai_api, genai_backup_diag as diag


@pytest.fixture
def backup(monkeypatch):
    def setup(model):
        vals = {"genai.backup_provider_enabled": True, "genai.backup_base_url": "https://api.backup.example/v1",
                "genai.backup_model": model, "genai.backup_timeout_s": 30}
        monkeypatch.setattr(genai_api, "get_bool", lambda k, d=False: vals.get(k, d))
        monkeypatch.setattr(genai_api, "get_string", lambda k, d="": vals.get(k, d))
        monkeypatch.setattr(genai_api, "get_int", lambda k, d=0: vals.get(k, d))
        monkeypatch.setitem(genai_api.secrets, "genai_backup_api_key", "k")
        seen = {}

        def handler(r):
            seen["body"] = json.loads(r.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        monkeypatch.setattr(genai_api, "_backup_http_client",
                            lambda t: httpx.Client(transport=httpx.MockTransport(handler)))
        diag.begin_attempt()
        return seen
    return setup


def test_claude_model_sends_no_temperature(backup):
    seen = backup("claude-haiku-5-5")
    assert genai_api._call_backup_provider("s", "u") == "ok"
    assert "temperature" not in seen["body"] and seen["body"]["max_tokens"] > 0


def test_other_model_keeps_temperature(backup):
    seen = backup("gpt-x")
    assert genai_api._call_backup_provider("s", "u") == "ok"
    assert "temperature" in seen["body"]


def test_public_headline_with_portfolio_word_does_not_block_market_backup():
    """A public headline mentioning 'portfolio'/'holdings' must not trip the fail-closed guard
    (the guard covers the template; the data block is appended after it)."""
    ctx = "Recent headlines:\n- Ace investor portfolio: adds 4 stocks; holdings revealed"
    system, prompt = genai_api.build_backup_market_prompt("2026-12-26 20:00 IST", ctx)
    assert prompt.endswith(ctx)


def test_template_with_portfolio_text_still_blocks_market_backup(monkeypatch):
    cfg = dict(genai_api.ramboq_config)
    cfg["genai_user_msg"] = cfg["genai_user_msg"] + "\nList the user's holdings."
    monkeypatch.setattr(genai_api, "ramboq_config", cfg)
    with pytest.raises(ValueError):
        genai_api.build_backup_market_prompt("x", "data")
