"""`autorelease` replaces `hold` on the expiry close cycles (2026-12-27).

Every close is staged HELD. `autorelease=true` gives the row an
`auto_release_at`; `autorelease=false` (the default and the live setting)
leaves it HELD with no deadline until the operator releases or cancels it.
"""
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry_close_agents as ca, expiry_cycle_config as cc
from backend.api.algo.expiry_close_agent_spec import CYCLE_CALLS, EXPIRY_CLOSE_CYCLES_AGENT as SEED


def _pos():
    from backend.api.algo.expiry import OptionPosition
    return OptionPosition(account="ZG0790", tradingsymbol="CRUDEOIL26NOV5500CE", exchange="MCX",
                          instrument_type="CE", underlying="CRUDEOIL", strike=5500.0,
                          expiry=date.today(), quantity=1, product="NRML", residual_qty=1)


async def _stage(policy):
    from backend.api.algo.expiry import ExpiryEngine

    async def _free(*a, **k):
        return False
    with patch("backend.api.algo.expiry._exp_leg_in_flight_this_session", new=_free), \
         patch("backend.api.algo.expiry.expiry_close_held", return_value=True), \
         patch("backend.api.algo.actions_live._al_agent_close_recently_cancelled_this_session",
               new=AsyncMock(return_value=False)), \
         patch("backend.api.algo.expiry.record_held_order", new=AsyncMock(return_value=7)) as held:
        await ExpiryEngine(agent_id=42).close_positions([_pos()], release_policy=policy)
    return held


@pytest.mark.asyncio
async def test_autorelease_false_stages_held_with_no_deadline_at_the_cycle_tier():
    held = await _stage({"after_min": 30, "floor_tier": "med", "autorelease": False})
    held.assert_awaited_once()
    kw = held.await_args.kwargs
    assert kw["auto_release_at"] is None and kw["price_policy"] == "CHASE_MED"
    assert kw["reason"] == "expiry close (held by default)"   # the marker the resume code keys on


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [{"after_min": 30, "floor_tier": "high"},
                                    {"after_min": 30, "floor_tier": "high", "autorelease": True}])
async def test_autorelease_true_or_absent_still_gets_a_deadline(policy):
    kw = (await _stage(policy)).await_args.kwargs
    assert kw["auto_release_at"] is not None and kw["price_policy"] == "CHASE_HIGH"


@pytest.mark.asyncio
async def test_an_empty_policy_is_still_refused():
    (await _stage({})).assert_not_awaited()


def test_the_seed_ships_autorelease_false_for_both_cycles_and_no_hold_key():
    for call in CYCLE_CALLS:
        assert call["params"]["autorelease"] is False and "hold" not in call["params"]
    assert cc.validate_actions(SEED["actions"]) == []
    assert "autorelease" in SEED["description"]


def _row(i, slug, actions):
    return SimpleNamespace(id=i, slug=slug, name=slug, status="active", trade_mode="live",
                           actions=actions)


def test_boot_rewrites_a_stored_hold_param_keeping_everything_else():
    old = [{"type": "expiry_close_cycle", "params": {
        "exchange": "ALL", "cycle": 1, "start": 70, "alert": True, "alert_lead": 5,
        "hold": True, "hold_min": 30, "chase_min": 6.7, "tier": "med"}},
           {"type": "expiry_close_cycle", "params": {"cycle": 2, "hold": False, "hold_min": 10}}]
    row = _row(10, SEED["slug"], old)
    other = _row(11, "x", [{"type": "alert", "params": {}}])
    assert ca.migrate_hold_param([row, other]) == [SEED["slug"]]
    one, two = (a["params"] for a in row.actions)
    assert one == {"exchange": "ALL", "cycle": 1, "start": 70, "alert": True, "alert_lead": 5,
                   "autorelease": False, "hold_min": 30, "chase_min": 6.7, "tier": "med"}
    assert list(one).index("autorelease") == 5 and two == {"cycle": 2, "autorelease": False, "hold_min": 10}
    assert ca.migrate_hold_param([row, other]) == []          # idempotent, other agents untouched
    assert other.actions == [{"type": "alert", "params": {}}]


@pytest.mark.asyncio
async def test_the_boot_step_runs_the_rewrite_before_registering():
    row = _row(10, SEED["slug"], [{"type": "expiry_close_cycle", "params": {"cycle": 1, "hold": True}},
                                  {"type": "expiry_close_cycle", "params": {"cycle": 2, "hold": True}}])
    result = MagicMock()
    result.scalars.return_value.all.return_value = [row]
    session = SimpleNamespace(flush=AsyncMock(), execute=AsyncMock(return_value=result))
    ca.reset()
    await ca.retire_old_agents(session)
    assert all("hold" not in a["params"] and a["params"]["autorelease"] is False for a in row.actions)
    assert cc.config_for("MCX").cycles[1].autorelease is False
    ca.reset()
