"""Market update resilience (2026-12-16): provider chain (Gemini -> fallback
model -> optional backup provider), deterministic digest last resort, status /
age_days / generated_by on GET /api/market, daily-cycle gating, admin refresh.
All clients are mocked; no network."""
from __future__ import annotations

import asyncio
import json
import re
from contextlib import ExitStack
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import msgspec
import pytest

from backend.api import background as bg
from backend.api.routes import market as market_mod
from backend.api.schemas import MarketResponse
from backend.shared.helpers import genai_api, market_digest

SECRET = "sk-TEST-SECRET-123"
PORTFOLIO_SENTINEL = "ZZTESTSYM26DEC99999CE ZG0790 qty=75"


class _Err(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


@pytest.fixture
def store(monkeypatch):
    d: dict = {}
    import backend.shared.helpers.settings as st
    monkeypatch.setattr(st, "get_string", lambda k, default="": d.get(k, default))

    async def _set(k, v, **kw):
        d[k] = v
    monkeypatch.setattr(st, "set_string", _set)
    genai_api._LAST_FAILURE["kind"] = None
    yield d
    genai_api._LAST_FAILURE["kind"] = None


@pytest.fixture
def backup_on(monkeypatch):
    """Backup provider enabled + configured; settings via genai_api's own readers."""
    vals = {
        "genai.backup_provider_enabled": True,
        "genai.backup_base_url": "https://api.backup.example/v1",
        "genai.backup_model": "backup-model-1",
        "genai.backup_timeout_s": 30,
    }
    monkeypatch.setattr(genai_api, "get_bool", lambda k, d=False: vals.get(k, d))
    monkeypatch.setattr(genai_api, "get_string", lambda k, d="": vals.get(k, d))
    monkeypatch.setattr(genai_api, "get_int", lambda k, d=0: vals.get(k, d))
    monkeypatch.setitem(genai_api.secrets, "genai_backup_api_key", SECRET)
    genai_api._LAST_FAILURE["kind"] = None
    yield vals
    genai_api._LAST_FAILURE["kind"] = None


def _mock_backup_http(monkeypatch, handler):
    captured: list[httpx.Request] = []

    def _h(request: httpx.Request):
        captured.append(request)
        return handler(request)

    monkeypatch.setattr(
        genai_api, "_backup_http_client",
        lambda timeout_s: httpx.Client(transport=httpx.MockTransport(_h)))
    return captured


def _ok_response(request):
    return httpx.Response(200, json={"choices": [{"message": {"content": "### Market Summary\nBackup body"}}]})


def _run_update(backup_context="- NIFTY 50: 24,000.00", gemini_exc=None):
    exc = gemini_exc or _Err("429 RESOURCE_EXHAUSTED", 429)
    with patch.object(genai_api, "is_enabled", return_value=True), \
         patch.object(genai_api, "genai"), \
         patch.object(genai_api, "_get_portfolio_details",
                      return_value=(PORTFOLIO_SENTINEL, ["ZZTESTSYM"])), \
         patch.object(genai_api, "_generate_with_fallback", side_effect=exc):
        return genai_api.get_market_update(strict=True, backup_context=backup_context)


# ── Provider chain ──────────────────────────────────────────────────────

class TestProviderChain:
    def test_gemini_quota_then_backup_ok(self, backup_on, monkeypatch):
        reqs = _mock_backup_http(monkeypatch, _ok_response)
        out = _run_update()
        assert out is not None and "Backup body" in out
        assert len(reqs) == 1
        assert genai_api.last_genai_failure() is None  # content produced -> cleared

    def test_backup_failure_keeps_gemini_quota_class(self, backup_on, monkeypatch):
        """Backup error must NOT overwrite Gemini's quota class, or the daily
        quota-block marker would never be written."""
        _mock_backup_http(monkeypatch, lambda r: httpx.Response(500, text="boom"))
        assert _run_update() is None
        assert genai_api.last_genai_failure() == "quota_exhausted"

    def test_backup_transport_exception_keeps_quota_class(self, backup_on, monkeypatch):
        def _raise(r):
            raise httpx.ConnectError("conn failed")
        _mock_backup_http(monkeypatch, _raise)
        assert _run_update() is None
        assert genai_api.last_genai_failure() == "quota_exhausted"

    def test_no_context_means_no_backup_call(self, backup_on, monkeypatch):
        reqs = _mock_backup_http(monkeypatch, _ok_response)
        assert _run_update(backup_context=None) is None
        assert reqs == []

    def test_disabled_backup_makes_no_call(self, backup_on, monkeypatch):
        backup_on["genai.backup_provider_enabled"] = False
        reqs = _mock_backup_http(monkeypatch, _ok_response)
        assert _run_update() is None
        assert reqs == []

    def test_primary_success_never_touches_backup(self, backup_on, monkeypatch):
        reqs = _mock_backup_http(monkeypatch, _ok_response)
        with patch.object(genai_api, "is_enabled", return_value=True), \
             patch.object(genai_api, "genai"), \
             patch.object(genai_api, "_get_portfolio_details", return_value=("p", [])), \
             patch.object(genai_api, "_generate_with_fallback",
                          return_value=SimpleNamespace(text="Gemini ok")):
            out = genai_api.get_market_update(strict=True, backup_context="- x")
        assert out == "Gemini ok" and reqs == []

    def test_non_https_base_url_disables_backup(self, backup_on):
        backup_on["genai.backup_base_url"] = "http://evil.example/v1"
        assert genai_api.backup_provider_config() is None

    def test_missing_key_disables_backup(self, backup_on, monkeypatch):
        monkeypatch.setitem(genai_api.secrets, "genai_backup_api_key", "")
        assert genai_api.backup_provider_config() is None

    def test_whole_chain_failure_returns_none(self, backup_on, monkeypatch):
        _mock_backup_http(monkeypatch, lambda r: httpx.Response(429, text="x"))
        assert _run_update() is None


class TestBackupPrompt:
    """2026-12-26: the in-process backup gets the same template as Gemini, portfolio included;
    the external-agent publish route still builds the portfolio-free form (no portfolio_text)."""

    def test_builder_without_portfolio_text_is_portfolio_free(self):
        system, prompt = genai_api.build_backup_market_prompt("now", "- NIFTY 50: 1")
        for text in (system, prompt):
            assert not re.search(r"portfolio|\{\{|holding", text, re.I)
        assert "Insights & Outlook" in prompt
        assert "backup model" in prompt          # honest disclaimer
        assert "Gemini" not in prompt            # no false provenance claim

    def test_builder_with_portfolio_text_keeps_the_portfolio_section(self):
        system, prompt = genai_api.build_backup_market_prompt("now", "- NIFTY 50: 1", PORTFOLIO_SENTINEL, ["ZZTESTSYM"])
        assert "Portfolio Highlights" in prompt and PORTFOLIO_SENTINEL in prompt
        assert "ZZTESTSYM" in prompt and "{{" not in prompt and "Gemini" not in prompt

    def test_request_body_carries_the_portfolio_and_key_only_in_header(self, backup_on, monkeypatch):
        reqs = _mock_backup_http(monkeypatch, _ok_response)
        _run_update()
        body = reqs[0].content.decode()
        assert PORTFOLIO_SENTINEL in body and "ZZTESTSYM" in body and "Portfolio Highlights" in body
        # key only in the Authorization header, never URL/body
        assert SECRET not in str(reqs[0].url) and SECRET not in body
        assert reqs[0].headers["Authorization"] == f"Bearer {SECRET}"
        assert str(reqs[0].url) == "https://api.backup.example/v1/chat/completions"
        assert json.loads(body)["model"] == "backup-model-1"

    def test_config_drift_fails_closed(self, backup_on, monkeypatch):
        cfg = dict(genai_api.ramboq_config)
        cfg["genai_system_msg"] = cfg["genai_system_msg"] + " {{UNKNOWN_PLACEHOLDER}}"
        monkeypatch.setattr(genai_api, "ramboq_config", cfg)
        reqs = _mock_backup_http(monkeypatch, _ok_response)
        assert _run_update() is None
        assert reqs == []

    def test_portfolio_free_builder_still_fails_closed_on_portfolio_words(self, monkeypatch):
        cfg = dict(genai_api.ramboq_config)
        cfg["genai_system_msg"] = cfg["genai_system_msg"] + " Consider the user's holdings."
        monkeypatch.setattr(genai_api, "ramboq_config", cfg)
        with pytest.raises(ValueError):
            genai_api.build_backup_market_prompt("now", "d")


class TestBackupNeverLogsSecrets:
    def test_failure_logs_have_no_key_or_body(self, backup_on, monkeypatch):
        def _raise(r):
            raise httpx.ConnectError(f"failed Authorization: Bearer {SECRET}")
        _mock_backup_http(monkeypatch, _raise)
        fake_logger = MagicMock()
        monkeypatch.setattr(genai_api, "logger", fake_logger)
        _run_update()
        logged = " ".join(str(c) for c in fake_logger.method_calls)
        assert SECRET not in logged

    def test_http_error_body_not_logged(self, backup_on, monkeypatch):
        _mock_backup_http(monkeypatch, lambda r: httpx.Response(401, text=f"bad key {SECRET}"))
        monkeypatch.setattr(genai_api, "logger", fake_logger := MagicMock())
        monkeypatch.setattr("backend.shared.helpers.genai_backup_diag.logger", fake_logger)  # #51
        _run_update()
        logged = " ".join(str(c) for c in fake_logger.method_calls)
        assert SECRET not in logged and "401" in logged


# ── Digest ──────────────────────────────────────────────────────────────

class TestDigest:
    TODAY = date(2026, 12, 16)

    def test_renders_headlines_indices_with_marker_first_line(self):
        out = market_digest.render_market_digest(
            today=self.TODAY,
            indices=[{"name": "NIFTY 50", "last": 24123.5, "change_pct": 0.42, "as_of": "2026-12-15"}],
            movers=[{"tradingsymbol": "ABC", "change_pct": 5.0, "last_price": 100},
                    {"tradingsymbol": "XYZ", "change_pct": -4.0, "last_price": 50}],
            headlines=[{"title": "RBI holds rates", "source": "Reuters"}] * 2,
            macros={"repo_rate_pct": 5.5, "repo_rate_as_of": "2026-12-05"},
        )
        assert out.splitlines()[0] == "Auto-generated snapshot — AI summary temporarily unavailable"
        assert "### Market Summary" in out and "NIFTY 50: 24,123.50 (+0.42%)" in out
        assert "RBI holds rates — Reuters" in out
        assert "Top gainers: ABC" in out and "Top losers: XYZ" in out
        assert "RBI repo rate: 5.5% (as of 2026-12-05)" in out

    def test_per_item_degradation(self):
        out = market_digest.render_market_digest(
            today=self.TODAY,
            indices=[{"name": "BAD", "last": None}, {"name": "SENSEX", "last": 80000, "change_pct": None}],
            movers=None, headlines=[{"title": "Only headline", "source": ""}], macros=None)
        assert "SENSEX: 80,000.00" in out and "BAD" not in out
        assert "Only headline" in out and "### Top Movers" not in out

    def test_stale_macros_are_omitted(self):
        out = market_digest.render_market_digest(
            today=self.TODAY, headlines=[{"title": "h", "source": "s"}],
            macros={"repo_rate_pct": 6.5, "repo_rate_as_of": "2025-12-06"})
        assert "Macro Snapshot" not in out

    def test_headlines_capped_at_eight(self):
        out = market_digest.render_market_digest(
            today=self.TODAY, headlines=[{"title": f"h{i}", "source": "s"} for i in range(20)])
        assert out.count("— s") == 8

    def test_no_account_identifiers(self):
        out = market_digest.render_market_digest(
            today=self.TODAY,
            indices=[{"name": "NIFTY 50", "last": 1.0}],
            headlines=[{"title": "t", "source": "s"}],
            movers=[{"tradingsymbol": "ABC", "change_pct": 1.0}])
        assert not re.search(r"\b[A-Z]{2}\d{4}\b|#{3,}", out.replace("###", ""))

    def test_has_substance_false_when_all_sources_empty(self):
        assert market_digest.has_substance(today=self.TODAY) is False
        assert market_digest.has_substance(
            today=self.TODAY, headlines=[{"title": "x", "source": ""}]) is True

    def test_backup_context_is_indices_and_headlines_only(self):
        ctx = market_digest.render_backup_data_context(
            indices=[{"name": "NIFTY 50", "last": 24000.0, "change_pct": 1.0}],
            headlines=[{"title": "News A", "source": "S"}])
        assert "NIFTY 50: 24,000.00" in ctx and "News A" in ctx
        assert not re.search(r"portfolio|holding|position", ctx, re.I)


class TestPublishDigest:
    @pytest.mark.asyncio
    async def test_publishes_with_generated_by_digest(self):
        inputs = {"indices": [{"name": "NIFTY 50", "last": 1.0}],
                  "movers": [], "headlines": [{"title": "Head", "source": "S"}], "macros": {}}
        saved = {}

        async def _save(resp):
            saved["resp"] = resp
            return True
        with patch.object(bg, "_market_row_today_info", new=AsyncMock(return_value=(False, None))), \
             patch.object(bg, "_market_digest_inputs", new=AsyncMock(return_value=inputs)), \
             patch.object(bg, "_save_market_to_db", new=_save), \
             patch("backend.api.routes.ws.broadcast"):
            assert await bg._publish_market_digest() is True
        assert saved["resp"].generated_by == "digest"
        assert "Head" in saved["resp"].content

    @pytest.mark.asyncio
    async def test_never_overwrites_todays_ai_report(self):
        save = AsyncMock()
        with patch.object(bg, "_market_row_today_info", new=AsyncMock(return_value=(True, "ai"))), \
             patch.object(bg, "_save_market_to_db", new=save):
            assert await bg._publish_market_digest() is False
        save.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_legacy_null_row_today_counts_as_ai(self):
        # _market_row_today_info maps NULL -> 'ai'; digest must not replace it
        save = AsyncMock()
        with patch.object(bg, "_market_row_today_info", new=AsyncMock(return_value=(True, "ai"))), \
             patch.object(bg, "_save_market_to_db", new=save):
            assert await bg._publish_market_digest() is False

    @pytest.mark.asyncio
    async def test_empty_inputs_never_published(self):
        save = AsyncMock()
        empty = {"indices": [], "movers": [], "headlines": [], "macros": {}}
        with patch.object(bg, "_market_row_today_info", new=AsyncMock(return_value=(False, None))), \
             patch.object(bg, "_market_digest_inputs", new=AsyncMock(return_value=empty)), \
             patch.object(bg, "_save_market_to_db", new=save):
            assert await bg._publish_market_digest() is False
        save.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_failed_save_reports_false(self):
        inputs = {"indices": [], "movers": [], "headlines": [{"title": "h", "source": ""}], "macros": {}}
        with patch.object(bg, "_market_row_today_info", new=AsyncMock(return_value=(False, None))), \
             patch.object(bg, "_market_digest_inputs", new=AsyncMock(return_value=inputs)), \
             patch.object(bg, "_save_market_to_db", new=AsyncMock(return_value=False)):
            assert await bg._publish_market_digest() is False

    @pytest.mark.asyncio
    async def test_one_failing_index_does_not_fail_inputs(self):
        async def _idx(sym, exch, name):
            if name == "SENSEX":
                return None
            return {"name": name, "last": 1.0}
        with patch.object(bg, "_digest_one_index", new=_idx), \
             patch.object(bg, "_digest_movers", new=AsyncMock(return_value=[])), \
             patch.object(bg, "_digest_headlines", new=AsyncMock(side_effect=[[{"title": "t", "source": ""}]])):
            inputs = await bg._market_digest_inputs()
        assert [i["name"] for i in inputs["indices"]] == ["NIFTY 50", "BANK NIFTY", "INDIA VIX"]
        assert inputs["headlines"]

    @pytest.mark.asyncio
    async def test_index_read_is_db_only(self):
        seen = {}

        async def _fake(sym, exch, f, t, bypass_cache=None, db_only=False):
            seen["db_only"] = db_only
            return [{"date": "2026-12-12", "close": 100.0}, {"date": "2026-12-15", "close": 101.0}]
        with patch("backend.api.persistence.ohlcv_store.get_or_fetch_daily", new=_fake):
            item = await bg._digest_one_index("NIFTY 50", "NSE", "NIFTY 50")
        assert seen["db_only"] is True
        assert item["last"] == 101.0 and round(item["change_pct"], 2) == 1.0
        assert item["as_of"] == "2026-12-15"


# ── Status / age_days / generated_by ────────────────────────────────────

def _resp(cycle="2026-12-16", content="real", gen="ai"):
    return MarketResponse(content=content, cycle_date=cycle, refreshed_at="x", generated_by=gen)


class TestComputeMarketStatus:
    def test_ok_today(self):
        r = market_mod.compute_market_status(_resp("2026-12-16"), datetime(2026, 12, 16, 10, 0))
        assert (r.status, r.age_days, r.generated_by) == ("ok", 0, "ai")

    def test_pending_before_window_closes(self):
        r = market_mod.compute_market_status(_resp("2026-12-15"), datetime(2026, 12, 16, 6, 0))
        assert (r.status, r.age_days) == ("pending", 1)

    def test_stale_after_window(self):
        r = market_mod.compute_market_status(_resp("2026-12-01"), datetime(2026, 12, 16, 10, 0))
        assert (r.status, r.age_days) == ("stale", 15)

    def test_yesterday_after_window_is_stale(self):
        r = market_mod.compute_market_status(_resp("2026-12-15"), datetime(2026, 12, 16, 8, 30))
        assert (r.status, r.age_days) == ("stale", 1)

    def test_multi_day_before_window_is_stale(self):
        r = market_mod.compute_market_status(_resp("2026-12-10"), datetime(2026, 12, 16, 6, 0))
        assert (r.status, r.age_days) == ("stale", 6)

    def test_legacy_row_generated_by_none_preserved(self):
        r = market_mod.compute_market_status(_resp("2026-12-16", gen=None), datetime(2026, 12, 16, 9, 0))
        assert r.generated_by is None and r.status == "ok"

    def test_digest_row_ok_with_marker(self):
        r = market_mod.compute_market_status(_resp("2026-12-16", gen="digest"), datetime(2026, 12, 16, 9, 0))
        assert (r.status, r.generated_by) == ("ok", "digest")

    def test_placeholder_is_never_generated(self):
        r = market_mod.compute_market_status(
            _resp("2026-12-16", content=market_mod._UNAVAILABLE, gen=None), datetime(2026, 12, 16, 10, 0))
        assert (r.status, r.age_days) == ("stale", None)

    def test_old_payload_without_new_fields_decodes(self):
        old = json.dumps({"content": "c", "cycle_date": "2026-12-16", "refreshed_at": "x",
                          "stale": False, "source": "live"}).encode()
        m = msgspec.json.decode(old, type=MarketResponse)
        assert (m.status, m.age_days, m.generated_by) == ("ok", None, None)

    def test_json_shape(self):
        r = market_mod.compute_market_status(_resp("2026-12-15", gen="digest"), datetime(2026, 12, 16, 10, 0))
        d = json.loads(msgspec.json.encode(r))
        assert d["status"] == "stale" and d["age_days"] == 1 and d["generated_by"] == "digest"
        assert set(d) == {"content", "cycle_date", "refreshed_at", "stale", "source",
                          "status", "age_days", "generated_by"}

    def test_fetch_fresh_marks_ai(self):
        with patch.object(market_mod.genai_api, "get_market_update", return_value="text"):
            assert market_mod.fetch_fresh().generated_by == "ai"

    def test_fetch_fresh_threads_backup_context(self):
        with patch.object(market_mod.genai_api, "get_market_update", return_value="t") as g:
            market_mod.fetch_fresh(backup_context="ctx")
        g.assert_called_once_with(strict=True, backup_context="ctx")


class TestRoutes:
    @pytest.mark.asyncio
    async def test_dev_passes_prod_fields_through_unchanged(self, monkeypatch):
        prod = MarketResponse(content="c", cycle_date="2020-01-01", refreshed_at="x",
                              status="pending", age_days=7, generated_by="digest")
        monkeypatch.setattr(market_mod, "is_prod_branch", lambda: False)

        async def _gof(key, fn, ttl_seconds):
            return prod
        monkeypatch.setattr(market_mod, "get_or_fetch", _gof)
        monkeypatch.setattr(market_mod, "compute_market_status",
                            lambda *a, **k: (_ for _ in ()).throw(AssertionError("dev must not recompute")))
        out = await market_mod.MarketController.get_market.fn(None)
        assert out is prod

    @pytest.mark.asyncio
    async def test_prod_recomputes_status_after_cache(self, monkeypatch):
        cached = _resp("2020-01-01")
        monkeypatch.setattr(market_mod, "is_prod_branch", lambda: True)

        async def _gof(key, fn, ttl_seconds):
            return cached
        monkeypatch.setattr(market_mod, "get_or_fetch", _gof)
        out = await market_mod.MarketController.get_market.fn(None)
        assert out.status == "stale" and out.age_days > 365

    @pytest.mark.asyncio
    async def test_dev_final_fallback_computes_status(self, monkeypatch):
        with patch.object(bg, "_load_market_from_db",
                          new=AsyncMock(return_value=_resp("2020-01-01", gen="ai"))):
            out = await market_mod._dev_final_fallback()
        assert out.stale and out.status == "stale" and out.generated_by == "ai"


class TestAdminRefresh:
    @pytest.fixture(autouse=True)
    def _reset(self, store):
        market_mod._ADMIN_REFRESH_LOCK = None
        yield
        market_mod._ADMIN_REFRESH_LOCK = None

    def test_controller_is_admin_guarded_and_registered(self):
        from backend.api.auth_guard import admin_guard
        from backend.api.app import app
        assert market_mod.MarketAdminController.guards == [admin_guard]
        assert market_mod.MarketAdminController.path == "/api/admin/market"
        paths = {r.path for r in app.routes}
        assert "/api/admin/market/refresh" in paths

    @pytest.mark.asyncio
    async def test_dev_refuses(self, monkeypatch):
        monkeypatch.setattr(market_mod, "is_prod_branch", lambda: False)
        attempt = AsyncMock()
        with patch.object(bg, "run_admin_market_refresh_attempt", new=attempt):
            with pytest.raises(Exception) as ei:
                await market_mod.run_admin_market_refresh()
        assert getattr(ei.value, "status_code", None) == 403
        attempt.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rate_limited_to_once_per_ten_minutes(self, monkeypatch, store):
        monkeypatch.setattr(market_mod, "is_prod_branch", lambda: True)
        attempt = AsyncMock(return_value="digest")
        with patch.object(bg, "run_admin_market_refresh_attempt", new=attempt), \
             patch.object(bg, "_load_market_from_db",
                          new=AsyncMock(return_value=_resp(gen="digest"))):
            first = await market_mod.run_admin_market_refresh()
            assert first.outcome == "digest" and first.generated_by == "digest"
            with pytest.raises(Exception) as ei:
                await market_mod.run_admin_market_refresh()
            assert getattr(ei.value, "status_code", None) == 429
            assert attempt.await_count == 1
            # 11 minutes later it is allowed again
            from datetime import timedelta, timezone
            old = datetime.now(timezone.utc) - timedelta(minutes=11)
            store[market_mod._ADMIN_REFRESH_MARKER_KEY] = old.isoformat()
            await market_mod.run_admin_market_refresh()
            assert attempt.await_count == 2

    @pytest.mark.asyncio
    async def test_failed_attempt_still_rate_limited(self, monkeypatch):
        monkeypatch.setattr(market_mod, "is_prod_branch", lambda: True)
        attempt = AsyncMock(return_value="none")
        with patch.object(bg, "run_admin_market_refresh_attempt", new=attempt), \
             patch.object(bg, "_load_market_from_db", new=AsyncMock(return_value=None)):
            r = await market_mod.run_admin_market_refresh()
            assert r.outcome == "none"
            with pytest.raises(Exception) as ei:
                await market_mod.run_admin_market_refresh()
            assert getattr(ei.value, "status_code", None) == 429

    @pytest.mark.asyncio
    async def test_concurrent_call_gets_409(self, monkeypatch):
        monkeypatch.setattr(market_mod, "is_prod_branch", lambda: True)
        market_mod._ADMIN_REFRESH_LOCK = asyncio.Lock()
        await market_mod._ADMIN_REFRESH_LOCK.acquire()
        with pytest.raises(Exception) as ei:
            await market_mod.run_admin_market_refresh()
        assert getattr(ei.value, "status_code", None) == 409

    @pytest.mark.asyncio
    async def test_attempt_ai_first_then_digest_ignoring_quota_marker(self, store):
        store[bg._QUOTA_BLOCK_MARKER_KEY] = "2026-12-16"  # must be ignored by admin
        with patch.object(bg, "timestamp_indian", return_value=datetime(2026, 12, 16, 12, 0)), \
             patch.object(bg, "_perform_market_refresh_once", new=AsyncMock(return_value=True)) as ai, \
             patch.object(bg, "_publish_market_digest", new=AsyncMock()) as dg:
            assert await bg.run_admin_market_refresh_attempt() == "ai"
        ai.assert_awaited_once()
        dg.assert_not_awaited()
        with patch.object(bg, "_perform_market_refresh_once", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_publish_market_digest", new=AsyncMock(return_value=True)):
            assert await bg.run_admin_market_refresh_attempt() == "digest"
        with patch.object(bg, "_perform_market_refresh_once", new=AsyncMock(return_value=False)), \
             patch.object(bg, "_publish_market_digest", new=AsyncMock(return_value=False)):
            assert await bg.run_admin_market_refresh_attempt() == "none"


# ── Daily cycle gating ──────────────────────────────────────────────────

class TestCycleGating:
    def _stack(self, es, *, needs, perform, digest, row_info, now_hour, outlook=None, giveup=None):
        es.enter_context(patch.object(bg, "_market_needs_refresh_today", new=needs))
        es.enter_context(patch.object(bg, "_perform_market_refresh_once", new=perform))
        es.enter_context(patch.object(bg, "_publish_market_digest", new=digest))
        es.enter_context(patch.object(bg, "_market_row_today_info", new=row_info))
        es.enter_context(patch("backend.api.routes.news._news_needs_reset_today", new=AsyncMock(return_value=False)))
        es.enter_context(patch.object(bg, "_attempt_outlook_refresh_if_ready",
                                      new=outlook or AsyncMock(return_value=False)))
        es.enter_context(patch("backend.api.routes.news._perform_news_retention_purge_once", new=AsyncMock()))
        es.enter_context(patch.object(bg, "timestamp_indian",
                                      return_value=datetime(2026, 12, 16, now_hour, 30)))
        es.enter_context(patch.object(bg, "_daily_content_giveup_alert", new=giveup or AsyncMock()))
        es.enter_context(patch.object(bg, "_daily_content_generation_enabled", return_value=True))

    @pytest.mark.asyncio
    async def test_quota_block_publishes_digest_once_and_counts_as_done(self, store):
        published = {"n": 0}

        async def _publish():
            published["n"] += 1
            return True

        async def _perform():
            genai_api._LAST_FAILURE["kind"] = "quota_exhausted"
            return False

        async def _needs():
            return published["n"] == 0
        outlook = AsyncMock(return_value=False)
        giveup = AsyncMock()
        with ExitStack() as es:
            self._stack(es, needs=_needs, perform=AsyncMock(side_effect=_perform),
                        digest=AsyncMock(side_effect=_publish),
                        row_info=AsyncMock(return_value=(True, "digest")), now_hour=5,
                        outlook=outlook, giveup=giveup)
            await bg._daily_content_refresh_cycle()
            assert published["n"] == 1
            # outlook needs a real AI report: digest-only day never feeds it
            outlook.assert_awaited_once_with(False, True)
            giveup.assert_awaited_once()
            assert giveup.await_args.kwargs == {"market_digest": True}
            assert giveup.await_args.args[0] is False  # market AI summary not done
            # simulated restart, same IST day: digest row exists -> no new work
            await bg._daily_content_refresh_cycle()
        assert published["n"] == 1
        assert store[bg._QUOTA_BLOCK_MARKER_KEY] == "2026-12-16"

    @pytest.mark.asyncio
    async def test_transient_failure_does_not_publish_digest_before_giveup(self, store):
        digest = AsyncMock(return_value=True)

        async def _perform():
            genai_api._LAST_FAILURE["kind"] = "other"
            return False
        sleeps = {"n": 0}

        async def _sleep(_s):
            sleeps["n"] += 1
        with ExitStack() as es:
            self._stack(es, needs=AsyncMock(return_value=True),
                        perform=AsyncMock(side_effect=_perform), digest=digest,
                        row_info=AsyncMock(return_value=(False, None)), now_hour=5)
            es.enter_context(patch.object(
                bg, "timestamp_indian",
                side_effect=lambda: datetime(2026, 12, 16, 5 if sleeps["n"] < 2 else 8, 30)))
            es.enter_context(patch("asyncio.sleep", new=_sleep))
            await bg._daily_content_refresh_cycle()
        assert sleeps["n"] == 2
        digest.assert_awaited_once()  # only at the 08:00 give-up pass

    @pytest.mark.asyncio
    async def test_ai_success_never_triggers_digest(self, store):
        digest = AsyncMock()
        with ExitStack() as es:
            self._stack(es, needs=AsyncMock(return_value=True),
                        perform=AsyncMock(return_value=True), digest=digest,
                        row_info=AsyncMock(return_value=(True, "ai")), now_hour=5,
                        outlook=AsyncMock(return_value=True))
            await bg._daily_content_refresh_cycle()
        digest.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_failed_digest_leaves_market_not_done(self, store):  # store: quota marker stays in-memory
        giveup = AsyncMock()
        with ExitStack() as es:
            async def _perform():
                genai_api._LAST_FAILURE["kind"] = "quota_exhausted"
                return False
            self._stack(es, needs=AsyncMock(return_value=True),
                        perform=AsyncMock(side_effect=_perform),
                        digest=AsyncMock(return_value=False),
                        row_info=AsyncMock(return_value=(False, None)), now_hour=5, giveup=giveup)
            await bg._daily_content_refresh_cycle()
        giveup.assert_awaited_once_with(False, True, False)

    def test_giveup_message_mentions_digest_only(self):
        msg, days = bg._build_daily_content_giveup_message(
            False, True, False, date(2026, 12, 16), date(2026, 12, 16), date(2026, 12, 3),
            "quota_exhausted", market_digest=True)
        assert "auto-generated market snapshot" in msg
        assert days == 13  # from the outlook's last AI date, not the digest row's date

    @pytest.mark.asyncio
    async def test_market_backup_context_none_when_backup_disabled(self, monkeypatch):
        monkeypatch.setattr(genai_api, "backup_provider_config", lambda: None)
        gather = AsyncMock()
        monkeypatch.setattr(bg, "_market_digest_inputs", gather)
        assert await bg._market_backup_context() is None
        gather.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_perform_refresh_threads_backup_context(self):
        seen = {}

        def _fake_fetch(backup_context=None):
            seen["ctx"] = backup_context
            return None
        with patch.object(bg, "_market_backup_context", new=AsyncMock(return_value="CTX")), \
             patch("backend.api.routes.market.fetch_fresh", _fake_fetch):
            assert await bg._perform_market_refresh_once() is False
        assert seen["ctx"] == "CTX"


# ── Persistence + migration + health ────────────────────────────────────

class _Sess:
    def __init__(self, row):
        self.row = row
        self.added = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, model, pk):
        return self.row

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.committed = True


class TestPersistence:
    @pytest.mark.asyncio
    async def test_load_maps_generated_by(self):
        row = SimpleNamespace(content="c", cycle_date="2026-12-16",
                              generated_at=datetime(2026, 12, 16, 1, 0).astimezone(),
                              generated_by="digest")
        with patch("backend.api.database.async_session", lambda: _Sess(row)):
            m = await bg._load_market_from_db()
        assert m.generated_by == "digest"

    @pytest.mark.asyncio
    async def test_load_legacy_null_is_none(self):
        row = SimpleNamespace(content="c", cycle_date="2026-12-16",
                              generated_at=datetime(2026, 12, 16, 1, 0).astimezone(), generated_by=None)
        with patch("backend.api.database.async_session", lambda: _Sess(row)):
            assert (await bg._load_market_from_db()).generated_by is None

    @pytest.mark.asyncio
    async def test_save_writes_generated_by_update_and_insert(self):
        row = SimpleNamespace(content="", cycle_date="", refreshed_at="", generated_at=None, generated_by=None)
        resp = MarketResponse(content="d", cycle_date="2026-12-16", refreshed_at="x", generated_by="digest")
        with patch("backend.api.database.async_session", lambda: _Sess(row)):
            assert await bg._save_market_row(resp) is True
        assert row.generated_by == "digest"
        sess = _Sess(None)
        with patch("backend.api.database.async_session", lambda: sess):
            assert await bg._save_market_row(resp) is True
        assert sess.added[0].generated_by == "digest"

    @pytest.mark.asyncio
    async def test_save_failure_returns_false(self):
        def _boom():
            raise RuntimeError("db down")
        with patch("backend.api.database.async_session", _boom):
            assert await bg._save_market_row(_resp()) is False

    @pytest.mark.asyncio
    async def test_row_today_info_maps_null_to_ai(self):
        now = datetime.now().astimezone()
        row = SimpleNamespace(generated_at=now, generated_by=None)
        with patch("backend.api.database.async_session", lambda: _Sess(row)):
            today, by = await bg._market_row_today_info()
        assert by == "ai"

    @pytest.mark.asyncio
    async def test_migration_is_idempotent_sql(self):
        from backend.api import database as dbm
        conn = MagicMock()
        conn.execute = AsyncMock()
        await dbm._migrate_market_report_generated_by(conn)
        await dbm._migrate_market_report_generated_by(conn)
        sqls = [str(c.args[0]) for c in conn.execute.await_args_list]
        assert len(sqls) == 2 and all("ADD COLUMN IF NOT EXISTS generated_by" in q for q in sqls)

    def test_migration_registered_in_init(self):
        import inspect
        from backend.api import database as dbm
        assert "_migrate_market_report_generated_by(conn)" in inspect.getsource(dbm.init_db)

    def test_model_column_nullable(self):
        from backend.api.models import MarketReport
        assert MarketReport.__table__.c.generated_by.nullable is True

    def test_settings_registered_with_defaults(self):
        from backend.shared.helpers.settings import SEEDS
        by_key = {r[1]: r for r in SEEDS}
        assert by_key["genai.backup_provider_enabled"][3] is False
        assert by_key["genai.backup_base_url"][3] == ""
        assert by_key["genai.backup_model"][3] == ""
        assert by_key["genai.backup_timeout_s"][3] == 40

    @pytest.mark.asyncio
    async def test_health_content_freshness(self):
        from backend.api.routes import health
        with patch.object(bg, "_load_market_from_db",
                          new=AsyncMock(return_value=_resp("2020-01-01", gen="digest"))), \
             patch.object(bg, "_load_outlook_from_db", new=AsyncMock(return_value=None)):
            out = await health._content_freshness()
        assert out["market"]["generated_by"] == "digest" and out["market"]["status"] == "stale"
        assert "outlook" not in out

    @pytest.mark.asyncio
    async def test_health_content_never_raises(self):
        from backend.api.routes import health
        with patch.object(bg, "_load_market_from_db", new=AsyncMock(side_effect=RuntimeError("x"))):
            assert await health._content_freshness() == {}
