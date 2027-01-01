"""#38: the action log tag and the alert tag come from one mapping."""
import inspect

import pytest

from backend.api.algo import actions, agent_engine, events, mode_tags


@pytest.mark.parametrize("mode,prefix", [
    ("sim", "[SIM] "), ("replay", "[REPLAY] "), ("halt", "[HALT] "),
    ("shadow", "[SHADOW] "), ("paper", "[PAPER] "),
    ("live", ""), ("noop", ""), ("other", ""),
])
def test_prefix_per_mode(mode, prefix):
    assert mode_tags.mode_prefix(mode) == prefix


def test_engine_and_actions_share_the_mapping():
    assert agent_engine._MODE_TAG_FOR is mode_tags.MODE_TAG_FOR
    assert actions.mode_prefix is mode_tags.mode_prefix
    assert "[SHADOW] " not in inspect.getsource(actions.execute)


def test_alert_log_line_fallback_uses_the_mapping():
    src = inspect.getsource(events)
    assert events.mode_prefix is mode_tags.mode_prefix
    assert 'mode_prefix("replay" if replay_mode else "sim")' in src
    assert '"[REPLAY] "' not in src and '"[SIM] "' not in src
