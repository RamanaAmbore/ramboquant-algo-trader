"""GAP-86: yearly Muhurat coverage reminder."""
import asyncio
from datetime import date
from unittest.mock import MagicMock, patch

from backend.api.helpers import special_session_reminder as r


def test_reminder_needed_rules():
    assert not r.reminder_needed(date(2026, 8, 31), [])
    assert r.reminder_needed(date(2027, 10, 1), [date(2026, 11, 8)])
    assert not r.reminder_needed(date(2027, 10, 1), [date(2027, 11, 1)])


def test_check_logs_once_when_missing_and_never_raises():
    class _S:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def execute(self, q):
            m = MagicMock(); m.scalars.return_value.all.return_value = [date(2026, 11, 8)]; return m
    with patch("backend.api.database.async_session", lambda: _S()):
        assert asyncio.run(r.check_special_session_coverage(date(2027, 10, 5))) is True
        assert asyncio.run(r.check_special_session_coverage(date(2026, 12, 24))) is False
        assert asyncio.run(r.check_special_session_coverage(date(2027, 3, 1))) is False
    with patch("backend.api.database.async_session", side_effect=RuntimeError):
        assert asyncio.run(r.check_special_session_coverage(date(2027, 10, 5))) is False


def test_wired_into_daily_refresh():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "api/background_tasks/holiday_calendar.py").read_text()
    assert "check_special_session_coverage()" in src
