"""#47 (test runs on a server install must never reach the prod DB) and #32 (a Kite Console
login failure is a handled `login_failed` outcome, not an 'unexpected failure' crash)."""
from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.api import database as dbm
from backend.shared.helpers import db_guard
from scripts import kite_console_login_helpers as lh
from scripts import capture_metrics as cm
from scripts import kite_console_pnl_sync as mod


class TestTestDbGuard:
    def test_server_install_refuses_prod_db_under_pytest(self):
        with pytest.raises(RuntimeError, match="TEST-DB-GUARD"):
            db_guard.guard_test_db_name("ramboq", pytest_running=True, install="main", env={})
        with pytest.raises(RuntimeError):  # a dev install still must not reach the shared prod DB
            db_guard.guard_test_db_name("ramboq", pytest_running=True, install="dev", env={})

    def test_override_redirects(self):
        env = {"RAMBOQ_TEST_DB_NAME": "scratch"}
        assert db_guard.guard_test_db_name("ramboq", pytest_running=True, install="main", env=env) == "scratch"

    def test_explicit_opt_in(self):
        env = {"RAMBOQ_TEST_ALLOW_PROD_DB": "1"}
        assert db_guard.guard_test_db_name("ramboq", pytest_running=True, install="main", env=env) == "ramboq"

    def test_laptop_dev_db_and_non_pytest_unaffected(self):
        assert db_guard.guard_test_db_name("ramboq", pytest_running=True, install=None, env={}) == "ramboq"
        assert db_guard.guard_test_db_name("ramboq_dev", pytest_running=True, install="dev", env={}) == "ramboq_dev"
        assert db_guard.guard_test_db_name("ramboq", pytest_running=False, install="main", env={}) == "ramboq"

    def test_urls_go_through_guard(self):
        import inspect
        assert "guard_test_db_name(" in inspect.getsource(dbm._build_url)
        assert "guard_test_db_name(" in inspect.getsource(dbm._build_shared_url)


class TestCaptureMetricsPytestEnv:
    def test_pytest_subprocess_gets_unused_db(self, monkeypatch):
        seen = {}

        def fake_run(cmd, **kw):
            seen["env"] = kw.get("env")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")
        monkeypatch.delenv("RAMBOQ_TEST_DB_NAME", raising=False)
        monkeypatch.setattr(subprocess, "run", fake_run)
        cm._run([sys.executable, "-m", "pytest", "-q"])
        assert seen["env"]["RAMBOQ_TEST_DB_NAME"] == "ramboq_metrics_unused"
        cm._run(["echo", "x"])
        assert seen["env"] is None


class TestConsoleLoginFailureHandled:
    def test_login_exception_becomes_login_failed(self, monkeypatch):
        conn = MagicMock()
        conn.account = "ZZ9999"
        conn.is_login_cooling_off.return_value = False
        conn._attempt_login_with_cooloff.side_effect = mod.ConsoleLoginError("no Reports link")
        monkeypatch.setattr(mod, "shutdown_console_browser", lambda c: None)
        res = mod._console_login_and_scrape_sync(conn, plan=None, ledger_range=None)
        assert res == {"login_ok": False, "login_failed": True, "chunks": []}

    def test_reports_timeout_recovers_after_one_reload(self, monkeypatch):
        class PWTimeout(Exception):
            pass

        class PWError(Exception):
            pass
        fake = types.ModuleType("playwright.sync_api")
        fake.TimeoutError, fake.Error = PWTimeout, PWError
        monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
        monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
        page = MagicMock()
        link = page.get_by_role.return_value
        link.wait_for.side_effect = [None]
        assert lh.reports_after_reload(page, lambda: False) is True
        page.reload.assert_called_once()
        link.wait_for.side_effect = PWTimeout("t")
        assert lh.reports_after_reload(page, lambda: False) is False
        page.reload.reset_mock()
        assert lh.reports_after_reload(page, lambda: True) is False
        page.reload.assert_not_called()
