"""Agent CRUD schemas: constants, ISO parser and msgspec request/response structs.

Extracted verbatim from backend/api/routes/agents.py (no behaviour change);
agents.py re-exports every name below.
"""

from litestar.exceptions import HTTPException
from typing import Annotated, Literal
from datetime import datetime
import msgspec
from datetime import timezone


# Valid lifespan_type values — see backend/api/models.py::Agent for
# semantics. Engine treats any other value as 'persistent' but the
# CRUD layer rejects unknowns up-front so config typos surface as
# 400s rather than silently becoming persistent.
_LIFESPAN_TYPES = {"persistent", "one_shot", "n_fires", "until_date"}


def _parse_iso_dt(s):
    """Parse an ISO 8601 datetime string into a tz-aware UTC datetime,
    or return None for empty / null input. Operator-supplied strings
    may omit the timezone (e.g. "2026-05-15T15:30:00") — assume UTC
    in that case so the comparison against now-UTC in the engine
    stays sane."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except (ValueError, TypeError):
        raise HTTPException(status_code=400,
            detail=f"lifespan_expires_at must be an ISO datetime; got {s!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class AgentInfo(msgspec.Struct):
    id: int
    slug: str
    name: str
    # 3-part descriptor: "condition - alert - action". Optional for
    # legacy / custom agents; required-by-convention for built-ins.
    long_name: str | None
    description: str | None
    conditions: dict
    events: list
    actions: list
    scope: str
    schedule: str | None
    cooldown_minutes: int
    fire_at_time: str | None
    status: str
    last_triggered_at: str | None
    trigger_count: int
    last_error: str | None
    is_system: bool
    # Lifespan — see backend/api/models.py::Agent for semantics.
    # 'persistent' (default), 'one_shot', 'n_fires', 'until_date'.
    lifespan_type:        str        = "persistent"
    lifespan_max_fires:   int | None = None
    lifespan_expires_at:  str | None = None
    # Phase 21 — debounce "for N minutes" gate. 0 = fire immediately.
    debounce_minutes:     int        = 0
    # Phase 22 — free-form tags + IST blackout windows.
    tags:                 list       = msgspec.field(default_factory=list)
    blackout_windows:     list       = msgspec.field(default_factory=list)
    # Per-agent trade routing — 'paper' or 'live'. Consulted by
    # actions._resolve_mode. On prod only `trade_mode == 'live'` can
    # resolve to live, and only with HALT off and no force_paper; on dev
    # it is ignored (dev resolves to shadow or paper from the session).
    trade_mode:           str        = "paper"
    # 'cycle' (ordinary metric-threshold agent, evaluated every engine
    # tick) or 'event' (matches each new log record — see
    # backend/api/algo/event_agents.py). Mirrors Agent.kind verbatim;
    # the frontend's read-only event-agent editor gates on this field.
    kind:                 str        = "cycle"
    # Alert hierarchy / noise-reduction fields — see Agent.tier / .topic
    # in backend/api/models.py for full semantics.
    tier:                  str        = "medium"
    topic:                 str        = "general"
    # Sprint 7 "#group=" CLI directive — mirrors AgentCreateRequest.group /
    # the ORM attribute `group_name` (`group` is reserved SQL). None =
    # ungrouped. Read path was previously missing — same getattr-guarded
    # convention as templates.py:_to_out's `group=getattr(row, "group_name",
    # None)` for OrderTemplate (Sprint 14 audit fix).
    group:                 str | None = None
    # Sprint 4 (CLI grammar authoring) — raw CLI/text-grammar source the
    # operator authored this agent with, if created via console/CLI.
    # Display/audit-only. None for UI-created or legacy agents.
    cli_source:            str | None = None
    # `legacy_template_id`/`bracket_config` field exposure removed
    # (Bracket/Template-GTT removal, T3.1, 2026-11) — `AgentInfo` no
    # longer serialises these two columns. Both columns themselves were
    # later dropped from the ORM model and the DB schema entirely
    # (T3.6, the final sub-sprint).
    # RamboQL Part 2 (2026-10) — server-evaluated GIVEN bindings, a list
    # of `{"name","expr"}` dicts for every OPERATOR-BASED GIVEN the CLI
    # compiler emitted (pure-alias bindings never reach here — see
    # Agent.given in backend/api/models.py). [] for every agent that
    # doesn't use GIVEN.
    given:                 list       = msgspec.field(default_factory=list)
    # Grammar-unification plan (2026-10) — the unconditional preamble
    # (every statement before `WHEN`, or the whole statement when there
    # is no `WHEN`). See Agent.preamble in backend/api/models.py for the
    # shape. [] for every agent with no preamble calls.
    preamble:              list       = msgspec.field(default_factory=list)
    # Grammar-unification plan, Design item 0.C (2026-10) — True only
    # when this row's `events` came from a genuine DO-level
    # `alert(...)` call, not a seed/form default channel list. See
    # Agent.has_explicit_alert in backend/api/models.py. Plain `bool`
    # default (not `| None`) — it's a real tri-state-free boolean, not
    # an "unset means unchanged" field, on this read-only response.
    has_explicit_alert:    bool       = False
    run_priority: int = 5
    # 2026-10 routing-tree activation plan (Step 1) — read-only preview
    # of the channel set `event_agents.py:_dispatch_agent` would
    # ACTUALLY send this agent's alerts to right now, resolved through
    # `alert_routing.resolve_channels()`. Populated ONLY for
    # `kind == 'event'` rows (see `_event_agent_resolved_channels`'s own
    # docstring for why a cycle/threshold agent must never resolve
    # this); [] for every other agent, including an event agent whose
    # own `events` is already explicitly non-empty (that `events` list
    # IS the resolved channel set in that case — still populated here
    # too, so the Automation page has one consistent field to read
    # regardless of whether an agent is tree-driven or pinned). Never
    # written back by any PUT/PATCH — this field does not exist on
    # `AgentCreateRequest`/`AgentUpdateRequest`, and `_agent_to_info` is
    # the ONLY place that computes it, always from the live DB row,
    # never round-tripped from a client payload.
    resolved_channels:     list       = msgspec.field(default_factory=list)
    # 2026-10 — read-only "Built-in" label source for the Automation page.
    # True only for one of the 23 code-seeded `kind='event'` agents in
    # `event_agents.SEEDED_AGENTS` (see `_is_builtin_seeded_event_agent`'s
    # own docstring for why this is NOT `is_system` — that flag is only
    # ever set for `kind='cycle'` BUILTIN_AGENTS / bracket / template rows;
    # every seeded event agent has `is_system=False` by construction).
    # Computed at serialization from slug membership, never a stored
    # column, never round-tripped from a client payload — same contract
    # as `resolved_channels` above.
    is_builtin_event:      bool       = False
    # Wave 1/W5 RBAC fix (2026-12-06) — read-only display of
    # `Agent.owner_user_id`. `None` for every builtin agent and every
    # `designated`-authored agent; the creating trader's own `User.id`
    # for a trader-authored one. Never round-tripped from a client
    # payload — there is no `owner_user_id` field on
    # `AgentCreateRequest`/`AgentUpdateRequest`; ownership is resolved
    # server-side only (see `create_agent` / `_age_check_mutation_auth`).
    owner_user_id:         int | None = None


# Run order within one evaluation pass (1 first, 9 last); not `priority`.
RunPriority = Annotated[int, msgspec.Meta(ge=1, le=9)]


class AgentCreateRequest(msgspec.Struct):
    slug: str
    name: str
    conditions: dict
    events: list
    actions: list = []
    description: str = ""
    long_name: str | None = None   # 3-part "condition - alert - action"
    scope: str = "total"
    schedule: str = "market_hours"
    cooldown_minutes: int = 30
    # HH:MM IST. Optional — when set, agent only fires once per IST
    # date inside a small window around this wall-clock time.
    fire_at_time: str | None = None
    # Lifespan accepted on create so algos spawning agents can declare
    # one-shot or bounded behaviour up front. Defaults preserve the
    # existing persistent shape.
    lifespan_type:        str        = "persistent"
    lifespan_max_fires:   int | None = None
    lifespan_expires_at:  str | None = None  # ISO datetime
    # null = inherit from execution.default_agent_trade_mode setting.
    trade_mode:           str | None = None
    # Phase 21 — debounce ("for N minutes"). 0 = fire immediately.
    debounce_minutes:     int        = 0
    # Phase 22 — tagging + quiet hours.
    tags:                 list       = msgspec.field(default_factory=list)
    blackout_windows:     list       = msgspec.field(default_factory=list)
    # 'cycle' = ordinary threshold agent (default). 'threshold' is
    # accepted as a plan-level synonym for 'cycle' and normalised on
    # the way in — see _age_normalize_kind(). 'event' = log-driven
    # agent; conditions/events/actions are validated against
    # event_agents.validate_seed_spec() instead of the threshold path.
    # 'template' (Sprint D, Agent/Bracket/Template unification phase) —
    # a reusable $ref-able condition/notify sub-tree. Never independently
    # evaluated by run_cycle()/event_agents.py (both filter on a positive
    # kind=='cycle'/kind=='event' allowlist). See template_registry.py.
    # 'bracket' removed from this Literal (Bracket/Template-GTT removal,
    # T3.1, 2026-11) — `create_agent` already refused to CREATE a
    # kind='bracket' row via this endpoint (brackets were only ever
    # created via the now-deleted `POST /api/admin/templates/`), so
    # excluding it here just moves that refusal to deserialization.
    # Pre-existing `kind='bracket'` rows (schema drop is a later
    # sub-sprint) are unaffected — `AgentInfo.kind` on the GET/list
    # response is a plain `str`, not this Literal.
    kind:                  Literal["cycle", "threshold", "event", "template"] = "cycle"
    # Alert hierarchy / noise-reduction — see Agent.tier / .topic.
    # None lets the model defaults ("medium" / "general") apply.
    tier:                   str | None = None
    topic:                  str | None = None
    # Sprint 4 (CLI grammar authoring) — raw CLI text the operator typed
    # when authoring via the CLI tab. Display/audit-only, never read by
    # run_cycle()/execute(). None when the agent was authored via the
    # existing form/JSON UI path.
    cli_source:             str | None = None
    # Sprint 7 (CLI grammar authoring, `#group=...` directive) —
    # organisational grouping, distinct from `topic` (which has a real
    # execution-time effect — see Agent.topic). Maps to the ORM
    # attribute `group_name` (`group` is a reserved SQL keyword) — see
    # Agent.group_name in backend/api/models.py. None = ungrouped.
    group:                  str | None = None
    # RamboQL Part 2 (2026-10) — server-evaluated GIVEN bindings. See
    # AgentInfo.given above for the full shape/rationale.
    given:                  list       = msgspec.field(default_factory=list)
    # Grammar-unification plan (2026-10) — see AgentInfo.preamble above.
    preamble:                list      = msgspec.field(default_factory=list)
    # Grammar-unification plan, Design item 0.C (2026-10) — see
    # AgentInfo.has_explicit_alert above. Plain `bool` default on
    # create, same as AgentInfo — a brand-new row has no prior value to
    # "leave unchanged", so there's no tri-state need here either.
    has_explicit_alert:      bool      = False
    run_priority:            RunPriority = 5


class AgentUpdateRequest(msgspec.Struct):
    name: str | None = None
    long_name: str | None = None
    description: str | None = None
    conditions: dict | None = None
    events: list | None = None
    actions: list | None = None
    scope: str | None = None
    schedule: str | None = None
    cooldown_minutes: int | None = None
    # Phase 21 — debounce update. None = unchanged; 0 = disable; >0 = set.
    debounce_minutes: int | None = None
    # Phase 22 — tagging + quiet hours; None = unchanged.
    tags: list | None = None
    blackout_windows: list | None = None
    # HH:MM IST or empty string to clear. UNSET = leave column unchanged.
    fire_at_time: str | None = None
    lifespan_type:        str | None = None
    lifespan_max_fires:   int | None = None
    lifespan_expires_at:  str | None = None
    trade_mode:           str | None = None
    # kind is accepted here ONLY so a client that always sends its full
    # form state doesn't 400 on an unknown field; changing kind on an
    # existing row is rejected (see update_agent) — kind is fixed at
    # creation, never re-pointed between 'cycle' and 'event'.
    # Widened to admit 'template' alongside create — update_agent itself
    # still rejects any attempt to actually CHANGE kind (see below); this
    # only keeps msgspec decode from rejecting a client that round-trips
    # the row's current kind value in a full-form update payload.
    # 'bracket' removed from this Literal (Bracket/Template-GTT removal,
    # T3.1, 2026-11) per explicit operator instruction — KNOWN RISK,
    # stated plainly rather than silently assumed safe: if a frontend
    # edit flow round-trips an EXISTING kind='bracket' row's `kind`
    # value in a PUT body (this struct's own comment above documents
    # that exact round-trip as the reason 'bracket' was ever added),
    # that request now 400s at decode time, before update_agent's own
    # kind-change-refusal logic ever runs. Not verified against the
    # actual frontend code (out of scope for this backend sub-sprint) —
    # flagged for the frontend removal sub-sprint (T3.3/T3.4) to check.
    kind:                  Literal["cycle", "threshold", "event", "template"] | None = None
    tier:                  str | None = None
    topic:                 str | None = None
    # Sprint 4 (CLI grammar authoring) — None means unchanged, same
    # convention as every other optional field in this struct.
    cli_source:            str | None = None
    # Sprint 7 (CLI grammar authoring, `#group=...`) — None means
    # unchanged, same convention. Maps to ORM attribute `group_name`.
    group:                 str | None = None
    # RamboQL Part 2 (2026-10) — server-evaluated GIVEN bindings. None =
    # unchanged, same convention as every other optional field here.
    given:                 list | None = None
    # Grammar-unification plan (2026-10) — None = unchanged, same
    # convention. See AgentInfo.preamble above.
    preamble:              list | None = None
    # Grammar-unification plan, Design item 0.C (2026-10) — `bool | None`,
    # None = unchanged (the tri-state convention every other optional
    # field here uses), NOT a plain `bool` default — a PUT that omits
    # this field must never silently reset an already-True flag back to
    # False. See AgentInfo.has_explicit_alert above.
    has_explicit_alert:    bool | None = None
    # None = unchanged (keeps the stored value).
    run_priority:          RunPriority | None = None


class AgentEventInfo(msgspec.Struct):
    id: int
    agent_id: int
    event_type: str
    trigger_condition: str | None
    detail: str | None
    timestamp: str
    sim_mode: bool


class InterpretRequest(msgspec.Struct):
    command: str


class InterpretResponse(msgspec.Struct):
    output: str
    # 2026-09-27 audit fix: this field was missing despite the struct
    # being constructed with `success=False` at half a dozen call sites
    # throughout this file (e.g. the "agent not found" paths in
    # _cmd_status/_cmd_events/_cmd_config) — every one of those would
    # have raised `TypeError: Unexpected keyword argument 'success'` at
    # runtime, discovered while adding test coverage for a different fix.
    success: bool = True


class RendererInfo(msgspec.Struct):
    key: str
    label: str
    description: str


# Legacy field/operator metadata (CONDITION_FIELDS, CONDITION_OPERATORS,
# ACTION_TYPES, EVENT_CHANNELS) is retired. The frontend now reads the full
# grammar from GET /api/admin/grammar/tokens — metrics, scopes, operators,
# channels, templates, and actions are all catalogued in `grammar_tokens`
# and extensible at runtime. See backend/api/algo/grammar_registry.py.
