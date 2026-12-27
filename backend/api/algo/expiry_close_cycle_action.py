"""The `expiry_close_cycle` action and the cycle's own alert (#127).

One call per cycle in the agent's DO list. The agent's condition
(`is_expiry_close_active`) is a wide gate, so the action runs on every agent
fire of an expiry day and is a cheap no-op outside its cycle: no broker call
until the exchange is inside the cycle the call names AND this agent owns
that exchange. Inside the cycle it runs the same scan + staging the
one-minute trigger runs (`run_close_cycles`), so a fire and the trigger are
interchangeable and idempotent from the order rows.

Alert: with `alert=true` one alert per exchange and cycle goes out
`alert_lead` minutes before the cycle's start, listing what will be closed
(cycle 1 adds the margin / freeze preflight). It is sent by the trigger, not
by the agent fire: the agent's own fire sends no generic alert.
"""

from __future__ import annotations

from backend.api.algo import expiry_cycle_config as cc
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_PAPER_DONE: dict[tuple, str] = {}


def targets(params: dict | None) -> tuple[str, ...]:
    exchange = str((params or {}).get("exchange") or "ALL").strip().upper()
    if exchange == "NSE":
        exchange = "NFO"
    return cc.EXCHANGES if exchange == "ALL" else ((exchange,) if exchange in cc.EXCHANGES else ())


def call_cycle(params: dict | None) -> int | None:
    try:
        cycle = int(float((params or {}).get("cycle")))
    except (TypeError, ValueError):
        return None
    return cycle if cycle in (1, 2) else None


def _minutes(shim, exchange: str):
    from backend.api.algo.grammar_tokens.metric_is_expiry_preclose_alert_window import (
        _MINUTES_UNTIL_CLOSE_RESOLVERS)
    resolver = _MINUTES_UNTIL_CLOSE_RESOLVERS.get(exchange)
    return resolver(shim, None) if resolver else None


def exchanges_in_cycle(agent, params, shim, *, owned_only: bool = True) -> list[str]:
    """Exchanges of this call that are inside the call's cycle right now and
    (live) are owned by `agent`. No broker call."""
    from backend.api.algo.expiry_cycles import current_cycle
    cycle = call_cycle(params)
    out = []
    for exchange in cc.each_exchange(targets(params)):
        cfg = cc.config_for(exchange)
        if owned_only and (cfg is None or cfg.agent_id != getattr(agent, "id", None)):
            continue
        if cycle is not None and current_cycle(_minutes(shim, exchange)) == cycle:
            out.append(exchange)
    return out


def agent_in_a_cycle(agent, context) -> bool:
    """True when an exchange `agent` owns is inside cycle 1 or 2 right now."""
    from backend.api.algo.expiry_context_shim import expiry_context_shim
    shim = expiry_context_shim(context)
    return any(exchanges_in_cycle(agent, {"exchange": "ALL", "cycle": n}, shim) for n in (1, 2))


async def action_live_expiry_close_cycle(agent, context: dict, params: dict):
    """Live handler. Stages the call's cycle for the exchanges this agent owns."""
    from backend.api.algo.expiry_close_agents import refresh
    from backend.api.algo.expiry_context_shim import expiry_context_shim
    await refresh()
    shim = expiry_context_shim(context)
    due = exchanges_in_cycle(agent, params, shim)
    if not due:
        return
    from backend.api.algo.actions_live import _action_live_expiry_auto_close
    for exchange in cc.each_exchange(due):
        logger.info(f"[LIVE] expiry_close_cycle: agent {agent.slug} cycle {call_cycle(params)} "
                    f"on {exchange}")
        await _action_live_expiry_auto_close(agent, context, {"exchange": exchange})


def paper_call_due(agent, params, context) -> bool:
    """Paper / simulator: run the dry-run close once per agent, call and day,
    and (when the context has a countdown) only inside the call's cycle."""
    from backend.api.algo.expiry_context_shim import expiry_context_shim
    shim = expiry_context_shim(context)
    if context is not None and not exchanges_in_cycle(agent, params, shim, owned_only=False):
        return False
    key = (getattr(agent, "id", None), targets(params), call_cycle(params))
    day = str(getattr(getattr(shim, "now", None), "date", lambda: "")())
    if _PAPER_DONE.get(key) == day:
        return False
    _PAPER_DONE[key] = day
    return True


# ---- the cycle's own alert --------------------------------------------------

def alert_due(mins: float | None, exchange: str | None = None) -> int | None:
    """Cycle whose alert is due at `mins` minutes to the close: from
    `alert_lead` minutes before the cycle's start until a minute after it
    (so `alert_lead=0` alerts as the cycle starts). None when no agent owns
    the exchange, the cycle has `alert=false`, or outside that span."""
    if mins is None:
        return None
    for n in (1, 2):
        cycle = cc.agent_cycle(n, exchange)
        if cycle is not None and cycle.alert and \
                cycle.start - 1.0 < mins <= cycle.start + cycle.alert_lead:
            return n
    return None


async def _render(exchange: str):
    from backend.api.algo.agent_engine_rich_alert import _v2_expiry_scan_and_render
    return await _v2_expiry_scan_and_render(exchange)


async def send_cycle_alert(agent, exchange: str, cycle: int, mins: float, now, *,
                           render=_render, preflight=None) -> bool:
    """One alert per exchange and cycle per day. Nothing to close: no alert
    (and the next pass looks again). Returns True when it was sent."""
    if agent is None or (getattr(agent, "status", "") or "").lower() == "inactive":
        return False
    params = cc.agent_cycle(cycle, exchange)
    episode = f"cycle_alert:{exchange}:{cycle}"
    from backend.api.algo.expiry_escalation import episode_already_sent, send_expiry_action_alert
    if params is None or episode_already_sent(episode, now):     # sent already: no second scan
        return False
    try:
        text, positions = await render(exchange)
    except Exception as e:
        text, positions = f"(position detail unavailable: {e})", []
    if text is None:
        return False
    lines = [text]
    if cycle == 1:
        if preflight is None:
            from backend.api.algo.expiry_freeze_slice import preflight_section as preflight
        extra = await preflight(positions)
        if extra:
            lines.append(extra)
    hold = (f"Closes are staged HELD and released by themselves after {params.hold_minutes:g} min "
            f"into a {params.tier} chase." if params.autorelease
            else f"Closes are staged HELD with no auto-release: release or cancel them by hand "
                 f"(then a {params.tier} chase runs).")
    lines.append(f"Cycle {cycle} stages at T-{params.start:g} ({max(0.0, mins - params.start):.0f} "
                 f"min from now). {hold}")
    return send_expiry_action_alert(
        f"{exchange} expiry: close cycle {cycle} starts soon", "\n".join(lines),
        episode=episode, agent=agent, now=now)
