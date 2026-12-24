"""GAP-71: saving an agent with a fire_at_time that already passed warns."""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from backend.api.routes import agents
from backend.api.routes.agents_fire_at import fire_at_extra

NOW = SimpleNamespace(hour=12, minute=0)


def test_past_time_warns():
    out = fire_at_extra("09:30", NOW)
    assert "will not fire until tomorrow" in out["warnings"][0] and "09:30" in out["warnings"][0]


def test_future_time_and_inside_window_do_not_warn():
    assert fire_at_extra("15:00", NOW) == {}
    assert fire_at_extra("12:00", NOW) == {}
    assert fire_at_extra("11:55", NOW) == {}  # still inside the 6-minute window


def test_unset_or_malformed_never_warns():
    assert fire_at_extra(None, NOW) == {} and fire_at_extra("", NOW) == {}
    assert fire_at_extra("noon", NOW) == {}


def test_unpadded_time_is_parsed():
    assert "warnings" in fire_at_extra("9:5", NOW)


def test_uses_ist_clock_when_not_given():
    from unittest.mock import patch
    with patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=NOW):
        assert "warnings" in fire_at_extra("01:00")


def test_create_and_update_responses_carry_the_warning():
    assert "fire_at_extra(data.fire_at_time)" in inspect.getsource(agents.AgentController.create_agent.fn)
    assert "fire_at_extra(data.fire_at_time)" in inspect.getsource(agents.AgentController.update_agent.fn)
