"""#112 (b): the retired auto-close and pre-close agents send no alert of
their own while `expiry-close-cycles` owns the close.

Guard only: the boot seed already guarantees it (#127). Characterised first:
an old agent that is active or in cooldown is what the agent cycle loads and
fires (every 15 minutes, T-70 / -55 / -40 / -25 / -10); an inactive one is
never loaded.
"""
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import agent_engine, expiry_close_agents as ca, expiry_escalation
from backend.api.algo.agent_engine_seed_sync import _ae_sync_existing_builtin
from backend.api.algo.agent_engine_specs import BUILTIN_AGENTS
from backend.api.algo.expiry_close_agent_spec import EXPIRY_CLOSE_CYCLES_AGENT as SEED

OLD_DEFS = [a for a in BUILTIN_AGENTS if a["slug"] in ca.OLD_SLUGS]


@pytest.fixture(autouse=True)
def _fresh():
    ca.reset(); expiry_escalation.reset_episodes()
    yield
    ca.reset(); expiry_escalation.reset_episodes()


def _row(i, slug, status, actions=None):
    return SimpleNamespace(id=i, slug=slug, name=slug, status=status, trade_mode="live",
                           actions=actions or [])


def _session(rows):
    result = MagicMock()
    result.scalars.return_value.all.return_value = rows
    return SimpleNamespace(flush=AsyncMock(), execute=AsyncMock(return_value=result))


def test_characterise_the_agent_cycle_loads_only_active_and_cooldown_agents():
    src = inspect.getsource(agent_engine)
    assert 'Agent.status.in_(["active", "cooldown"]), Agent.kind == "cycle"' in src


def test_the_single_agent_ships_active_and_the_old_four_are_all_known():
    assert SEED["status"] == "active" and SEED["slug"] == ca.SINGLE_AGENT_SLUG
    assert len(OLD_DEFS) == 4 and len(set(ca.OLD_SLUGS)) == 4
    assert SEED["slug"] in {a["slug"] for a in BUILTIN_AGENTS}


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["active", "cooldown"])
async def test_every_old_agent_that_could_fire_is_set_inactive_at_boot(status):
    """`cooldown` is the status of an agent that has just fired: it is loaded
    again by the next cycle, so it must be retired too."""
    rows = [_row(i, slug, status) for i, slug in enumerate(ca.OLD_SLUGS, start=1)]
    rows.append(_row(10, SEED["slug"], "active", SEED["actions"]))
    changed = await ca.retire_old_agents(_session(rows))
    assert sorted(changed) == sorted(ca.OLD_SLUGS)
    assert [r.status for r in rows] == ["inactive"] * 4 + ["active"]


@pytest.mark.asyncio
async def test_a_single_agent_in_cooldown_still_owns_the_close():
    rows = [_row(i, slug, "active") for i, slug in enumerate(ca.OLD_SLUGS, start=1)]
    rows.append(_row(10, SEED["slug"], "cooldown", SEED["actions"]))
    assert sorted(await ca.retire_old_agents(_session(rows))) == sorted(ca.OLD_SLUGS)


@pytest.mark.parametrize("agent_def", OLD_DEFS, ids=lambda d: d["slug"])
def test_the_builtin_sync_never_switches_a_retired_agent_back_on(agent_def):
    existing = agent_engine._ae_build_agent_row(agent_def)
    existing.status = "inactive"
    _ae_sync_existing_builtin(existing, agent_def)
    assert existing.status == "inactive"


def test_retirement_runs_after_the_builtin_sync_and_before_the_commit():
    src = inspect.getsource(agent_engine.seed_agents)
    sync, retire = src.index("_ae_sync_existing_builtin(existing, agent_def)"), \
        src.index("await retire_old_expiry_agents(session)")
    assert sync < retire < src.index("await session.commit()", retire)
