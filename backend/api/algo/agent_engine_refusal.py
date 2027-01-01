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

    Also when other positions of the same fire went through: a re-fire only
    finds positions still open and free. The exception is a fire that already
    let a `place_order` through, which a re-fire would repeat.
    """
    if entry.get("bypass_schedule") or entry.get("sim_mode") or entry.get("replay_mode"):
        return
    refused = list(led.blocked_matches)
    if not refused and led.foreign:
        refused = entry.get("fire_matches") or entry.get("latched_matches") or []
    try:
        if refused and not led.opened:
            await _give_back(agent, entry, refused, broadcast_fn)
        else:
            await _record_taken(agent, entry)
    except Exception as e:
        logger.error(f"Agent [{agent.slug}]: could not settle a refused fire: {e}")


async def _log_latch(agent, event_type: str, text: str, field: str, matches: list) -> None:
    """Read back by latch hydration, so a restart lands on the same latch."""
    from backend.api.algo.events import log_event
    await log_event(agent, event_type, text, {field: [
        {"metric": m.get("metric"), "scope": m.get("scope"),
         "account": m.get("account"), "underlying": m.get("underlying"),
         "value": m.get("value"),
         "row": {"tradingsymbol": (m.get("row") or {}).get("tradingsymbol")}}
        for m in matches]}, sim_mode=False, mode="live")


async def _record_taken(agent, entry: dict) -> None:
    """A retry that acted sent no breach alert, so nothing else records it."""
    keys = _keys(agent, entry.get("latched_matches"))
    if keys & REFUSED_KEYS:
        REFUSED_KEYS.difference_update(keys)
        await _log_latch(agent, "latch_taken", "Refused action went through",
                         "latched_matches", entry.get("latched_matches"))


async def _give_back(agent, entry: dict, refused: list, broadcast_fn) -> None:
    from backend.api.algo import agent_engine
    keys = _keys(agent, refused)
    for key in keys:
        agent_engine._V2_LATCH.pop(key, None)
    if not keys <= REFUSED_KEYS:
        await _log_latch(agent, "latch_released", "Action refused: latch released",
                         "released_matches", refused)
        REFUSED_KEYS.update(keys)
    new_status = entry["new_status"]
    async with async_session() as s:
        # Only while the row still holds what this fire wrote: a deactivation
        # made meanwhile is not undone.
        await s.execute(update(Agent).where(
            Agent.id == agent.id, Agent.status == new_status,
        ).values(status=agent.status, last_triggered_at=agent.last_triggered_at,
                 trigger_count=Agent.trigger_count - 1,
                 condition_first_true_at=agent.condition_first_true_at))
        await s.commit()
    if broadcast_fn:
        broadcast_fn("agent_state", {"slug": agent.slug, "status": agent.status})


async def release_preamble_claim(agent) -> None:
    """The once-per-activation preamble action was refused: let it run again."""
    async with async_session() as s:
        await s.execute(update(Agent).where(Agent.id == agent.id)
                        .values(preamble_fired_at=None))
        await s.commit()
    agent.preamble_fired_at = None
