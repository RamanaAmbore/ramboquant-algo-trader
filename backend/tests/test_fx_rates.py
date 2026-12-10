"""
Tests for `backend/shared/helpers/fx_rates.py` — the navbar currency
selector's FX rate fetch + 2-tier cache — and `GET /api/meta/fx-rates`.

Real endpoint verification (done once, outside this test run, via a
live `curl`, 2026-12-09):

    curl -s -m 5 https://api.exchangerate-api.com/v4/latest/INR

returned (truncated):

    {"provider": "...", "base": "INR", "date": "2026-12-10",
     "time_last_updated": 1796860802,
     "rates": {"INR": 1, "AED": 0.0396, ..., "USD": 0.0108, ...}}

Confirmed: `base` is `"INR"`, `rates.USD` = 0.0108 — i.e. 1 INR =
0.0108 USD, so a frontend consumer MULTIPLIES an INR amount by
`rates["USD"]` to get USD (not divide). 166 currencies were present.
None of this real network/endpoint shape is exercised by the tests
below — every test monkeypatches `_fetch_remote`/`_db_read`/`_db_write`
so the suite never makes a real HTTP call or touches a real DB.
"""

from __future__ import annotations

import json

import pytest
import pytest_asyncio

from backend.shared.helpers import fx_rates


# ───────────────────────────────────────────────────────────────────────
#  Isolation — every test gets a clean module-level cache/lock state so
#  order never leaks between cases.
# ───────────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _reset_fx_state():
    saved = dict(fx_rates._state)
    fx_rates._state.update({
        "rates": None, "as_of": None, "fetched_at": None, "next_retry_at": None,
    })
    yield
    fx_rates._state.clear()
    fx_rates._state.update(saved)


def _iso(dt):
    return fx_rates._iso(dt)


def _now():
    return fx_rates._now_utc()


# ───────────────────────────────────────────────────────────────────────
#  _parse — validation
# ───────────────────────────────────────────────────────────────────────

class TestParse:
    def test_valid_payload_parses_and_cleans(self):
        out = fx_rates._parse({"base": "INR", "date": "2026-12-10", "rates": {"usd": 0.0108, "eur": 0.0099}})
        assert out is not None
        assert out["rates"] == {"USD": 0.0108, "EUR": 0.0099}
        assert out["as_of"] == "2026-12-10"

    def test_non_inr_base_is_rejected(self):
        assert fx_rates._parse({"base": "USD", "rates": {"INR": 92.5}}) is None

    def test_missing_base_is_tolerated(self):
        out = fx_rates._parse({"rates": {"USD": 0.0108}})
        assert out is not None
        assert out["rates"] == {"USD": 0.0108}

    def test_non_dict_payload_rejected(self):
        assert fx_rates._parse(["not", "a", "dict"]) is None
        assert fx_rates._parse(None) is None

    def test_missing_or_non_dict_rates_rejected(self):
        assert fx_rates._parse({"base": "INR"}) is None
        assert fx_rates._parse({"base": "INR", "rates": "nope"}) is None
        assert fx_rates._parse({"base": "INR", "rates": {}}) is None

    def test_non_finite_and_non_positive_rates_dropped(self):
        out = fx_rates._parse({
            "base": "INR",
            "rates": {
                "USD": 0.0108,
                "BAD1": float("nan"),
                "BAD2": float("inf"),
                "BAD3": -1.0,
                "BAD4": 0.0,
                "BAD5": None,
                "BAD6": "garbage",
            },
        })
        assert out is not None
        assert out["rates"] == {"USD": 0.0108}

    def test_all_rates_invalid_is_a_failure(self):
        assert fx_rates._parse({"base": "INR", "rates": {"BAD": "x"}}) is None


# ───────────────────────────────────────────────────────────────────────
#  get_fx_rates — orchestration
# ───────────────────────────────────────────────────────────────────────

class TestGetFxRates:
    @pytest.mark.asyncio
    async def test_cold_fetch_success_parses_and_caches(self, monkeypatch):
        calls = {"fetch": 0, "db_write": 0}

        def fake_fetch():
            calls["fetch"] += 1
            return {"rates": {"USD": 0.0108, "EUR": 0.0099}, "as_of": "2026-12-10"}

        async def fake_db_write(rates, as_of, fetched_at):
            calls["db_write"] += 1

        monkeypatch.setattr(fx_rates, "_fetch_remote", fake_fetch)
        monkeypatch.setattr(fx_rates, "_db_read", lambda: None)
        monkeypatch.setattr(fx_rates, "_db_write", fake_db_write)

        result = await fx_rates.get_fx_rates()

        assert calls["fetch"] == 1
        assert calls["db_write"] == 1
        assert result["base"] == "INR"
        assert result["rates"] == {"USD": 0.0108, "EUR": 0.0099}
        assert result["as_of"] == "2026-12-10"
        assert result["stale"] is False
        assert fx_rates._state["fetched_at"] is not None

    @pytest.mark.asyncio
    async def test_cached_hit_within_24h_ttl_does_not_refetch(self, monkeypatch):
        fx_rates._state.update({
            "rates": {"USD": 0.0108},
            "as_of": "2026-12-09",
            "fetched_at": _iso(_now()),
            "next_retry_at": None,
        })

        def fail_if_called():
            raise AssertionError("_fetch_remote must not be called on a fresh (<24h) cache hit")

        monkeypatch.setattr(fx_rates, "_fetch_remote", fail_if_called)

        result = await fx_rates.get_fx_rates()

        assert result["rates"] == {"USD": 0.0108}
        assert result["stale"] is False

    @pytest.mark.asyncio
    async def test_concurrent_cold_calls_produce_one_fetch(self, monkeypatch):
        """Two callers racing past the 24h TTL at once must serialize
        behind `_lock` and produce exactly one outbound fetch."""
        import asyncio

        calls = {"fetch": 0}

        def fake_fetch():
            calls["fetch"] += 1
            return {"rates": {"USD": 0.0108}, "as_of": "2026-12-10"}

        monkeypatch.setattr(fx_rates, "_fetch_remote", fake_fetch)
        monkeypatch.setattr(fx_rates, "_db_read", lambda: None)
        monkeypatch.setattr(fx_rates, "_db_write", _noop_db_write)

        results = await asyncio.gather(
            fx_rates.get_fx_rates(), fx_rates.get_fx_rates(), fx_rates.get_fx_rates(),
        )

        assert calls["fetch"] == 1
        for r in results:
            assert r["rates"] == {"USD": 0.0108}

    @pytest.mark.asyncio
    async def test_fetch_failure_falls_back_to_in_process_cache_within_7_days(self, monkeypatch):
        old_fetched_at = _iso(_now() - fx_rates.timedelta(days=3))
        fx_rates._state.update({
            "rates": {"USD": 0.0105},
            "as_of": "2026-12-06",
            "fetched_at": old_fetched_at,
            "next_retry_at": None,
        })

        monkeypatch.setattr(fx_rates, "_fetch_remote", lambda: None)
        monkeypatch.setattr(fx_rates, "_db_read", lambda: None)

        result = await fx_rates.get_fx_rates()

        assert result["rates"] == {"USD": 0.0105}
        assert result["as_of"] == "2026-12-06"
        assert result["stale"] is True

    @pytest.mark.asyncio
    async def test_fetch_failure_falls_back_to_db_cache_when_in_process_empty(self, monkeypatch):
        db_fetched_at = _iso(_now() - fx_rates.timedelta(days=1))
        db_row = {"rates": {"USD": 0.0107}, "as_of": "2026-12-08", "fetched_at": db_fetched_at}

        monkeypatch.setattr(fx_rates, "_fetch_remote", lambda: None)
        monkeypatch.setattr(fx_rates, "_db_read", lambda: db_row)

        result = await fx_rates.get_fx_rates()

        assert result["rates"] == {"USD": 0.0107}
        assert result["as_of"] == "2026-12-08"
        assert result["stale"] is True

    @pytest.mark.asyncio
    async def test_fetch_failure_with_no_cache_returns_unavailable(self, monkeypatch):
        monkeypatch.setattr(fx_rates, "_fetch_remote", lambda: None)
        monkeypatch.setattr(fx_rates, "_db_read", lambda: None)

        result = await fx_rates.get_fx_rates()

        assert result["base"] == "INR"
        assert result["rates"] is None
        assert result["as_of"] is None
        assert result["stale"] is True

    @pytest.mark.asyncio
    async def test_fetch_failure_with_cache_older_than_7_days_returns_unavailable(self, monkeypatch):
        """Both tiers exist but are beyond the 7-day staleness ceiling —
        must never be served as if they were usable."""
        stale_ts = _iso(_now() - fx_rates.timedelta(days=9))
        fx_rates._state.update({
            "rates": {"USD": 0.0100},
            "as_of": "2026-12-01",
            "fetched_at": stale_ts,
            "next_retry_at": None,
        })
        db_row = {"rates": {"USD": 0.0099}, "as_of": "2026-11-30", "fetched_at": stale_ts}

        monkeypatch.setattr(fx_rates, "_fetch_remote", lambda: None)
        monkeypatch.setattr(fx_rates, "_db_read", lambda: db_row)

        result = await fx_rates.get_fx_rates()

        assert result["rates"] is None
        assert result["stale"] is True

    @pytest.mark.asyncio
    async def test_cold_start_hydrates_from_db_without_a_live_fetch(self, monkeypatch):
        """A freshly restarted process (empty in-process cache) with a
        recent DB row must serve it WITHOUT making a live fetch."""
        db_fetched_at = _iso(_now() - fx_rates.timedelta(hours=2))
        db_row = {"rates": {"USD": 0.0109}, "as_of": "2026-12-09", "fetched_at": db_fetched_at}

        def fail_if_called():
            raise AssertionError("must not fetch live when a fresh DB row exists on cold start")

        monkeypatch.setattr(fx_rates, "_fetch_remote", fail_if_called)
        monkeypatch.setattr(fx_rates, "_db_read", lambda: db_row)

        result = await fx_rates.get_fx_rates()

        assert result["rates"] == {"USD": 0.0109}
        assert result["stale"] is False

    @pytest.mark.asyncio
    async def test_retry_after_window_skips_refetch_during_outage(self, monkeypatch):
        """After one failed fetch, a second call inside the retry-after
        window must not pay the fetch cost again — it falls back to
        whatever in-process cache is still within the 7-day ceiling."""
        old_fetched_at = _iso(_now() - fx_rates.timedelta(days=2))
        fx_rates._state.update({
            "rates": {"USD": 0.0106},
            "as_of": "2026-12-07",
            "fetched_at": old_fetched_at,
            "next_retry_at": None,
        })
        calls = {"fetch": 0}

        def fake_fetch():
            calls["fetch"] += 1
            return None

        monkeypatch.setattr(fx_rates, "_fetch_remote", fake_fetch)
        monkeypatch.setattr(fx_rates, "_db_read", lambda: None)

        first = await fx_rates.get_fx_rates()
        assert first["stale"] is True
        assert calls["fetch"] == 1
        assert fx_rates._state["next_retry_at"] is not None

        # Force the TTL check to look "due for refresh" again by
        # rewinding fetched_at into the past WITHOUT clearing
        # next_retry_at — simulates a second call shortly after the
        # first failure, still inside the retry-after window.
        fx_rates._state["fetched_at"] = old_fetched_at

        second = await fx_rates.get_fx_rates()
        assert calls["fetch"] == 1, "must not re-attempt fetch inside the retry-after window"
        assert second["rates"] == {"USD": 0.0106}
        assert second["stale"] is True

    @pytest.mark.asyncio
    async def test_db_write_failure_never_blocks_returning_fresh_rates(self, monkeypatch):
        async def boom(*a, **kw):
            raise RuntimeError("db unavailable")

        monkeypatch.setattr(fx_rates, "_fetch_remote", lambda: {"rates": {"USD": 0.0108}, "as_of": "2026-12-10"})
        monkeypatch.setattr(fx_rates, "_db_read", lambda: None)
        # Exercise the REAL _db_write (not a stand-in) so the try/except
        # inside it is what's actually under test here.
        import backend.shared.helpers.settings as settings_mod
        async def raising_set_string(*a, **kw):
            raise RuntimeError("db unavailable")
        monkeypatch.setattr(settings_mod, "set_string", raising_set_string)

        result = await fx_rates.get_fx_rates()

        assert result["rates"] == {"USD": 0.0108}
        assert result["stale"] is False


async def _noop_db_write(*a, **kw):
    pass


# ───────────────────────────────────────────────────────────────────────
#  _db_read — DB-row validation (malformed JSON / shape never raises)
# ───────────────────────────────────────────────────────────────────────

class TestDbRead:
    def test_missing_row_returns_none(self, monkeypatch):
        import backend.shared.helpers.settings as settings_mod
        monkeypatch.setattr(settings_mod, "get_string", lambda key, default="": default)
        assert fx_rates._db_read() is None

    def test_malformed_json_returns_none(self, monkeypatch):
        import backend.shared.helpers.settings as settings_mod
        monkeypatch.setattr(settings_mod, "get_string", lambda key, default="": "{not json")
        assert fx_rates._db_read() is None

    def test_missing_fetched_at_returns_none(self, monkeypatch):
        import backend.shared.helpers.settings as settings_mod
        raw = json.dumps({"rates": {"USD": 0.01}, "as_of": "2026-12-09"})
        monkeypatch.setattr(settings_mod, "get_string", lambda key, default="": raw)
        assert fx_rates._db_read() is None

    def test_valid_row_round_trips(self, monkeypatch):
        import backend.shared.helpers.settings as settings_mod
        raw = json.dumps({"rates": {"USD": 0.0108}, "as_of": "2026-12-09", "fetched_at": "2026-12-09T00:00:00+00:00"})
        monkeypatch.setattr(settings_mod, "get_string", lambda key, default="": raw)
        out = fx_rates._db_read()
        assert out["rates"] == {"USD": 0.0108}
        assert out["fetched_at"] == "2026-12-09T00:00:00+00:00"


# ───────────────────────────────────────────────────────────────────────
#  Route — GET /api/meta/fx-rates
# ───────────────────────────────────────────────────────────────────────

class TestFxRatesRoute:
    @pytest.mark.asyncio
    async def test_route_returns_expected_shape_with_no_auth(self, async_client, monkeypatch):
        async def fake_get_fx_rates():
            return {"base": "INR", "rates": {"USD": 0.0108}, "as_of": "2026-12-10", "stale": False}

        monkeypatch.setattr("backend.api.routes.meta.get_fx_rates", fake_get_fx_rates)

        resp = await async_client.get("/api/meta/fx-rates")

        assert resp.status_code == 200
        body = resp.json()
        assert body["base"] == "INR"
        assert body["rates"] == {"USD": 0.0108}
        assert body["as_of"] == "2026-12-10"
        assert body["stale"] is False

    @pytest.mark.asyncio
    async def test_route_never_requires_a_bearer_token(self, async_client, monkeypatch):
        """No Authorization header is sent at all — the route must not
        401. Confirms it's reachable the same way GET /api/auth/firm-nav
        is (no guard, no global auth middleware blocking it)."""
        async def fake_get_fx_rates():
            return {"base": "INR", "rates": None, "as_of": None, "stale": True}

        monkeypatch.setattr("backend.api.routes.meta.get_fx_rates", fake_get_fx_rates)

        resp = await async_client.get("/api/meta/fx-rates")

        assert resp.status_code == 200
        assert resp.json()["rates"] is None
        assert resp.json()["stale"] is True

    @pytest.mark.asyncio
    async def test_route_always_200_even_when_unavailable(self, async_client, monkeypatch):
        async def fake_get_fx_rates():
            return {"base": "INR", "rates": None, "as_of": None, "stale": True}

        monkeypatch.setattr("backend.api.routes.meta.get_fx_rates", fake_get_fx_rates)

        resp = await async_client.get("/api/meta/fx-rates")

        assert resp.status_code == 200
