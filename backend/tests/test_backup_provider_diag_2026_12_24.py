"""#51: every backup-AI attempt logs its outcome class; billing/auth raises its own
routed alert once per IST day; the give-up text names the backup class. HTTP layer faked."""
import asyncio
from unittest.mock import MagicMock

import httpx
import pytest

from backend.shared.helpers import genai_api, genai_backup_diag as diag

SECRET = "sk-SECRET-KEY-VALUE-123"


@pytest.fixture
def backup_on(monkeypatch):
    vals = {"genai.backup_provider_enabled": True, "genai.backup_base_url": "https://api.backup.example/v1",
            "genai.backup_model": "m1", "genai.backup_timeout_s": 30}
    monkeypatch.setattr(genai_api, "get_bool", lambda k, d=False: vals.get(k, d))
    monkeypatch.setattr(genai_api, "get_string", lambda k, d="": vals.get(k, d))
    monkeypatch.setattr(genai_api, "get_int", lambda k, d=0: vals.get(k, d))
    monkeypatch.setitem(genai_api.secrets, "genai_backup_api_key", SECRET)
    diag.begin_attempt()
    yield
    diag.begin_attempt()


def _fake(monkeypatch, handler):
    monkeypatch.setattr(genai_api, "_backup_http_client",
                        lambda t: httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("status,body,kind", [
    (402, "payment required", "billing"),
    (400, '{"error":"Your credit balance is too low"}', "billing"),
    (401, "bad key", "auth"),
    (403, "forbidden", "auth"),
    (429, "slow down", "rate_limit"),
    (429, "insufficient_quota: billing", "billing"),
    (404, "no such model", "bad_model"),
    (503, "down", "server_error"),
    (418, "teapot", "other"),
])
def test_classify_status(status, body, kind):
    assert diag.classify_backup_failure(status=status, body=body) == kind


def test_classify_timeout_and_other_exception():
    assert diag.classify_backup_failure(exc=httpx.ReadTimeout("x")) == "timeout"
    assert diag.classify_backup_failure(exc=RuntimeError("x")) == "other"


def test_failed_attempt_logs_one_line_without_secret_or_body(backup_on, monkeypatch):
    lg = MagicMock()
    monkeypatch.setattr(diag, "logger", lg)
    _fake(monkeypatch, lambda r: httpx.Response(400, text="credit balance too low SECRETBODY"))
    assert genai_api._call_backup_provider("sys", "user PROMPTTEXT") is None
    lines = [str(c.args[0]) for c in lg.method_calls]
    assert len(lines) == 1 and "class=billing" in lines[0] and "http=400" in lines[0]
    blob = " ".join(str(c) for c in lg.method_calls)
    assert SECRET not in blob and "SECRETBODY" not in blob and "PROMPTTEXT" not in blob
    assert genai_api.last_backup_failure() == "billing"


def test_success_logs_ok_and_clears(backup_on, monkeypatch):
    lg = MagicMock()
    monkeypatch.setattr(diag, "logger", lg)
    diag._LAST["kind"] = "billing"
    _fake(monkeypatch, lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]}))
    assert genai_api._call_backup_provider("s", "u") == "hello"
    assert any("outcome=ok" in str(c) for c in lg.method_calls)
    assert genai_api.last_backup_failure() is None


def test_empty_response_and_timeout(backup_on, monkeypatch):
    _fake(monkeypatch, lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "  "}}]}))
    assert genai_api._call_backup_provider("s", "u") is None
    assert genai_api.last_backup_failure() == "empty_response"

    def boom(r):
        raise httpx.ConnectTimeout("t")
    _fake(monkeypatch, boom)
    assert genai_api._call_backup_provider("s", "u") is None
    assert genai_api.last_backup_failure() == "timeout"


def test_sentence_names_backup_class(backup_on):
    assert diag.backup_cause_sentence() == ""
    diag._LAST["kind"] = "billing"
    s = diag.backup_cause_sentence()
    assert s.startswith("Backup provider: billing.") and "credit" in s


def test_alert_once_per_ist_day_for_actionable_only(monkeypatch):
    from backend.api.background_tasks import market_backup_alert as mba
    lg = MagicMock()
    monkeypatch.setattr(mba, "logger", lg)
    store = {}
    monkeypatch.setattr("backend.shared.helpers.settings.get_string", lambda k, d="": store.get(k, d))

    async def _set(k, v, **kw):
        store[k] = v
    monkeypatch.setattr("backend.shared.helpers.settings.set_string", _set)

    diag._LAST["kind"] = None
    assert asyncio.run(mba.maybe_alert_backup_failure()) is False   # no failure, no alert
    diag._LAST["kind"] = "timeout"
    assert asyncio.run(mba.maybe_alert_backup_failure()) is True    # every class alerts (2026-12-27)
    assert asyncio.run(mba.maybe_alert_backup_failure()) is False   # same class, same IST day
    diag._LAST["kind"] = "billing"
    assert asyncio.run(mba.maybe_alert_backup_failure()) is True    # a different class still alerts
    crit = lg.critical.call_args_list
    assert len(crit) == 2
    ex = crit[1].kwargs["extra"]
    assert ex["alert_event"] == "genai_backup_failed" and ex["backup_error_class"] == "billing" and ex["action_required"]
    diag._LAST["kind"] = None


def test_giveup_message_names_backup(monkeypatch):
    from backend.api.background_tasks import market_content as mc
    store = {}
    monkeypatch.setattr("backend.shared.helpers.settings.get_string", lambda k, d="": store.get(k, d))

    async def _set(k, v, **kw):
        store[k] = v

    async def _last():
        return None, None
    monkeypatch.setattr("backend.shared.helpers.settings.set_string", _set)
    monkeypatch.setattr(mc, "_daily_content_last_success_dates", _last)
    diag._LAST["kind"] = "billing"
    seen = []
    import backend.api.background_tasks.market_content as m
    monkeypatch.setattr(m.logger, "critical", lambda fmt, msg, extra=None: seen.append(msg))
    assert asyncio.run(mc._daily_content_giveup_alert(False, True, False)) is True
    assert "Backup provider: billing" in seen[0]
    diag._LAST["kind"] = None


def test_backup_timeout_has_a_floor_for_long_reports(monkeypatch):
    """The live setting was 40 s and the outlook backup timed out at it; no setting may go below 90 s."""
    from backend.shared.helpers import genai_api as g
    monkeypatch.setattr(g, "get_bool", lambda k, d=False: True)
    monkeypatch.setattr(g, "get_string", lambda k, d="": {"genai.backup_base_url": "https://x.example/v1",
                                                         "genai.backup_model": "m"}.get(k, d))
    monkeypatch.setattr(g, "secrets", {"genai_backup_api_key": "k"})
    monkeypatch.setattr(g, "get_int", lambda k, d=0: 40)
    assert g.backup_provider_config()["timeout_s"] == 90
    monkeypatch.setattr(g, "get_int", lambda k, d=0: 120)
    assert g.backup_provider_config()["timeout_s"] == 120


def test_a_failed_outlook_backup_raises_the_failure_alert(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, patch
    from backend.api.background_tasks import market_content as mc
    with patch.object(mc, "_todays_market_report_content", AsyncMock(return_value="m")), \
         patch.object(mc, "_market_backup_context", AsyncMock(return_value="ctx")), \
         patch.object(mc, "_run_content", AsyncMock(return_value=None)), \
         patch("backend.api.routes.news._build_news_response_from_db", AsyncMock(side_effect=RuntimeError("x"))), \
         patch("backend.api.background_tasks.market_backup_alert.maybe_alert_backup_failure", AsyncMock()) as alert:
        assert asyncio.run(mc._perform_outlook_refresh_once()) is False
    alert.assert_awaited_once()
