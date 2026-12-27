"""#127: seed of the single agent, retirement of the four old agents,
validation on save and at boot, retired cycle settings kept readable.

Characterised first: with no single agent active the boot step changes
nothing (the four old agents stay as they are).
"""
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_close_agents as ca, expiry_cycle_config as cc
from backend.api.algo import expiry_cycles as ec, expiry_escalation
from backend.api.algo.agent_engine_specs import BUILTIN_AGENTS
from backend.api.algo.expiry_close_agent_spec import CYCLE_CALLS, EXPIRY_CLOSE_CYCLES_AGENT as SEED
from backend.shared.helpers import expiry_seeds


@pytest.fixture(autouse=True)
def _fresh():
    ca.reset(); expiry_escalation.reset_episodes()
    yield
    ca.reset(); expiry_escalation.reset_episodes()


def row(i, slug, status="active", actions=None, trade_mode="live"):
    return SimpleNamespace(id=i, slug=slug, name=slug, status=status, trade_mode=trade_mode,
                           actions=actions or [])


def session_with(rows):
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    return SimpleNamespace(flush=AsyncMock(), execute=AsyncMock(return_value=result))


def old_four(status="active"):
    return [row(i, slug, status) for i, slug in enumerate(ca.OLD_SLUGS, start=1)]


# ---- the seed --------------------------------------------------------------

def test_seed_is_the_agent_in_the_brief():
    assert SEED["slug"] == "expiry-close-cycles" and SEED in BUILTIN_AGENTS
    assert (SEED["schedule"], SEED["cooldown_minutes"], SEED["tier"], SEED["status"],
            SEED["trade_mode"]) == ("always", 0, "critical", "active", "live")
    assert SEED["conditions"] == {"op": "==", "scope": "funds.total",
                                  "metric": "is_expiry_close_active", "value": 1.0}
    assert [a["type"] for a in SEED["actions"]] == ["expiry_close_cycle"] * 2
    one, two = (a["params"] for a in CYCLE_CALLS)
    assert one == {"exchange": "ALL", "cycle": 1, "start": 70, "alert": True, "alert_lead": 5,
                   "autorelease": False, "hold_min": 30, "chase_min": 6.7, "tier": "med"}
    assert two == {"exchange": "ALL", "cycle": 2, "start": 25, "alert": True, "alert_lead": 5,
                   "autorelease": False, "hold_min": 10, "chase_min": 1.7, "tier": "high"}
    assert cc.validate_actions(SEED["actions"]) == []
    assert "Ships INACTIVE" not in SEED["description"]


def test_the_four_old_agents_stay_in_the_builtin_list_so_they_are_never_pruned():
    slugs = {a["slug"] for a in BUILTIN_AGENTS}
    assert set(ca.OLD_SLUGS) <= slugs


def test_seeded_cycles_equal_the_settings_defaults_they_replace():
    """Moving to the agent changes no number for a stock install."""
    before = (ec.cycle_starts(), ec.cycle_hold_minutes(1), ec.cycle_hold_minutes(2),
              ec.cycle_tier(1), ec.cycle_tier(2))
    ca.register([row(10, SEED["slug"], actions=SEED["actions"])])
    after = (ec.cycle_starts(), ec.cycle_hold_minutes(1), ec.cycle_hold_minutes(2),
             ec.cycle_tier(1), ec.cycle_tier(2))
    assert before == after == ({1: 70.0, 2: 25.0}, 30.0, 10.0, "med", "high")


# ---- retirement at boot ----------------------------------------------------

@pytest.mark.asyncio
async def test_characterise_without_an_active_single_agent_nothing_is_retired():
    rows = old_four()
    assert await ca.retire_old_agents(session_with(rows)) == []
    off = row(10, SEED["slug"], status="inactive", actions=SEED["actions"])
    rows = old_four() + [off]
    assert await ca.retire_old_agents(session_with(rows)) == []
    assert {r.status for r in rows[:4]} == {"active"}                 # rollback state is kept


@pytest.mark.asyncio
async def test_an_active_single_agent_sets_the_four_old_agents_inactive_and_keeps_the_rows():
    edited = [{"type": "expiry_auto_close", "params": {"exchange": "MCX"}}]
    rows = old_four()
    rows[0].actions = edited                                         # an operator-edited row
    rows += [row(10, SEED["slug"], actions=SEED["actions"]), row(11, "loss-positions-total")]
    session = session_with(rows)
    changed = await ca.retire_old_agents(session)
    assert sorted(changed) == sorted(ca.OLD_SLUGS) and session.flush.await_count == 1
    assert [r.status for r in rows] == ["inactive"] * 4 + ["active", "active"]
    assert rows[0].actions == edited and len(rows) == 6               # nothing deleted or rewritten
    assert await ca.retire_old_agents(session) == []                 # idempotent
    assert cc.config_for("MCX").agent_id == 10                       # parameters registered at boot


@pytest.mark.asyncio
async def test_boot_validation_alerts_and_falls_back_to_the_defaults():
    bad = [{"type": "expiry_close_cycle", "params": {"cycle": 1, "start": 10}},
           {"type": "expiry_close_cycle", "params": {"cycle": 2}}]
    rows = old_four() + [row(10, "my-expiry-agent", actions=bad)]
    with patch("backend.shared.helpers.alert_utils._DISPATCH_LOGGER") as dispatch:
        await ca.retire_old_agents(session_with(rows))
    assert dispatch.critical.call_count == 1
    body = dispatch.critical.call_args.kwargs["extra"]["body"]
    assert "my-expiry-agent" in body and "cycle 2 start (T-25) must be later" in body
    assert cc.config_for("NFO").cycles == cc.default_cycles()


@pytest.mark.asyncio
async def test_the_seed_pass_runs_the_step_and_a_failure_never_stops_the_seed():
    from backend.api.algo import agent_engine, agent_engine_seed_sync as sync
    src = inspect.getsource(agent_engine)
    assert src.index("await retire_old_expiry_agents(session)") < src.index(
        'logger.info(f"Agent engine: {len(BUILTIN_AGENTS)} built-in agents verified")')
    broken = SimpleNamespace(flush=AsyncMock(side_effect=RuntimeError("db")))
    assert await sync.retire_old_expiry_agents(broken) == []


# ---- validation on save ----------------------------------------------------

def test_save_rejects_an_invalid_cycle_spec_and_accepts_the_seed():
    from litestar.exceptions import HTTPException
    from backend.api.routes.agents_validation import _age_validate_action_entries
    _age_validate_action_entries(SEED["actions"])
    bad = [{"type": "expiry_close_cycle", "params": {"cycle": 1, "hold_min": 45}},
           {"type": "expiry_close_cycle", "params": {"cycle": 2}}]
    with pytest.raises(HTTPException) as err:
        _age_validate_action_entries(bad)
    assert err.value.status_code == 422 and "after cycle 2 starts" in str(err.value.detail)
    with pytest.raises(HTTPException) as err:
        _age_validate_action_entries([{"type": "expiry_close_cycle", "params": {"cycle": 1}}])
    assert "cycle 2 is missing" in str(err.value.detail)
    from backend.api.routes import agents
    assert inspect.getsource(agents).count("_age_validate_action_entries(") >= 2   # create + update


# ---- retired settings ------------------------------------------------------

def test_retired_cycle_settings_stay_seeded_for_one_release_with_the_same_defaults():
    by_key = {r[1]: r for r in expiry_seeds.EXPIRY_SEEDS}
    assert expiry_seeds.RETIRED_CYCLE_KEYS <= set(by_key)              # not pruned at boot
    for key in expiry_seeds.RETIRED_CYCLE_KEYS:
        assert by_key[key][4].startswith("RETIRED (#127)"), key
    assert not by_key["expiry.urgent_alert_before_close_min"][4].startswith("RETIRED")
    assert (by_key["expiry.auto_close_before_close_min"][3], by_key["expiry.cycle2_hold_minutes"][3],
            by_key["expiry.cycle1_chase_tier"][3]) == (70.0, 10.0, "med")
    assert all(len(r) == len(expiry_seeds.EXPIRY_SEEDS[0]) for r in expiry_seeds.EXPIRY_SEEDS)


def test_a_stored_old_setting_is_read_only_while_no_single_agent_owns_the_exchange():
    with patch("backend.shared.helpers.settings.get_float",
               side_effect=lambda k, d=0.0: 55.0 if k == "expiry.auto_close_before_close_min" else d):
        assert ec.cycle_starts()[1] == 55.0                           # rollback: setting in force
        ca.register([row(10, SEED["slug"], actions=SEED["actions"])])
        assert ec.cycle_starts()[1] == 70.0                           # the agent's own params win
