"""#224: a refused action does not use up the agent's fire.

The engine claims before it acts (per-key latch, cooldown status, fire count,
preamble claim). When the position gate refused because somebody else holds the
contract, these give the latch and cooldown back, and remember which order
actions are still owed: a retry runs those and nothing else. Cancels, summaries,
flags and closes that already ran or failed are never repeated.
"""
import hashlib
import json

from sqlalchemy import update

from backend.api.algo.agent_engine_latch import _latch_key
from backend.api.algo.order_inflight import ledger
from backend.api.database import async_session
from backend.api.models import Agent
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Latch key -> what a refused fire still owes: {"sig": actions, "run": {index:
# contracts | None}}. The breach was already announced, so a retry sends no
# second breach alert. Dropped on success, recovery, a new session or an edit.
PLANS: dict = {}
# agent id -> (preamble signature, {index: contracts | None}). Memory only.
PREAMBLE_PENDING: dict = {}


def signature(actions) -> str:
    return hashlib.sha1(json.dumps(actions, sort_keys=True, default=str).encode()).hexdigest()


def _keys(agent, matches: list) -> set:
    return {_latch_key(agent.slug, m) for m in matches or []}


def _union(runs: list) -> dict:
    out: dict = {}
    for run in runs:
        for i, contracts in run.items():
            if contracts is None or out.get(i, []) is None:
                out[i] = None
            else:
                out[i] = out.get(i, []) + [c for c in contracts if c not in out.get(i, [])]
    return out


def owed(action_type: str, led) -> "tuple[bool, list | None]":
    """(owed at all, contracts) for an action refused for somebody else's order.

    Only the two close actions are narrowed to the refused contracts: a retry
    of anything else re-runs whole (an expiry close has its own cycle and
    in-flight checks). A placed parent with only its hedge refused owes nothing.
    """
    if action_type in ("close_position", "chase_close_positions"):
        return True, led.held
    if action_type in ("order", "place_order") and led.placed:
        return False, None
    return True, None


def owe(refusals, index: str, action_type: str, led=None) -> None:
    """After an action: if somebody else's order refused it, record what is
    owed, on the chain and on the fire / fan-out row that ran the chain."""
    if led and not led.foreign:
        return
    due, contracts = owed(action_type, led) if led else (True, None)  # skipped, not run
    if due:
        refusals.retry[index] = contracts
        if refusals.parent:
            refusals.parent.retry[index] = contracts


async def run_preamble(agent, preamble: list, dispatch, *, can_fire_once: bool, live: bool) -> None:
    """Run the preamble's entries through `dispatch(entry, once)`. A once-only
    entry refused for a held contract stays owed, and only it runs again. A
    fresh activation starts over; sim runs neither read nor write what is owed."""
    sig = signature(preamble)
    owed_sig, pending = PREAMBLE_PENDING.pop(agent.id, (sig, {})) if live else (sig, {})
    if can_fire_once or owed_sig != sig:
        pending = {}
    still: dict = {}
    with ledger():  # one root, so a cancel in one entry is seen by the next
        for i, entry in enumerate(preamble):
            if not isinstance(entry, dict):
                continue
            once = can_fire_once or i in pending
            if still and once and entry.get("type") in ("order", "place_order"):
                still[i] = None  # it follows the refused one
                continue
            try:
                with ledger(only=pending.get(i)) as led:
                    await dispatch(entry, once)
                if led.retry:  # the entry ran as a one-action chain
                    still[i] = led.retry.get("0")
            except Exception as e:
                logger.error(
                    f"Agent [{agent.slug}]: preamble entry {entry.get('type')!r} failed — {e}")
    if live and still:
        PREAMBLE_PENDING[agent.id] = (sig, still)


def is_live_entry(entry: dict) -> bool:
    """Sim, replay and run-now fires never read or write the live retry state."""
    return not (entry.get("bypass_schedule") or entry.get("sim_mode") or entry.get("replay_mode"))


def plan_for(agent, matches: list) -> "dict | None":
    """What a re-fire on these matches may run; None = the whole chain."""
    keys = _keys(agent, matches)
    if not keys or not keys <= PLANS.keys():
        return None  # something in it is a new breach
    sig = signature(agent.actions)
    if any(PLANS[k]["sig"] != sig for k in keys):
        return None  # the agent was edited since
    return _union([PLANS[k]["run"] for k in keys])


def is_refused_retry(agent, entry: dict) -> bool:
    return is_live_entry(entry) and plan_for(agent, entry.get("latched_matches")) is not None


async def settle_refusal(agent, entry: dict, led, broadcast_fn) -> None:
    """After a fire's actions: give back what the refused part consumed, and
    record what it still owes (`led.rows` per fan-out row, else `led.retry`)."""
    if not is_live_entry(entry):
        return
    # Asked before anything changes: did this fire write its own breach event?
    announced = not is_refused_retry(agent, entry)
    rows = list(led.rows)
    if not rows and led.retry:
        rows = [(m, led.retry) for m in
                entry.get("fire_matches") or entry.get("latched_matches") or []]
    try:
        await _record_taken(agent, entry, _keys(agent, [m for m, _ in rows]))
        if rows:
            await _give_back(agent, entry, rows, broadcast_fn, announced)
    except Exception as e:
        logger.error(f"Agent [{agent.slug}]: could not settle a refused fire: {e}")


async def _log_latch(agent, event_type: str, text: str, field: str, matches: list,
                     plan: "dict | None" = None) -> None:
    """Read back by latch hydration, so a restart lands on the same latch."""
    from backend.api.algo.events import log_event
    await log_event(agent, event_type, text, {"retry": plan, field: [
        {"metric": m.get("metric"), "scope": m.get("scope"),
         "account": m.get("account"), "underlying": m.get("underlying"),
         "value": m.get("value"),
         "row": {"tradingsymbol": (m.get("row") or {}).get("tradingsymbol")}}
        for m in matches]}, sim_mode=False, mode="live")


async def _record_taken(agent, entry: dict, still_refused: set) -> None:
    """A retry that acted sent no breach alert, so nothing else records it."""
    taken = [m for m in entry.get("latched_matches") or []
             if _latch_key(agent.slug, m) in PLANS
             and _latch_key(agent.slug, m) not in still_refused]
    if taken:
        for key in _keys(agent, taken):
            PLANS.pop(key, None)
        await _log_latch(agent, "latch_taken", "Refused action went through",
                         "latched_matches", taken)


async def _give_back(agent, entry: dict, rows: list, broadcast_fn, announced: bool) -> None:
    from backend.api.algo import agent_engine
    sig = signature(agent.actions)
    for match, run in rows:
        key = _latch_key(agent.slug, match)
        agent_engine._V2_LATCH.pop(key, None)
        plan = {"sig": sig, "run": run}
        # After a breach event, say it again: hydration drops the plan on it.
        if announced or PLANS.get(key) != plan:
            PLANS[key] = plan
            await _log_latch(agent, "latch_released", "Action refused: latch released",
                             "released_matches", [match], plan)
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
