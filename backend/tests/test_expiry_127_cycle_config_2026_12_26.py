"""#127: the close-cycle timing lives in the agent's `expiry_close_cycle` calls.

Characterised first: with no agent registered the cycle readers still return
the old settings / defaults (70, 25, 30, 10, med, high), so nothing moves for
a deployment that has not seeded the single agent yet.
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_cycle_config as cc, expiry_cycles as ec
from backend.api.algo.expiry_cycle_offsets import alert_lead_minutes, offset_minutes

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture(autouse=True)
def _clean_registry():
    cc.set_configs({})
    yield
    cc.set_configs({})


def call(cycle, exchange="ALL", **kw):
    return {"type": cc.ACTION, "params": {"exchange": exchange, "cycle": cycle, **kw}}


def agent(i, actions, status="active", slug=None):
    return SimpleNamespace(id=i, slug=slug or f"agent-{i}", status=status, actions=actions,
                           name=f"Agent {i}", trade_mode="live")


STOCK = [call(1, start=70, alert=True, alert_lead=5, autorelease=False, hold_min=30, chase_min=6.7, tier="med"),
         call(2, start=25, alert=True, alert_lead=5, autorelease=False, hold_min=10, chase_min=1.7, tier="high")]


def register(*agents):
    configs, problems = cc.from_agents(agents)
    cc.set_configs(configs)
    return configs, problems


# ---- characterisation: no agent registered ---------------------------------

def test_characterise_without_an_agent_the_old_values_are_read():
    assert cc.agent_cycle(1) is None and cc.agent_setting("expiry.auto_close_before_close_min") is None
    assert ec.cycle_starts() == {1: 70.0, 2: 25.0}
    assert (ec.cycle_tier(1), ec.cycle_tier(2)) == ("med", "high")
    assert (ec.cycle_hold_minutes(1), ec.cycle_hold_minutes(2)) == (30.0, 10.0)
    assert alert_lead_minutes() == 75.0


# ---- parsing and validation ------------------------------------------------

def test_the_stock_spec_is_valid_and_covers_both_exchanges():
    parsed, problems = cc.parse_actions(STOCK)
    assert problems == [] and set(parsed) == {"MCX", "NFO"}
    assert parsed["MCX"][1] == cc.Cycle(70.0, True, 5.0, False, 30.0, 6.7, "med")
    assert parsed["NFO"][2] == cc.Cycle(25.0, True, 5.0, False, 10.0, 1.7, "high")


def test_omitted_params_take_the_cycle_defaults_and_cli_strings_are_coerced():
    parsed, problems = cc.parse_actions([call(1), call(2, start="20", autorelease="true", alert="FALSE")])
    assert problems == []
    assert parsed["MCX"][1] == cc.Cycle(**cc.DEFAULTS[1])
    two = parsed["NFO"][2]
    assert (two.start, two.autorelease, two.alert, two.hold_minutes) == (20.0, True, False, 10.0)


@pytest.mark.parametrize("exchange,covered", [("ALL", {"MCX", "NFO"}), ("MCX", {"MCX"}),
                                              ("NFO", {"NFO"}), ("nse", {"NFO"})])
def test_exchange_all_mcx_nfo(exchange, covered):
    parsed, problems = cc.parse_actions([call(1, exchange), call(2, exchange)])
    assert problems == [] and set(parsed) == covered


def test_a_named_exchange_wins_over_all_inside_one_agent():
    parsed, problems = cc.parse_actions(STOCK + [call(1, "NFO", start=50, hold_min=10)])
    assert problems == []
    assert (parsed["NFO"][1].start, parsed["MCX"][1].start, parsed["NFO"][2].start) == (50.0, 70.0, 25.0)


@pytest.mark.parametrize("actions,needle", [
    ([call(1)], "cycle 2 is missing"),
    ([call(1), call(2), call(2)], "cycle 2 is given twice"),
    ([call(1), call(3)], "cycle must be 1 or 2"),
    ([call(1, "CDS"), call(2, "CDS")], "exchange must be ALL, MCX or NFO"),
    ([call(1, tier="turbo"), call(2)], "tier must be low, med or high"),
    ([call(1, start="soon"), call(2)], "start must be a number"),
    ([call(1, start=500), call(2)], "start=500 is outside"),
    ([call(1, autorelease="maybe"), call(2)], "autorelease must be true or false"),
    ([call(1, start=20), call(2)], "cycle 2 start (T-25) must be later than cycle 1"),
    ([call(1, chase_min=20), call(2)], "chase_min=20 does not match the med tier"),
    ([call(1, hold_min=45), call(2)], "after cycle 2 starts"),
    ([call(1), call(2, start=3, hold_min=3)], "does not end before the close"),
])
def test_invalid_specs_are_named(actions, needle):
    problems = cc.validate_actions(actions)
    assert any(needle in p for p in problems), problems


def test_an_agent_without_the_action_is_not_validated():
    assert cc.validate_actions([{"type": "expiry_auto_close", "params": {"exchange": "MCX"}}]) == []
    assert cc.validate_actions([]) == [] and cc.validate_actions(None) == []


# ---- registry --------------------------------------------------------------

def test_the_agent_params_replace_the_settings_for_its_exchange():
    register(agent(1, [call(1, start=60, alert_lead=10, hold_min=20, tier="med"),
                       call(2, start=20, hold_min=5, tier="high")]))
    assert ec.cycle_starts() == {1: 60.0, 2: 20.0}
    assert (ec.cycle_hold_minutes(1), ec.cycle_hold_minutes(2)) == (20.0, 5.0)
    assert alert_lead_minutes() == 70.0
    assert offset_minutes("expiry.cycle2_hold_minutes") == 5.0
    assert offset_minutes("expiry.urgent_alert_before_close_min") == 10.0     # not a cycle param


def test_autorelease_defaults_false_and_never_changes_the_review_window():
    """2026-12-27: `hold` is now `autorelease` (default false). The review window
    `hold_min` is the same either way; only the release policy differs."""
    assert all(d["autorelease"] is False for d in cc.DEFAULTS.values())
    for flag in (False, True):
        register(agent(1, [call(1, autorelease=flag), call(2, autorelease=flag)]))
        assert (ec.cycle_hold_minutes(1), ec.cycle_hold_minutes(2)) == (30.0, 10.0)
        close = datetime(2026, 12, 29, 18, 25, tzinfo=timezone.utc)
        policy = ec.cycle_release_policy(2, close, close - timedelta(minutes=25))
        assert policy["after_min"] == 10.0 and policy["autorelease"] is flag


def test_a_stored_call_with_the_old_hold_param_means_autorelease_false():
    """The old key is ignored by the parser (never an error) and the boot step
    rewrites it; characterised here: no key at all takes the default, false."""
    parsed, problems = cc.parse_actions([call(1, hold=True), call(2, hold=True)])
    assert problems == [] and parsed["MCX"][1].autorelease is False


def test_without_agent_parameters_the_old_settings_path_still_auto_releases():
    close = datetime(2026, 12, 29, 18, 25, tzinfo=timezone.utc)
    assert ec.cycle_autorelease(1) is True
    assert ec.cycle_release_policy(1, close)["autorelease"] is True


def test_two_agents_with_different_timings_each_own_their_exchange():
    mcx = agent(1, [call(1, "MCX", start=70), call(2, "MCX", start=25)])
    nfo = agent(2, [call(1, "NFO", start=50, hold_min=15), call(2, "NFO", start=20, hold_min=5)])
    configs, problems = register(mcx, nfo)
    assert problems == {} and (configs["MCX"].agent_id, configs["NFO"].agent_id) == (1, 2)
    seen = {}
    for exchange in cc.each_exchange(["MCX", "NFO"]):
        seen[exchange] = (ec.cycle_starts(), ec.cycle_hold_minutes(1), ec.current_cycle(60))
    assert seen["MCX"] == ({1: 70.0, 2: 25.0}, 30.0, 1)
    assert seen["NFO"] == ({1: 50.0, 2: 20.0}, 15.0, None)
    assert cc._SCOPE.get() is None                                    # scope restored


def test_owner_rules_named_beats_all_then_lowest_id_and_inactive_is_ignored():
    wide = agent(1, STOCK)
    named = agent(5, [call(1, "NFO", start=50, hold_min=10), call(2, "NFO", start=20, hold_min=5)])
    off = agent(0, [call(1, "MCX", start=40, hold_min=5), call(2, "MCX", start=15, hold_min=3)],
                status="inactive")
    later_wide = agent(9, [call(1, start=65), call(2, start=22)])
    configs, _ = register(later_wide, named, wide, off)
    assert (configs["MCX"].agent_id, configs["NFO"].agent_id) == (1, 5)
    assert configs["MCX"].cycles[1].start == 70.0


def test_an_invalid_agent_runs_on_the_defaults_and_is_reported():
    configs, problems = register(agent(3, [call(1, start=20), call(2)], slug="mine"))
    assert "mine" in problems and configs["MCX"].valid is False
    assert configs["MCX"].cycles == cc.default_cycles() and configs["MCX"].agent_id == 3
    assert ec.cycle_starts() == {1: 70.0, 2: 25.0}


# ---- both cycles hang off the resolved close --------------------------------

CLOSES = {"mcx_winter": datetime(2026, 12, 29, 23, 55, tzinfo=IST),
          "mcx_us_dst": datetime(2026, 6, 30, 23, 30, tzinfo=IST),
          "nfo": datetime(2026, 12, 29, 15, 30, tzinfo=IST),
          "special_session": datetime(2026, 12, 29, 19, 15, tzinfo=IST)}


@pytest.mark.parametrize("name", sorted(CLOSES))
@pytest.mark.parametrize("starts", [(70, 25), (60, 20)])
def test_cycle_windows_follow_the_close_and_the_agent_starts(name, starts):
    close = CLOSES[name].astimezone(timezone.utc)
    register(agent(1, [call(1, start=starts[0], hold_min=20), call(2, start=starts[1], hold_min=5)]))
    assert ec.cycle_window_utc(1, close) == (close - timedelta(minutes=starts[0]),
                                             close - timedelta(minutes=starts[1]))
    assert ec.cycle_window_utc(2, close) == (close - timedelta(minutes=starts[1]), close)
    assert ec.cycle_of_instant(close - timedelta(minutes=starts[0] - 1), close) == 1
    assert ec.cycle_of_instant(close - timedelta(minutes=starts[1] - 1), close) == 2
    assert ec.cycle_of_instant(close - timedelta(minutes=starts[0] + 5), close) is None


# ---- staging reads the owner's numbers -------------------------------------

def _leg(exchange, symbol):
    return SimpleNamespace(account="ZG0790", tradingsymbol=symbol, exchange=exchange,
                           residual_qty=-1, underlying="X")


async def _stage(mins_by_exchange, legs, hold_expected):
    close = datetime(2026, 12, 29, 18, 25, tzinfo=timezone.utc)
    engine = SimpleNamespace(close_positions=AsyncMock(), _instruments_cache={})
    now = close - timedelta(minutes=60)
    ran = await ec.run_close_cycles(
        agent(1, []), engine, legs, SimpleNamespace(now=now),
        fetch_rows=AsyncMock(return_value=[]),
        minutes_resolvers={x: (lambda c, r, m=m: m) for x, m in mins_by_exchange.items()},
        close_resolver=lambda e, d: close)
    return ran, engine.close_positions


@pytest.mark.asyncio
async def test_two_agents_stage_each_exchange_under_its_own_cycle():
    register(agent(1, [call(1, "MCX", start=70), call(2, "MCX", start=25)]),
             agent(2, [call(1, "NFO", start=50, hold_min=15), call(2, "NFO", start=20, hold_min=5)]))
    ran, staged = await _stage({"MCX": 60.0, "NFO": 60.0},
                               [_leg("MCX", "GOLD26DEC95000CE"), _leg("NFO", "NIFTY26DEC24000CE")], None)
    assert ran == {"MCX": 1, "NFO": None}                    # NFO's cycle 1 starts at T-50
    assert staged.await_count == 1
    assert [p.exchange for p in staged.call_args.args[0]] == ["MCX"]
    assert staged.call_args.kwargs["release_policy"]["floor_tier"] == "med"


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [True, False])
async def test_autorelease_reaches_the_release_policy(flag):
    expect = 60 - 25 - 20 * 20 / 60 - 1
    register(agent(1, [call(1, autorelease=flag), call(2, autorelease=flag)]))
    _ran, staged = await _stage({"MCX": 60.0}, [_leg("MCX", "GOLD26DEC95000CE")], expect)
    policy = staged.call_args.kwargs["release_policy"]
    # cycle 1 staged at T-60: the 30 min hold is cut so hold + sweep + chase end before T-25
    assert policy["after_min"] == pytest.approx(expect, abs=0.01) and policy["cycle"] == 1
    assert policy["autorelease"] is flag
