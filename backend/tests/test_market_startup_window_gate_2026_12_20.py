"""Startup spawn of the daily content cycle is gated to 05:30-08:00 IST."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api import background as bg


def _at(h, m):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime(2026, 12, 20, h, m, tzinfo=ZoneInfo("Asia/Kolkata"))


@pytest.mark.parametrize("h,m,expected", [
    (0, 26, False), (5, 29, False), (5, 30, True), (5, 45, True),
    (7, 59, True), (8, 0, False), (14, 0, False),
])
def test_window_predicate(h, m, expected):
    assert bg._startup_spawn_window_open(_at(h, m)) is expected
