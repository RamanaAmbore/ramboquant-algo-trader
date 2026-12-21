"""Cycle gates, debounce and shadow-lifespan helpers, extracted from agent_engine.py."""

from datetime import datetime, timezone


# delegates to agent_engine.logger at call time (tests monkeypatch it)
from backend.api.algo.agent_engine_seed_sync import logger


def _cycle_should_skip_schedule(agent, *, any_market_open: bool,
                                bypass_schedule: bool) -> bool:
    """True when the agent should be skipped due to its schedule setting.

    schedule='never' → always skip.
    schedule='market_hours' → skip when no market is open (unless bypassed).
    """
    if agent.schedule == "never":
        return True
    if (not bypass_schedule
            and agent.schedule == "market_hours"
            and not any_market_open):
        return True
    return False


def _cycle_in_cooldown(agent, *, bypass_schedule: bool) -> bool:
    """True when the agent is in cooldown and the window has not elapsed."""
    if agent.status != "cooldown" or bypass_schedule:
        return False
    if not agent.last_triggered_at:
        return False
    elapsed = (datetime.now(timezone.utc) - agent.last_triggered_at).total_seconds() / 60
    return elapsed < agent.cooldown_minutes


def _cycle_apply_debounce(
    agent,
    matches: list,
    now,
    *,
    sim_mode: bool,
) -> tuple[list, object, bool]:
    """Apply the debounce state machine and return updated latch state.

    Returns (matches_after, new_first_true_at, latch_changed).

    State machine (runs only when debounce_minutes > 0 and not sim_mode):
      match=False + latch set  → clear latch (re-arm); matches unchanged
      match=True  + latch None → set latch to now, suppress (matches=[])
      match=True  + latch set, elapsed < window → suppress (matches=[])
      match=True  + latch set, elapsed >= window → fire normally
    """
    debounce_min = int(getattr(agent, "debounce_minutes", 0) or 0)
    new_first_true_at = agent.condition_first_true_at
    changed = False

    if debounce_min <= 0 or sim_mode:
        # Sim runs bypass debounce; zero window = no gate.
        return matches, new_first_true_at, changed

    if not matches:
        if agent.condition_first_true_at is not None:
            new_first_true_at = None
            changed = True
    else:
        if agent.condition_first_true_at is None:
            new_first_true_at = now
            changed = True
            logger.info(
                f"Agent [{agent.slug}] debounce armed "
                f"({debounce_min}m); waiting for sustained condition"
            )
            matches = []
        else:
            elapsed_min = (now - agent.condition_first_true_at).total_seconds() / 60.0
            if elapsed_min < debounce_min:
                matches = []
            # else: window crossed — let matches through; latch cleared
            # naturally after the fire commit.

    return matches, new_first_true_at, changed


def _initial_shadow_remaining(agent) -> int | None:
    """
    Compute the shadow remaining-fires count for an agent at sim
    iteration start. Mirrors the real lifespan budget at the moment
    the iteration begins, then ticks down in-memory only.

      - `persistent`  → None (no cap; never exhausts in sim)
      - `one_shot`    → 1 fire (always)
      - `n_fires`     → max - current_trigger_count, floor 0
      - `until_date`  → 999 fires (treat as effectively unlimited;
                        until_date is time-based, not fire-count-based.
                        Time-based exhaustion is handled separately at
                        the top of run_cycle.)
    """
    lt = getattr(agent, "lifespan_type", "persistent")
    if lt == "persistent" or not lt:
        return None
    if lt == "one_shot":
        return 1
    if lt == "n_fires":
        max_fires = getattr(agent, "lifespan_max_fires", None)
        used      = getattr(agent, "trigger_count", 0) or 0
        if max_fires is None:
            return None  # malformed config → don't cap shadow
        return max(0, int(max_fires) - int(used))
    if lt == "until_date":
        return 999
    return None


def _cycle_shadow_lifespan_exhausted(agent, alert_state: dict) -> bool:
    """Check (and initialise if needed) the sim shadow-lifespan quota.

    Returns True when the agent's shadow quota is exhausted for this sim
    iteration.  Mutates alert_state to initialise the shadow slot and to mark
    exhaustion so the simulator report doesn't double-count.
    """
    ls_state = alert_state.setdefault('shadow_lifespan', {})
    shadow = ls_state.get(agent.id)
    if shadow is None:
        shadow = {
            'remaining': _initial_shadow_remaining(agent),
            'exhausted': False,
        }
        ls_state[agent.id] = shadow
    if shadow.get('exhausted') or (shadow['remaining'] is not None
                                   and shadow['remaining'] <= 0):
        exh = alert_state.setdefault('lifespan_exhausted_agents', [])
        if agent.id not in exh:
            exh.append(agent.id)
        shadow['exhausted'] = True
        return True
    return False


def _cycle_shadow_lifespan_decrement(agent, alert_state: dict) -> None:
    """Decrement the sim shadow-lifespan counter after a fire.

    Marks exhaustion when remaining hits 0 so the next tick's skip check
    fires correctly.
    """
    ls_state = alert_state.setdefault('shadow_lifespan', {})
    shadow = ls_state.get(agent.id)
    if shadow is not None and shadow.get('remaining') is not None:
        shadow['remaining'] -= 1
        if shadow['remaining'] <= 0:
            shadow['exhausted'] = True
            exh = alert_state.setdefault('lifespan_exhausted_agents', [])
            if agent.id not in exh:
                exh.append(agent.id)


def _cycle_compute_post_fire_status(agent, *, bypass_schedule: bool) -> tuple[str, int]:
    """Compute (new_status, new_trigger_count) for an agent that just fired.

    When bypass_schedule is True (sim mode) the agent's DB row must not be
    mutated, so we return the current values unchanged.
    """
    if bypass_schedule:
        return agent.status, (agent.trigger_count or 0)
    new_trigger_count = (agent.trigger_count or 0) + 1
    lifespan = getattr(agent, "lifespan_type", "persistent") or "persistent"
    if lifespan == "one_shot":
        new_status: str = "completed"
    elif (lifespan == "n_fires"
          and agent.lifespan_max_fires is not None
          and new_trigger_count >= agent.lifespan_max_fires):
        new_status = "completed"
    else:
        new_status = "cooldown"
    return new_status, new_trigger_count
