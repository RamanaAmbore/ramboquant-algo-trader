"""CFG-01: notifications.email_enabled must gate is_enabled('mail')."""
from backend.shared.helpers import settings as S
from backend.shared.helpers.utils import is_enabled


def test_email_toggle_off_disables_mail(monkeypatch):
    monkeypatch.setitem(S._CACHE, "notifications.email_enabled", "false")
    monkeypatch.delitem(S._CACHE, "notifications.mail_enabled", raising=False)
    assert is_enabled("mail") is False


def test_email_toggle_on_enables_mail(monkeypatch):
    monkeypatch.setitem(S._CACHE, "notifications.email_enabled", "true")
    monkeypatch.delitem(S._CACHE, "notifications.mail_enabled", raising=False)
    assert is_enabled("mail") is True


def test_mail_key_still_wins_when_present(monkeypatch):
    monkeypatch.setitem(S._CACHE, "notifications.mail_enabled", "false")
    monkeypatch.setitem(S._CACHE, "notifications.email_enabled", "true")
    assert is_enabled("mail") is False
