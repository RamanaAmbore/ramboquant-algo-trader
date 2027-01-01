"""#224: one rule for an action refused because somebody else holds the contract.

The engine claims before it acts (per-key latch, cooldown status, fire count,
preamble claim). If nothing else in that fire ran or placed anything, the claim
is given back and the whole chain retries. If anything did, the fire stays
consumed and the operator is told to act on the refused order by hand.
"""
from sqlalchemy import update

from backend.api.algo.agent_engine_latch import _latch_key
from backend.api.database import async_session
from backend.api.models import Agent
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Latch keys (and ("preamble", agent id)) whose fire was given back. Their
# retry sends no second breach alert, and stays given back if it is skipped for
# another reason. Rebuilt for latch keys from `latch_released` events.
REFUSED_KEYS: set = set()


def _keys(agent, matches: list) -> set:
    return {_latch_key(agent.slug, m) for m in matches or []}


def _is_live(entry: dict) -> bool:
    return not (entry.get("bypass_schedule") or entry.get("sim_mode") or entry.get("replay_mode"))


def is_refused_retry(agent, entry: dict) -> bool:
    keys = _keys(agent, entry.get("latched_matches"))
    return _is_live(entry) and bool(keys) and keys <= REFUSED_KEYS


def _nothing_ran(led) -> bool:
    return not (led.ran or led.placed)


async def claim_retry(agent, entry: dict) -> None:
    """A retry writes no `triggered` event, so the claim is recorded before it
    acts: a crash mid-retry must not look like a fire still owed."""
    try:
        await _log_latch(agent, "latch_taken", "Retrying a refused action",
                         "latched_matches", entry.get("latched_matches"))
    except Exception as e:
        logger.error(f"Agent [{agent.slug}]: could not record the retry: {e}")


async def settle_refusal(agent, entry: dict, led, broadcast_fn) -> None:
    if not _is_live(entry):
        return
    keys = _keys(agent, entry.get("latched_matches"))
    retry = bool(keys & REFUSED_KEYS)  # a new match must not consume an owed one
    try:
        if _nothing_ran(led) and (led.foreign or retry):
            await _give_back(agent, entry, broadcast_fn)
        else:
            REFUSED_KEYS.difference_update(keys)
            _alert_not_retried(agent, led)
    except Exception as e:
        logger.error(f"Agent [{agent.slug}]: could not settle a refused fire: {e}")


async def settle_preamble(agent, led, claimed: bool) -> None:
    """The same rule for the once-per-activation preamble entries."""
    if not claimed:
        return
    key = ("preamble", agent.id)
    try:  # never raises: `run_cycle` has no guard around the preamble
        if _nothing_ran(led) and (led.foreign or key in REFUSED_KEYS):
            REFUSED_KEYS.add(key)
            await release_preamble_claim(agent)
        else:
            REFUSED_KEYS.discard(key)
            _alert_not_retried(agent, led)
    except Exception as e:
        logger.error(f"Agent [{agent.slug}]: could not settle a refused preamble: {e}")


def forget_latches() -> None:
    """New session: latch markers go, preamble claims are still owed."""
    REFUSED_KEYS.difference_update({k for k in REFUSED_KEYS if k[0] != "preamble"})


def _alert_not_retried(agent, led) -> None:
    if not led.holds:
        return
    from backend.shared.helpers.alert_utils import _DISPATCH_LOGGER
    body = (f"{'; '.join(led.holds)}; not retried, act manually. Later orders "
            "in the chain were not placed.")
    _DISPATCH_LOGGER.warning(
        f"[POSITION-BUSY] {agent.slug}: {body}",
        extra={"tags": ["agent", "alert"], "alert_event": "agent_close_hold",
               "title": f"Not retried, act manually: {agent.slug}", "body": body,
               "action_required": True, "agent_id": agent.id, "agent_name": agent.slug},
    )


async def _log_latch(agent, event_type: str, text: str, field: str, matches: list) -> None:
    """Read back by latch hydration, so a restart lands on the same latch."""
    from backend.api.algo.events import agent_event_queue, log_event
    await log_event(agent, event_type, text, {field: [
        {"metric": m.get("metric"), "scope": m.get("scope"),
         "account": m.get("account"), "underlying": m.get("underlying"),
         "value": m.get("value"),
         "row": {"tradingsymbol": (m.get("row") or {}).get("tradingsymbol")}}
        for m in matches or []]}, sim_mode=False, mode="live")
    await agent_event_queue.flush()  # queued otherwise: a crash would lose it


async def _give_back(agent, entry: dict, broadcast_fn) -> None:
    from backend.api.algo import agent_engine
    matches = entry.get("latched_matches") or []
    keys = _keys(agent, matches)
    for key in keys:
        agent_engine._V2_LATCH.pop(key, None)
    REFUSED_KEYS.update(keys)
    await _log_latch(agent, "latch_released", "Action refused: latch released",
                     "released_matches", matches)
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
    async with async_session() as s:
        await s.execute(update(Agent).where(Agent.id == agent.id)
                        .values(preamble_fired_at=None))
        await s.commit()
    agent.preamble_fired_at = None
