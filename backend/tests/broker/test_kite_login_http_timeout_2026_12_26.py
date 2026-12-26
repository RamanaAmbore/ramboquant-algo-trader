"""#57: every Kite login request is bounded (30 s) and a timeout counts toward the login cool-off."""
import threading
import time
from unittest.mock import MagicMock

import pytest
import requests

from backend.brokers import connections
from backend.brokers.connections import KiteConnection


def _conn(account="ZG_TIMEOUT57"):
    c = KiteConnection.__new__(KiteConnection)
    c.account, c._password, c.api_key, c._api_secret = account, "pw", "ak", "as"
    c.totp_token, c._source_ip = "JBSWY3DPEHPK3PXP", None
    c.login_url, c.twofa_url = "http://example.invalid/login", "http://example.invalid/twofa"
    c._access_token, c._initialized, c._login_lock = None, True, threading.Lock()
    c._conn_created_at, c._login_blocked_until, c._login_fail_streak = None, 0.0, 0
    c._blocked_alert_sent = False
    c.session, c.kite = MagicMock(), MagicMock()
    return c


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda *a, **k: None)


def test_timeout_constant_is_thirty_seconds():
    assert connections._KITE_LOGIN_HTTP_TIMEOUT_S == 30


def test_all_three_login_requests_carry_the_timeout():
    c = _conn()
    c.session.post.return_value.json.return_value = {"data": {"request_id": "r1"}}
    c.login()
    assert c.session.post.call_args.kwargs["timeout"] == 30
    c.totp_authenticate("r1")
    assert c.session.post.call_args.kwargs["timeout"] == 30
    c.session.get.side_effect = requests.exceptions.ConnectionError("http://localhost:8080/?request_token=abc&x=1")
    assert c._extract_request_token("http://kite/login") == "abc"
    assert c.session.get.call_args.kwargs["timeout"] == 30


def test_read_timeout_on_login_fails_the_attempt_and_counts_toward_cooloff():
    c = _conn()
    c.session.post.side_effect = requests.exceptions.ReadTimeout("read timeout=30")
    with pytest.raises(requests.exceptions.ReadTimeout):
        c._attempt_login_with_cooloff()  # real init_kite_conn -> login() times out; counted, then re-raised
    assert c._login_fail_streak == 1
    assert c._login_blocked_until > time.time()


def test_redirect_step_timeout_is_a_failed_login_not_a_hang():
    c = _conn()
    c.session.get.side_effect = requests.exceptions.ReadTimeout("read timeout=30")
    assert c._extract_request_token("http://kite/login") is None
    c.session.post.return_value.json.return_value = {"data": {"request_id": "r1"}}
    with pytest.raises(RuntimeError):
        c._attempt_login_with_cooloff()  # no request_token -> RuntimeError inside init, counted by the cool-off
    assert c._login_fail_streak == 1
