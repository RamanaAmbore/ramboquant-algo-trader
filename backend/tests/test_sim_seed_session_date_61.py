"""#61: a sim run seeds the trading-session date, not the calendar date, so a
start between midnight and the session reset keeps its first tick."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo.sim import driver
from backend.shared.helpers.session_anchor import session_date_of

IST = ZoneInfo("Asia/Kolkata")


@pytest.mark.parametrize("hour,expected", [(1, date(2026, 12, 31)), (10, date(2027, 1, 1))])
def test_seeded_date_is_the_session_date(hour, expected):
    d = driver.SimDriver.__new__(driver.SimDriver)
    d._sim_alert_state = {}
    d.started_at = datetime(2027, 1, 1, hour, 0, tzinfo=IST)
    d._start_init_recording(False, None, None, "s", "scripted")
    assert d._sim_alert_state["session_date"] == expected
    assert expected == session_date_of(d.started_at)
