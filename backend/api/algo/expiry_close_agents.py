"""Which agents run the expiry close, and for which exchange (#127).

One agent with two `expiry_close_cycle` calls replaces the four per-exchange
agents (`expiry-day-{mcx,nse}-{preclose-alert,itm-auto-close}`). Nothing else
in the code names a slug: the trigger, the T-10 / T+5 check, the dead-man
check, the readiness check and the close plan all ask this module.

  owner(agents, exchange)   the agent that stages `exchange`: the active
                            agent whose cycle calls cover it (a call naming
                            the exchange wins over ALL, then the lowest id);
                            with none, the old auto-close agent of that
                            exchange (kept for one release).
  refresh()                 reads the agents, registers the cycle parameters
                            (`expiry_cycle_config`) and alerts on an invalid
                            spec (which then runs on the defaults).
  close_agent_ids()         every agent whose order rows count as expiry
                            close rows (idempotence is per exchange + cycle +
                            leg across agents).
  retire_old_agents()       boot step: while a single agent is active the
                            four old agents are set inactive (never deleted;
                            their rows and edits stay).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from backend.api.algo import expiry_cycle_config as cc
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

SINGLE_AGENT_SLUG = "expiry-close-cycles"
OLD_CLOSE_SLUGS = {"MCX": "expiry-day-mcx-itm-auto-close", "NFO": "expiry-day-nse-itm-auto-close"}
OLD_ALERT_SLUGS = {"MCX": "expiry-day-mcx-preclose-alert", "NFO": "expiry-day-nse-preclose-alert"}
OLD_SLUGS = tuple(OLD_CLOSE_SLUGS.values()) + tuple(OLD_ALERT_SLUGS.values())
REFRESH_EVERY = timedelta(seconds=60)
_CACHE: dict = {"at": None, "agents": []}


def reset() -> None:
    _CACHE.update(at=None, agents=[])
    cc.set_configs({})


def _view(row) -> SimpleNamespace:
    return SimpleNamespace(id=row.id, slug=row.slug, name=row.name, status=row.status,
                           trade_mode=row.trade_mode, actions=list(row.actions or []))


def is_close_agent(agent) -> bool:
    return agent.slug in OLD_SLUGS or cc.has_cycle_action(agent.actions)


async def _query_agents() -> list:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import Agent
    async with async_session() as s:
        rows = (await s.execute(select(Agent.id, Agent.slug, Agent.name, Agent.status,
                                       Agent.trade_mode, Agent.actions))).all()
    return [a for a in map(_view, rows) if is_close_agent(a)]


def register(agents, now=None) -> dict[str, list[str]]:
    """Register the cycle parameters of `agents`; alert on an invalid spec.
    Returns {agent slug: problems}."""
    configs, problems = cc.from_agents(agents)
    cc.set_configs(configs)
    for slug, errors in problems.items():
        from backend.api.algo.expiry_escalation import send_expiry_action_alert
        body = (f"The close-cycle parameters of agent {slug} are not valid, so the default "
                f"cycles are used (cycle 1 T-70 hold 30 med, cycle 2 T-25 hold 10 high):\n"
                + "\n".join(f"  {e}" for e in errors) + "\nFix the agent's expiry_close_cycle calls.")
        logger.critical(f"[EXPIRY-AGENT] {body}")
        send_expiry_action_alert("Expiry close agent: invalid cycle parameters", body,
                                 episode=f"cycle_config_invalid:{slug}", now=now)
    return problems


async def refresh(force: bool = False, now_utc: datetime | None = None, query=None) -> list:
    """Agents of the expiry close (cached for a minute). A failed read keeps
    the last known agents and parameters."""
    now_utc = now_utc or datetime.now(timezone.utc)
    at = _CACHE["at"]
    if not force and at is not None and now_utc - at < REFRESH_EVERY:
        return _CACHE["agents"]
    try:
        agents = await (query or _query_agents)()
    except Exception as e:
        logger.error(f"[EXPIRY-AGENT] agents not read, keeping the last known set: {e}")
        return _CACHE["agents"]
    _CACHE.update(at=now_utc, agents=agents)
    register(agents)
    return agents


def owner(agents, exchange: str):
    """The agent that stages `exchange` (see module docstring), or None."""
    cfg = cc.config_for(exchange)
    by_id = {a.id: a for a in agents or []}
    if cfg is not None and cfg.agent_id in by_id:
        return by_id[cfg.agent_id]
    return next((a for a in agents or [] if a.slug == OLD_CLOSE_SLUGS.get(exchange)), None)


def is_single_agent(agent) -> bool:
    return agent is not None and cc.has_cycle_action(getattr(agent, "actions", None))


def readiness_rows(agents, exchange: str) -> dict:
    """{slug: (status, trade_mode)} of the agents the readiness check needs
    for `exchange`: the owning single agent, else an inactive single agent
    (so its name is reported), else the old alert + auto-close pair."""
    who = owner(agents, exchange)
    if not is_single_agent(who):
        idle = [a for a in agents or [] if cc.has_cycle_action(a.actions)]
        who = idle[0] if idle and (who is None or (who.status or "").lower() == "inactive") else None
    if who is not None:
        return {who.slug: (who.status, who.trade_mode)}
    old = (OLD_ALERT_SLUGS[exchange], OLD_CLOSE_SLUGS[exchange])
    return {a.slug: (a.status, a.trade_mode) for a in agents or [] if a.slug in old}


async def close_agent_ids(extra=None) -> list[int]:
    ids = {a.id for a in await refresh() if a.id is not None}
    if extra is not None:
        ids.add(extra)
    return sorted(ids)


def migrate_hold_param(rows) -> list[str]:
    """`hold` was renamed `autorelease` (2026-12-27). A stored cycle call that
    still carries `hold` is rewritten with autorelease=false (operator
    decision: release by hand for now); every other parameter is kept.
    Returns the slugs rewritten."""
    changed = []
    for a in rows:
        if not cc.has_cycle_action(a.actions):
            continue
        out, dirty = [], False
        for e in a.actions:
            if isinstance(e, dict) and e.get("type") == cc.ACTION and "hold" in (e.get("params") or {}):
                params = {("autorelease" if k == "hold" else k): (False if k == "hold" else v)
                          for k, v in e["params"].items()}
                e, dirty = {**e, "params": params}, True
            out.append(e)
        if dirty:
            a.actions = out
            changed.append(a.slug)
    return changed


async def retire_old_agents(session) -> list[str]:
    """Set the four old agents inactive while an active single agent exists.
    Returns the slugs changed. Rows, edits and history are kept."""
    from sqlalchemy import select
    from backend.api.models import Agent
    await session.flush()                      # a single agent inserted in this pass counts
    rows = (await session.execute(select(Agent))).scalars().all()
    for slug in migrate_hold_param(rows):
        logger.warning(f"[EXPIRY-AGENT] {slug}: parameter hold renamed autorelease (set false)")
    register([_view(a) for a in rows if is_close_agent(_view(a))])   # boot validation
    if not any((a.status or "").lower() != "inactive" and cc.has_cycle_action(a.actions)
               for a in rows):
        return []
    changed = []
    for a in rows:
        if a.slug in OLD_SLUGS and (a.status or "").lower() != "inactive":
            a.status = "inactive"
            changed.append(a.slug)
    if changed:
        logger.warning(f"[EXPIRY-AGENT] single expiry close agent is active; set inactive: "
                       f"{', '.join(sorted(changed))}")
    return changed
