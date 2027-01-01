"""Row-to-AgentInfo projection and builtin/event-agent classification helpers.

Extracted verbatim from backend/api/routes/agents.py (no behaviour change);
agents.py re-exports every name below.
"""

from backend.api.models import Agent
from backend.api.routes.agents_schemas import AgentInfo


def _age_lifespan_expires_at_iso(a: Agent) -> str | None:
    """Return lifespan_expires_at as ISO string or None.

    Extracted from _agent_to_info to remove nested ternary."""
    val = getattr(a, "lifespan_expires_at", None)
    return val.isoformat() if val else None


def _event_agent_resolved_channels(a: Agent) -> list[dict]:
    """Read-only channel-resolution preview for the Automation page —
    what `event_agents.py:_dispatch_agent` (line ~609) would ACTUALLY
    dispatch this agent's alerts to right now. Calls
    `alert_routing.resolve_channels()` with the EXACT same kwargs that
    dispatch call uses: `name=slug`, `priority=agent.priority`,
    `agent_events=agent.events` — no `level`/`tags`, since the real
    dispatch call doesn't pass them either (no current rule consults
    them; see that function's own docstring).

    Gated strictly to `kind == 'event'` — a cycle/threshold agent has
    no `priority` set and is never routed through this resolver at all
    (it's evaluated by `agent_engine.run_cycle()`, a completely
    different dispatch path). Calling `resolve_channels()` for one
    would both show a fabricated channel set that has nothing to do
    with how that agent actually alerts, AND spam
    `alert_routing._warn_catch_all_once()`'s one-per-process WARNING
    log on every single page load (a fresh, never-seen `(name,
    priority)` combination for every cycle agent with no priority).

    Returns a deep copy, never a live reference — `resolve_channels()`
    can hand back the agent's own `agent.events` list, or a shared
    reference into `alert_routing._PER_SLUG_OVERRIDES`,
    `_TIER_DEFAULTS`, or `CATCH_ALL_CHANNELS`. This is a read-only
    display field; nothing reachable from an HTTP response may be a
    live handle into one of those module-level tables.
    """
    if getattr(a, "kind", None) != "event":
        return []
    from backend.api.algo import alert_routing
    resolved = alert_routing.resolve_channels(
        name=getattr(a, "slug", None), priority=getattr(a, "priority", None),
        agent_events=getattr(a, "events", None),
    )
    return [dict(ch) for ch in resolved]


def _is_builtin_seeded_event_agent(a: Agent) -> bool:
    """True when `a` is one of the 23 code-seeded `kind='event'` agents in
    `event_agents.SEEDED_AGENTS` — the Automation page's "Built-in" label
    source.

    Deliberately NOT `Agent.is_system`: confirmed live on dev,
    `seed_event_agents()`'s insert path never sets that flag, so all 23
    seeded event-kind rows carry `is_system=False` (the model default).
    `is_system=True` only ever applies to `kind='cycle'` BUILTIN_AGENTS
    (via `agent_engine._ae_build_agent_row`) and bracket/template rows
    mirrored from `OrderTemplate` — a disjoint set from these 23. Reusing
    `is_system` here would mislabel, and broadening its real meaning would
    also change `delete_agent`'s delete-gate semantics (out of scope for
    this display-only label — see that route below).

    Pure slug-membership check against the existing code-level catalog,
    read-only and computed at serialization time, never a stored column —
    same contract as `_event_agent_resolved_channels` above. Gated to
    `kind == 'event'` first, matching that function's own gate.
    """
    if getattr(a, "kind", None) != "event":
        return False
    from backend.api.algo.event_agents import SEEDED_AGENTS
    return getattr(a, "slug", None) in {spec["slug"] for spec in SEEDED_AGENTS}


def _age_is_builtin_agent(a: Agent) -> bool:
    """True for ANY built-in agent, whatever its `kind` — the union of
    `Agent.is_system` (`kind='cycle'` BUILTIN_AGENTS rows, plus the
    now-inert bracket/template rows mirrored from the retired
    `OrderTemplate` table) and `_is_builtin_seeded_event_agent` (the 23
    code-seeded `kind='event'` rows, which never set `is_system`).

    Used ONLY by the ownership gate below (`_age_check_mutation_auth`)
    as a defense-in-depth check — a plain `trader` must never be able
    to mutate a built-in agent regardless of what `owner_user_id`
    happens to hold (it should always be NULL for a builtin row by
    construction, but this check doesn't rely on that staying true).
    This is DELIBERATELY the same `agent.is_system or
    _is_builtin_seeded_event_agent(agent)` expression `delete_agent`
    already used before this fix — reused here, not reinvented, so the
    two call sites can never disagree on what counts as "built-in"."""
    return bool(getattr(a, "is_system", False)) or _is_builtin_seeded_event_agent(a)


def _agent_to_info(a: Agent) -> AgentInfo:
    return AgentInfo(
        id=a.id, slug=a.slug, name=a.name,
        long_name=getattr(a, "long_name", None),
        description=a.description,
        conditions=a.conditions or {}, events=a.events or [],
        actions=a.actions or [], scope=a.scope,
        schedule=a.schedule, cooldown_minutes=a.cooldown_minutes,
        fire_at_time=getattr(a, "fire_at_time", None),
        status=a.status,
        last_triggered_at=(a.last_triggered_at.isoformat()
                           if a.last_triggered_at else None),
        trigger_count=a.trigger_count, last_error=a.last_error,
        is_system=a.is_system,
        lifespan_type=getattr(a, "lifespan_type", "persistent") or "persistent",
        lifespan_max_fires=getattr(a, "lifespan_max_fires", None),
        lifespan_expires_at=_age_lifespan_expires_at_iso(a),
        trade_mode=getattr(a, "trade_mode", "paper") or "paper",
        debounce_minutes=int(getattr(a, "debounce_minutes", 0) or 0),
        tags=list(getattr(a, "tags", None) or []),
        blackout_windows=list(getattr(a, "blackout_windows", None) or []),
        kind=getattr(a, "kind", "cycle") or "cycle",
        tier=getattr(a, "tier", "medium") or "medium",
        topic=getattr(a, "topic", "general") or "general",
        group=getattr(a, "group_name", None),
        cli_source=getattr(a, "cli_source", None),
        given=list(getattr(a, "given", None) or []),
        preamble=list(getattr(a, "preamble", None) or []),
        has_explicit_alert=bool(getattr(a, "has_explicit_alert", False)),
        resolved_channels=_event_agent_resolved_channels(a),
        is_builtin_event=_is_builtin_seeded_event_agent(a),
        owner_user_id=getattr(a, "owner_user_id", None),
        run_priority=getattr(a, "run_priority", None) or 5,
    )
