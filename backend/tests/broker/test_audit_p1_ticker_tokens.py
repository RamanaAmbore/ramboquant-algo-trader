"""Audit batch P1 + related: ticker failover, Kite pre-warm, Groww boot retry,
watchdog calendar gate, Kite heartbeat expiry probe.

Pure logic against real classes with stubbed network/SDK objects.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.brokers.kite_ticker import TickerManager

IST = timezone(timedelta(hours=5, minutes=30))


# ── (1) restart_with_account keeps the reactor + persists cool-off ────────


class TestRestartWithAccount:
    def _ticker(self):
        t = TickerManager()
        t._current_account = "ZG0790"
        t._started = True
        t._kws = MagicMock()
        return t

    def test_failover_does_not_kill_reactor(self, tmp_path, monkeypatch):
        monkeypatch.setenv("RAMBOQ_FAILOVER_COOLOFF_PATH", str(tmp_path / "c.json"))
        t = self._ticker()
        kws = t._kws
        with patch("time.sleep"), patch.object(t, "start") as start:
            t.restart_with_account("ak", "tok", "ZJ6294")
        kws.stop.assert_not_called()          # reactor.stop() never reached
        kws.close.assert_called_once()
        assert t.is_reactor_dead() is False
        start.assert_called_once_with("ak", "tok", account="ZJ6294")

    def test_cooloff_persisted_and_restored(self, tmp_path, monkeypatch):
        path = tmp_path / "c.json"
        monkeypatch.setenv("RAMBOQ_FAILOVER_COOLOFF_PATH", str(path))
        t = self._ticker()
        with patch("time.sleep"), patch.object(t, "start"):
            t.restart_with_account("ak", "tok", "ZJ6294")
        data = json.loads(path.read_text())
        assert "ZG0790" in data and time.time() - data["ZG0790"] < 5
        # A rebooted process (fresh manager) sees the cool-off.
        fresh = TickerManager()
        assert fresh.is_account_in_failover_cooloff("ZG0790") is True
        assert fresh.is_account_in_failover_cooloff("ZJ6294") is False

    def test_no_persistence_under_pytest_without_override(self, monkeypatch):
        monkeypatch.delenv("RAMBOQ_FAILOVER_COOLOFF_PATH", raising=False)
        assert TickerManager._failover_cooloff_path() is None

    def test_corrupt_cooloff_file_is_ignored(self, tmp_path, monkeypatch):
        path = tmp_path / "c.json"
        path.write_text("{not json")
        monkeypatch.setenv("RAMBOQ_FAILOVER_COOLOFF_PATH", str(path))
        assert TickerManager().is_account_in_failover_cooloff("X") is False

    def test_recycle_uses_disconnect_keep_reactor(self):
        t = self._ticker()
        conn = MagicMock()
        conn.kite.api_key, conn.kite.access_token = "ak", "tok"
        with patch("backend.brokers.connections.Connections") as C, \
                patch.object(t, "disconnect_keep_reactor") as dkr, \
                patch.object(t, "stop") as stop, \
                patch.object(t, "start"):
            C.return_value.conn = {"ZG0790": conn}
            t.recycle()
        dkr.assert_called_once()
        stop.assert_not_called()


class TestPickAccountCooloff:
    def test_cooled_account_tried_last(self):
        from backend.brokers.service import app as svc

        ticker = MagicMock()
        ticker.is_account_in_failover_cooloff.side_effect = lambda a: a == "A"
        seen = []

        def resolve(acct, validate=False):
            seen.append(acct)
            return ("k", "t")

        with patch.object(svc, "_kite_failover_list", return_value=["A", "B"]), \
                patch.object(svc, "_resolve_kite_creds", side_effect=resolve), \
                patch("backend.brokers.kite_ticker.get_ticker", return_value=ticker):
            _k, _t, acct = svc._pick_kite_account()
        assert acct == "B" and seen == ["B"]

    def test_all_cooled_still_returns_one(self):
        from backend.brokers.service import app as svc

        ticker = MagicMock()
        ticker.is_account_in_failover_cooloff.return_value = True
        with patch.object(svc, "_kite_failover_list", return_value=["A"]), \
                patch.object(svc, "_resolve_kite_creds", return_value=("k", "t")), \
                patch("backend.brokers.kite_ticker.get_ticker", return_value=ticker):
            assert svc._pick_kite_account()[2] == "A"

    def test_cooloff_lookup_failure_does_not_break_pick(self):
        from backend.brokers.service import app as svc

        with patch.object(svc, "_kite_failover_list", return_value=["A"]), \
                patch.object(svc, "_resolve_kite_creds", return_value=("k", "t")), \
                patch("backend.brokers.kite_ticker.get_ticker", side_effect=RuntimeError):
            assert svc._pick_kite_account()[2] == "A"


# ── (2) credential validation + pre-warm ──────────────────────────────────


class TestResolveCredsValidation:
    def _conn(self, token="tok"):
        c = MagicMock()
        c.api_key = "ak"
        c.get_access_token.return_value = token
        return c

    def test_validate_probes_connection(self):
        from backend.brokers.service import app as svc

        conn = self._conn()
        with patch("backend.brokers.connections.Connections") as C:
            C.return_value.conn = {"Z": conn}
            assert svc._resolve_kite_creds("Z", validate=True) == ("ak", "tok")
        conn.get_kite_conn.assert_called_once_with(test_conn=True)

    def test_default_skips_probe(self):
        from backend.brokers.service import app as svc

        conn = self._conn()
        with patch("backend.brokers.connections.Connections") as C:
            C.return_value.conn = {"Z": conn}
            svc._resolve_kite_creds("Z")
        conn.get_kite_conn.assert_not_called()

    def test_failed_validation_withholds_token(self):
        from backend.brokers.service import app as svc

        conn = self._conn()
        conn.get_kite_conn.side_effect = RuntimeError("login blocked")
        with patch("backend.brokers.connections.Connections") as C:
            C.return_value.conn = {"Z": conn}
            assert svc._resolve_kite_creds("Z", validate=True) == (None, None)

    def test_failover_candidates_and_morning_restart_validate(self):
        from backend.brokers.service import app as svc

        with patch.object(svc, "_resolve_kite_creds", return_value=("k", "t")) as r, \
                patch.object(svc, "_is_login_cooling_off", return_value=False):
            svc._first_live_failover_candidate(["A"])
        assert r.call_args.kwargs == {"validate": True}

        ticker = MagicMock()
        ticker.status.return_value = {"started": False}
        ticker._tick_buffer = object()
        with patch("backend.brokers.kite_ticker.get_ticker", return_value=ticker), \
                patch.object(svc, "_pick_kite_account", return_value=(None, None, "")) as p:
            svc._restart_ticker_for_new_day()
        p.assert_called_once_with(validate=True)


class TestPrewarmForceStale:
    def _now(self):
        return datetime(2026, 12, 17, 6, 5, tzinfo=IST)

    def test_stale_token_cleared(self):
        from backend.brokers.service.app import _prewarm_force_stale_kite_token

        conn = MagicMock()
        conn._conn_created_at = datetime(2026, 12, 16, 9, 0, tzinfo=IST)
        conn._access_token = "old"
        with patch("backend.brokers.connections._save_cached_token") as save:
            assert _prewarm_force_stale_kite_token(conn, "Z", self._now()) is True
        assert conn._access_token is None
        save.assert_called_once_with("Z", "")

    def test_never_minted_is_cleared(self):
        from backend.brokers.service.app import _prewarm_force_stale_kite_token

        conn = MagicMock()
        conn._conn_created_at = None
        with patch("backend.brokers.connections._save_cached_token"):
            assert _prewarm_force_stale_kite_token(conn, "Z", self._now()) is True

    def test_fresh_token_untouched(self):
        from backend.brokers.service.app import _prewarm_force_stale_kite_token

        conn = MagicMock()
        conn._conn_created_at = datetime(2026, 12, 17, 6, 2, tzinfo=IST)
        conn._access_token = "new"
        assert _prewarm_force_stale_kite_token(conn, "Z", self._now()) is False
        assert conn._access_token == "new"

    def test_cache_clear_failure_is_swallowed(self):
        from backend.brokers.service.app import _prewarm_force_stale_kite_token

        conn = MagicMock()
        conn._conn_created_at = None
        with patch("backend.brokers.connections._save_cached_token", side_effect=OSError):
            assert _prewarm_force_stale_kite_token(conn, "Z", self._now()) is True


# ── (3) Groww boot failure retried; (12) Kite expiry probe ────────────────


def _groww(groww=None, import_error=None, created=0.0):
    from backend.brokers.connections import GrowwConnection

    c = object.__new__(GrowwConnection)
    c.account = "GW"
    c._groww = groww
    c._import_error = import_error
    c._conn_created_at = created
    c._login_blocked_until = 0.0
    c._access_token = None
    c._login_lock = threading.Lock()
    return c


class TestGrowwBootRetry:
    def test_none_handle_is_expired(self):
        assert _groww(import_error=RuntimeError("totp"))._is_token_expired() is True

    def test_missing_sdk_is_not_expired(self):
        assert _groww(import_error=ImportError("growwapi"))._is_token_expired() is False

    def test_get_groww_conn_retries_when_none(self):
        c = _groww(import_error=RuntimeError("boom"))
        handle = object()

        def fake_refresh():
            c._groww = handle

        with patch.object(c, "refresh", side_effect=fake_refresh) as r:
            assert c.get_groww_conn() is handle
        r.assert_called_once()

    def test_get_groww_conn_still_raises_when_retry_fails(self):
        c = _groww(import_error=RuntimeError("boom"))
        with patch.object(c, "refresh"):
            with pytest.raises(RuntimeError, match="not initialised"):
                c.get_groww_conn()

    def test_missing_sdk_never_refreshes(self):
        c = _groww(import_error=ImportError("x"))
        with patch.object(c, "refresh") as r:
            with pytest.raises(RuntimeError):
                c.get_groww_conn()
        r.assert_not_called()


class TestKiteIsTokenExpired:
    def _kite(self, token, created):
        from backend.brokers.connections import KiteConnection

        c = object.__new__(KiteConnection)
        c._access_token = token
        c._conn_created_at = created
        return c

    def test_tokenless_is_expired(self):
        from backend.shared.helpers.date_time_utils import timestamp_indian

        assert self._kite(None, timestamp_indian())._is_token_expired() is True

    def test_fresh_token_not_expired(self):
        from backend.shared.helpers.date_time_utils import timestamp_indian

        assert self._kite("t", timestamp_indian())._is_token_expired() is False

    def test_old_session_expired(self):
        from backend.shared.helpers.date_time_utils import timestamp_indian

        old = timestamp_indian() - timedelta(hours=48)
        assert self._kite("t", old)._is_token_expired() is True

    def test_accepts_explicit_now(self):
        from backend.shared.helpers.date_time_utils import timestamp_indian

        now = timestamp_indian()
        assert self._kite("t", now)._is_token_expired(now) is False


# ── (4) async calendar gate for watchdog Phase 2b ─────────────────────────


class TestAnySegmentOpenNow:
    def _run(self, coro):
        return asyncio.new_event_loop().run_until_complete(coro)

    def test_open_when_a_segment_is_open(self):
        from backend.brokers.service import calendar_gate as cg

        with patch.object(cg, "_segments_config", return_value={"a": {}, "b": {}}), \
                patch.object(cg, "_segment_open_now",
                             new=AsyncMock(side_effect=[False, True])):
            assert self._run(cg.any_segment_open_now()) is True

    def test_closed_when_all_closed(self):
        from backend.brokers.service import calendar_gate as cg

        with patch.object(cg, "_segments_config", return_value={"a": {}}), \
                patch.object(cg, "_segment_open_now", new=AsyncMock(return_value=False)):
            assert self._run(cg.any_segment_open_now()) is False

    def test_segment_error_fails_open(self):
        from backend.brokers.service import calendar_gate as cg

        with patch.object(cg, "_segments_config", return_value={"a": {}}), \
                patch.object(cg, "_segment_open_now",
                             new=AsyncMock(side_effect=RuntimeError("db"))):
            assert self._run(cg.any_segment_open_now()) is True

    def test_outer_error_fails_open(self):
        from backend.brokers.service import calendar_gate as cg

        with patch.object(cg, "_segments_config", side_effect=RuntimeError("cfg")):
            assert self._run(cg.any_segment_open_now()) is True

    def test_segment_open_now_uses_async_calendar_inputs(self):
        """Holiday read through the async helper drives the verdict: an NSE
        holiday at 11:00 is closed even though the clock is in-session."""
        from backend.brokers.service import calendar_gate as cg

        now = datetime(2026, 12, 17, 11, 0, tzinfo=IST)
        seg = {"holiday_exchange": "NSE", "evening_open_on_holidays": False,
               "sessions": [{"start": "09:15", "end": "15:30"}],
               "hours_start": "09:15", "hours_end": "15:30"}
        with patch("backend.brokers.broker_apis._read_market_holidays_async",
                   new=AsyncMock(return_value={now.date()})), \
                patch("backend.brokers.broker_apis._read_special_sessions_async",
                      new=AsyncMock(return_value=[])):
            assert self._run(cg._segment_open_now(seg, now)) is False
        with patch("backend.brokers.broker_apis._read_market_holidays_async",
                   new=AsyncMock(return_value=set())), \
                patch("backend.brokers.broker_apis._read_special_sessions_async",
                      new=AsyncMock(return_value=[])):
            assert self._run(cg._segment_open_now(seg, now)) is True

    def test_mcx_close_comes_from_exchange_schedule(self):
        from datetime import time as dtime
        from backend.brokers.service import calendar_gate as cg

        now = datetime(2026, 12, 17, 23, 45, tzinfo=IST)  # Thursday
        seg = {"holiday_exchange": "MCX", "evening_open_on_holidays": True,
               "sessions": [{"start": "09:00", "end": "23:30"}],
               "hours_start": "09:00", "hours_end": "23:30"}
        with patch.object(cg, "resolve_mcx_gate_bounds",
                          new=AsyncMock(return_value=(dtime(8, 0), dtime(23, 55)))), \
                patch("backend.brokers.broker_apis._read_market_holidays_async",
                      new=AsyncMock(return_value=set())), \
                patch("backend.brokers.broker_apis._read_special_sessions_async",
                      new=AsyncMock(return_value=[])):
            assert self._run(cg._segment_open_now(seg, now)) is True


class TestGrowwRetryHonoursCooloff:
    """The boot-failure retry must go through refresh()'s real cool-off gate
    (a None handle is indistinguishable from "not blocked" via the helper's
    return value alone)."""

    def test_inside_cooloff_no_mint(self):
        c = _groww(import_error=RuntimeError("totp"))
        c._login_blocked_until = time.time() + 100
        with patch.object(c, "_build") as build, \
                patch("backend.brokers.connections._load_cached_token") as load:
            with pytest.raises(RuntimeError, match="not initialised"):
                c.get_groww_conn()
        build.assert_not_called()
        load.assert_not_called()

    def test_past_cooloff_mints_exactly_once(self):
        c = _groww(import_error=RuntimeError("totp"))
        c._login_blocked_until = time.time() - 1
        handle = object()

        def fake_build():
            c._groww = handle

        with patch.object(c, "_build", side_effect=fake_build) as build, \
                patch("backend.brokers.connections._load_cached_token",
                      return_value=(None, None)), \
                patch("backend.brokers.connections._save_cached_token"), \
                patch("backend.brokers.connections._cross_process_login_lock"):
            assert c.get_groww_conn() is handle
        build.assert_called_once()

    def test_failed_retry_sets_cooloff_and_does_not_remint_next_call(self):
        c = _groww(import_error=RuntimeError("totp"))
        with patch.object(c, "_build") as build, \
                patch("backend.brokers.connections._load_cached_token",
                      return_value=(None, None)), \
                patch("backend.brokers.connections._save_cached_token"), \
                patch("backend.brokers.connections._cross_process_login_lock"):
            for _ in range(3):
                with pytest.raises(RuntimeError):
                    c.get_groww_conn()
        assert build.call_count == 1                  # cool-off blocked calls 2 and 3
        assert c._login_blocked_until > time.time() + 100

    def test_repeat_failures_log_warning_not_error(self):
        from backend.brokers import connections as conn_mod
        c = _groww(import_error=RuntimeError("totp"))
        c._login_blocked_until = 0.0
        with patch.object(conn_mod, "logger") as log, \
                patch.object(c, "_build"), \
                patch("backend.brokers.connections._load_cached_token",
                      return_value=(None, None)), \
                patch("backend.brokers.connections._save_cached_token"), \
                patch("backend.brokers.connections._cross_process_login_lock"):
            c.refresh()
        log.error.assert_not_called()                 # refresh() itself never ERRORs
        assert log.warning.called


class TestKiteHeartbeatRollover:
    """Closed-day case: a token minted after 06:00 stays healthy until the
    NEXT 06:00 IST rollover, not 23 h after minting."""

    def _kite(self, token, created):
        from backend.brokers.connections import KiteConnection

        c = object.__new__(KiteConnection)
        c._access_token = token
        c._conn_created_at = created
        return c

    @staticmethod
    def _ist(day, h, m=0):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        return datetime(2026, 12, day, h, m, tzinfo=ZoneInfo("Asia/Kolkata"))

    def test_closed_day_before_rollover_not_expired_even_past_23h(self):
        # minted Sat 06:10, probed Sun 05:30 (23h20m old, rollover not yet passed)
        c = self._kite("t", self._ist(19, 6, 10))
        assert c._is_token_expired(self._ist(20, 5, 30)) is False

    def test_expired_once_rollover_passed(self):
        c = self._kite("t", self._ist(19, 6, 10))
        assert c._is_token_expired(self._ist(20, 6, 1)) is True

    def test_minted_before_rollover_expires_at_that_rollover(self):
        c = self._kite("t", self._ist(19, 5, 0))
        assert c._is_token_expired(self._ist(19, 6, 0)) is True
        assert c._is_token_expired(self._ist(19, 5, 59)) is False

    def test_unknown_age_with_token_is_not_expired(self):
        assert self._kite("t", None)._is_token_expired(self._ist(20, 12)) is False

    def test_tokenless_still_expired(self):
        assert self._kite(None, self._ist(20, 6, 5))._is_token_expired(self._ist(20, 7)) is True
