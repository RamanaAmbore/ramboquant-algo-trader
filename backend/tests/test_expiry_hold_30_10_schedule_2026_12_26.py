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


# ---- agents: one alert per cycle, risk alerts follow the window setting --------

def _spec(slug):
    from backend.api.algo.agent_engine import BUILTIN_AGENTS
    return next(a for a in BUILTIN_AGENTS if a["slug"] == slug)


def _fires(lead, cooldown, tick=1.0):
    """Minutes-before-close at which a window agent fires: the first tick in
    the window, then the first tick at or after each cooldown expiry."""
    out, t, last = [], lead, None
    while t > 0:
        if last is None or last - t >= cooldown:
            out.append(t)
            last = t
        t -= tick
    return out


@pytest.mark.parametrize("slug", ["expiry-day-mcx-preclose-alert", "expiry-day-nse-preclose-alert"])
def test_alert_agent_fires_at_t75_and_t30_only(slug):
    cooldown = _spec(slug)["cooldown_minutes"]
    assert cooldown == 45
    assert _fires(offset_minutes("expiry.preclose_alert_before_close_min"), cooldown) == [75.0, 30.0]
    assert _fires(75.0, 30) == [75.0, 45.0, 15.0]          # the old cooldown: three alerts, off cycle
    # the cycle 2 alert leads the cycle 2 staging
    assert 30.0 > ec.cycle_starts()[2]


@pytest.mark.parametrize("slug", ["expiry-day-mcx-itm-auto-close", "expiry-day-nse-itm-auto-close"])
def test_close_agent_fires_reach_both_cycles_once(slug):
    fires = _fires(offset_minutes("expiry.auto_close_before_close_min"), _spec(slug)["cooldown_minutes"])
    assert fires == [70.0, 55.0, 40.0, 25.0, 10.0]
    assert [ec.current_cycle(m) for m in fires] == [1, 1, 1, 2, 2]


@pytest.mark.parametrize("slug,exch", [("expiry-nfo-risk-alert", "nse"), ("expiry-mcx-risk-alert", "mcx")])
def test_risk_alert_suppression_is_the_window_token_not_a_literal(slug, exch):
    import json
    cond = _spec(slug)["conditions"]
    text = json.dumps(cond)
    assert "65" not in text and f"minutes_until_{exch}_close" not in text
    assert cond["all"][1] == {"not": {"op": "==", "scope": "funds.total",
                                      "metric": f"is_{exch}_expiry_preclose_alert_window",
                                      "value": 1.0}}
    assert _spec(f"expiry-day-{exch}-preclose-alert")["conditions"]["metric"] == \
        f"is_{exch}_expiry_preclose_alert_window"            # the same token the alert fires on


def _agent_row(slug, **over):
    spec = _spec(slug)
    row = SimpleNamespace(slug=slug, conditions=spec["conditions"], description="d",
                          cooldown_minutes=spec.get("cooldown_minutes"))
    for k, v in over.items():
        setattr(row, k, v)
    return row


@pytest.mark.parametrize("slug", ["expiry-day-mcx-preclose-alert", "expiry-day-nse-preclose-alert"])
def test_seed_sync_moves_the_stock_alert_cooldown_only(slug):
    from backend.api.algo.agent_engine_seed_sync import _ae_sync_expiry_30_10_schedule as sync
    stock = _agent_row(slug, cooldown_minutes=30)
    sync(stock, _spec(slug))
    assert stock.cooldown_minutes == 45
    edited = _agent_row(slug, cooldown_minutes=20)
    sync(edited, _spec(slug))
    assert edited.cooldown_minutes == 20
    other = _agent_row("expiry-day-mcx-itm-auto-close", cooldown_minutes=30)
    sync(other, _spec("expiry-day-mcx-itm-auto-close"))
    assert other.cooldown_minutes == 30


@pytest.mark.parametrize("slug", ["expiry-nfo-risk-alert", "expiry-mcx-risk-alert"])
def test_seed_sync_moves_the_stock_risk_condition_only(slug):
    import copy
    from backend.api.algo import agent_engine_seed_sync as ss
    old = copy.deepcopy(ss._EXPIRY_RISK_LITERAL_65_CONDS[slug])
    assert old["all"][1]["not"]["all"][1]["value"] == 65
    stock = _agent_row(slug, conditions=old, cooldown_minutes=240)
    ss._ae_sync_expiry_30_10_schedule(stock, _spec(slug))
    assert stock.conditions == _spec(slug)["conditions"] and stock.cooldown_minutes == 240
    assert stock.description == _spec(slug)["description"]
    edited_cond = copy.deepcopy(old)
    edited_cond["all"][1]["not"]["all"][1]["value"] = 50          # operator's own number
    edited = _agent_row(slug, conditions=edited_cond)
    ss._ae_sync_expiry_30_10_schedule(edited, _spec(slug))
    assert edited.conditions == edited_cond and edited.description == "d"


def test_seed_sync_is_wired_into_the_builtin_sync():
    import inspect
    from backend.api.algo import agent_engine_seed_sync as ss
    assert "_ae_sync_expiry_30_10_schedule(existing, agent_def)" in inspect.getsource(
        ss._ae_sync_existing_builtin)
