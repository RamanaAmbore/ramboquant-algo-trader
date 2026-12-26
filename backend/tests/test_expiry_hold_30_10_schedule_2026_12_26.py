"""Admin schedule 2026-12-26: cycle 1 hold 30 min, cycle 2 hold 10 min.

Alert T-75, place HELD T-70, auto-release T-40, MED chase ends ~T-33;
alert T-30, place HELD T-25, auto-release T-15, HIGH chase ends ~T-13.
The seed path moves a stored value that is still the previous default and
never an operator-set one.
"""
from types import SimpleNamespace

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order: chase first)
from backend.api.algo import expiry_cycles as ec
from backend.api.algo.expiry_cycle_offsets import OFFSETS, offset_minutes
from backend.api.algo.expiry_hold_policy import expiry_hold_release_policy
from backend.shared.helpers import settings as st
from backend.shared.helpers.expiry_seeds import (EXPIRY_SEEDS, FOLLOW_DEFAULT_KEYS,
                                                  sync_followed_default)

NEW = {"expiry.preclose_alert_before_close_min": 75.0,
       "expiry.auto_close_before_close_min": 70.0,
       "expiry.close_hold_minutes": 30.0,
       "expiry.cycle2_place_before_close_min": 25.0,
       "expiry.cycle2_hold_minutes": 10.0,
       "expiry.release_halt_check_before_close_min": 75.0}
OLD = {"expiry.preclose_alert_before_close_min": "65.0",
       "expiry.auto_close_before_close_min": "60.0",
       "expiry.close_hold_minutes": "3.0",
       "expiry.cycle2_place_before_close_min": "30.0",
       "expiry.cycle2_hold_minutes": "1.0",
       "expiry.release_halt_check_before_close_min": "65.0"}
BY_KEY = {s[1]: s for s in EXPIRY_SEEDS}


def test_seeded_and_in_code_defaults_are_the_new_schedule():
    assert set(NEW) == set(FOLLOW_DEFAULT_KEYS)
    for key, value in NEW.items():
        assert BY_KEY[key][3] == value, key
        if key in OFFSETS:
            assert OFFSETS[key][0] == value and offset_minutes(key) == value
    assert expiry_hold_release_policy()["after_min"] == 30
    assert BY_KEY["expiry.close_hold_minutes"][6]["max"] == 60
    assert OFFSETS["expiry.urgent_alert_before_close_min"][0] == 10.0      # unchanged
    assert OFFSETS["expiry.post_close_report_after_min"][0] == 5.0         # unchanged


def test_timeline_in_minutes_before_the_close():
    starts = ec.cycle_starts()
    release1 = starts[1] - ec.cycle_hold_minutes(1)
    release2 = starts[2] - ec.cycle_hold_minutes(2)
    assert (starts[1], release1, starts[2], release2) == (70.0, 40.0, 25.0, 15.0)
    assert release1 - ec.chase_worst_case_minutes("med") == pytest.approx(33.33, abs=0.01)
    assert release2 - ec.chase_worst_case_minutes("high") == pytest.approx(13.33, abs=0.01)
    assert ec.schedule_problems() == []


def _stored(key, value, default):
    return SimpleNamespace(key=key, value=value, default_value=default, category="expiry",
                           description="", units=None, schema=None, value_type="float")


def _boot(rows):
    return st._upsert_seeds(SimpleNamespace(add=lambda r: None), {r.key: r for r in rows})


@pytest.mark.parametrize("key", sorted(NEW))
def test_stored_old_default_moves_to_the_new_default(key):
    row = _stored(key, OLD[key], OLD[key])
    _boot([row])
    assert float(row.value) == NEW[key] and float(row.default_value) == NEW[key]
    before = row.value
    _boot([row])                                   # second boot: nothing to move
    assert row.value == before


@pytest.mark.parametrize("key", sorted(NEW))
def test_operator_set_value_is_never_overwritten(key):
    row = _stored(key, "42.0", OLD[key])
    _boot([row])
    assert row.value == "42.0" and float(row.default_value) == NEW[key]
    _boot([row])
    assert row.value == "42.0"


def test_only_the_listed_keys_follow_a_changed_default():
    key = "expiry.urgent_alert_before_close_min"
    row = _stored(key, "9.0", "9.0")                # stale default on a key not listed
    _boot([row])
    assert row.value == "9.0" and float(row.default_value) == 10.0
    assert sync_followed_default(_stored(key, "9.0", "9.0"), "10.0") is False
    same = _stored("expiry.close_hold_minutes", "30.0", "30.0")
    assert sync_followed_default(same, "30.0") is False and same.value == "30.0"
