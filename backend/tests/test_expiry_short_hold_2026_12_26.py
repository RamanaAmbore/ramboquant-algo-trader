"""#112 (MCX expiry audit G2): the expiry-close hold is short, so every agent
fire in the 60 minute pre-close window gets its own chase.

The clock is injected: the window is replayed against the real deadline
resolver (`order_hold._resolve_hold_auto_release_at`) with the old and the new
policy.
"""

import inspect
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from backend.api.algo import actions_live, expiry_hold_policy as ehp
from backend.api.algo.order_hold import _floor_minutes_for_tier, _resolve_hold_auto_release_at

CLOSE = datetime(2026, 12, 31, 18, 25, tzinfo=timezone.utc)   # 23:55 IST
CHASE = timedelta(seconds=100)                                # HIGH tier: 10 x 10 s


def _chases_in_window(policy, cooldown_min=15, window_min=60):
    """Replay the agent fires (every cooldown from T-window). A fire stages a
    HELD leg unless the previous one is still HELD or chasing (in-flight skip);
    the hold releases at the resolver's deadline and an unfilled chase runs
    CHASE long. Returns the chase start times."""
    starts, busy_until = [], CLOSE - timedelta(minutes=window_min + 1)
    t = CLOSE - timedelta(minutes=window_min)
    while t < CLOSE:
        if t >= busy_until:
            release = _resolve_hold_auto_release_at(policy, t, CLOSE, t)
            if release < CLOSE:
                starts.append(release)
                busy_until = release + CHASE
        t += timedelta(minutes=cooldown_min)
    return starts


def test_old_15_minute_hold_gave_two_chases():
    assert len(_chases_in_window({"after_min": 15, "floor_tier": "high"})) == 2


def test_short_hold_gives_a_chase_per_agent_fire():
    starts = _chases_in_window(ehp.EXPIRY_HOLD_RELEASE_POLICY)
    assert len(starts) == 4
    assert starts[0] == CLOSE - timedelta(minutes=57)       # T-60 fire + 3 min hold
    # every chase can run to its last attempt before the close
    assert all(s + CHASE <= CLOSE for s in starts)


def test_late_stage_is_still_clamped_before_the_close():
    held = CLOSE - timedelta(minutes=2)
    release = _resolve_hold_auto_release_at(ehp.EXPIRY_HOLD_RELEASE_POLICY, held, CLOSE, held)
    floor = CLOSE - timedelta(minutes=_floor_minutes_for_tier("high"))
    assert release == max(floor, held)    # never in the past, never later than held + 3


def test_default_policy_shape():
    assert ehp.EXPIRY_HOLD_RELEASE_POLICY == {"after_min": 3, "floor_tier": "high"}
    assert actions_live._EXPIRY_HOLD_RELEASE_POLICY is ehp.EXPIRY_HOLD_RELEASE_POLICY


@pytest.mark.parametrize("raw,expected", [(3.0, 3.0), (1.0, 1.0), (0.0, 0.0), (15.0, 15.0),
                                           (16.0, 3), (-1.0, 3), (float("nan"), 3)])
def test_setting_is_read_and_clamped(raw, expected):
    with patch("backend.shared.helpers.settings.get_float", return_value=raw) as gf:
        policy = ehp.expiry_hold_release_policy()
    assert gf.call_args[0][0] == "expiry.close_hold_minutes"
    assert policy == {"after_min": expected, "floor_tier": "high"}
    assert ehp.EXPIRY_HOLD_RELEASE_POLICY["after_min"] == 3   # the default is never mutated


def test_settings_failure_falls_back_to_default():
    with patch("backend.shared.helpers.settings.get_float", side_effect=RuntimeError("db")):
        assert ehp.expiry_hold_release_policy() == {"after_min": 3, "floor_tier": "high"}


def test_auto_close_action_uses_the_setting_backed_policy():
    src = inspect.getsource(actions_live._action_live_expiry_auto_close)
    # #112 two cycles: the action hands the legs to run_close_cycles, whose
    # cycle 1 hold is this same setting-backed value.
    from backend.api.algo import expiry_cycles
    assert "run_close_cycles(agent, engine, to_close, shim)" in src
    assert "release_policy=_EXPIRY_HOLD_RELEASE_POLICY" not in src
    assert expiry_cycles.cycle_hold_minutes(1) == ehp.expiry_hold_release_policy()["after_min"]
