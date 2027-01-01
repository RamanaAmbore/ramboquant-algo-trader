"""#224: a refused action does not use up the agent's fire.

The engine claims before it acts (per-key latch, cooldown status, fire count,
preamble claim). When the position gate refused because somebody else holds the
contract, these give the claim back so the agent acts once the contract is free.
"""
from sqlalchemy import update

from backend.api.algo.agent_engine_latch import _latch_key
from backend.api.database import async_session
from backend.api.models import Agent
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Latch keys whose last fire was refused: the breach was already announced, so
# a retry acts without a second breach alert. Cleared on success or recovery.
REFUSED_KEYS: set = set()


def _keys(agent, matches: list) -> set:
    return {_latch_key(agent.slug, m) for m in matches or []}


def is_refused_retry(agent, entry: dict) -> bool:
    keys = _keys(agent, entry.get("latched_matches"))
    return bool(keys) and keys <= REFUSED_KEYS


async def settle_refusal(agent, entry: dict, led, broadcast_fn) -> None:
    """After a fire's actions: give back what the refused part consumed.

    A fan-out gives back each refused row's latch. The agent's cooldown status
    comes back with it; the fire count and a one-shot / n-fires completion only
    when nothing at all went through, so a placed order is never repeated by a
    returned one-shot.
    """
    if entry.get("bypass_schedule") or entry.get("sim_mode") or entry.get("replay_mode"):
        return
    refused = list(led.blocked_matches)
    if not refused and led.foreign and not led.placed:
        refused = entry.get("fire_matches") or entry.get("latched_matches") or []
    if not refused:
        REFUSED_KEYS.difference_update(_keys(agent, entry.get("latched_matches")))
        return
    try:
        await _give_back(agent, entry, led, refused, broadcast_fn)
    except Exception as e:
        logger.error(f"Agent [{agent.slug}]: could not give back a refused fire: {e}")


async def _give_back(agent, entry: dict, led, refused: list, broadcast_fn) -> None:
    from backend.api.algo import agent_engine
    from backend.api.algo.events import log_event
    keys = _keys(agent, refused)
    for key in keys:
        agent_engine._V2_LATCH.pop(key, None)
    if not keys <= REFUSED_KEYS:
        # Read back by latch hydration, so a restart does not latch the
        # refused fire again.
        await log_event(agent, "latch_released", "Action refused: latch released", {
            "released_matches": [
                {"metric": m.get("metric"), "scope": m.get("scope"),
                 "account": m.get("account"), "underlying": m.get("underlying"),
                 "row": {"tradingsymbol": (m.get("row") or {}).get("tradingsymbol")}}
                for m in refused]}, sim_mode=False, mode="live")
        REFUSED_KEYS.update(keys)
    new_status = entry["new_status"]
    if not led.placed:
        values = dict(status=agent.status, last_triggered_at=agent.last_triggered_at,
                      trigger_count=Agent.trigger_count - 1,
                      condition_first_true_at=agent.condition_first_true_at)
    elif new_status == "cooldown":
        values = dict(status="active")
    else:
        return
    async with async_session() as s:
        # Only while the row still holds what this fire wrote: a deactivation
        # made meanwhile is not undone.
        await s.execute(update(Agent).where(
            Agent.id == agent.id, Agent.status == new_status).values(**values))
        await s.commit()
    if broadcast_fn:
        broadcast_fn("agent_state", {"slug": agent.slug, "status": values["status"]})


async def release_preamble_claim(agent) -> None:
    """The once-per-activation preamble action was refused: let it run again."""
    async with async_session() as s:
        await s.execute(update(Agent).where(Agent.id == agent.id)
                        .values(preamble_fired_at=None))
        await s.commit()
    agent.preamble_fired_at = None
