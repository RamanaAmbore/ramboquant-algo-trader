"""
Agent CRUD API + terminal interpreter.

GET  /api/agents/               — list all agents
GET  /api/agents/{slug}         — single agent detail
POST /api/agents/               — create new agent
PUT  /api/agents/{slug}         — update agent config
PUT  /api/agents/{slug}/activate   — activate
PUT  /api/agents/{slug}/deactivate — deactivate
DELETE /api/agents/{slug}       — delete (non-system only)
GET  /api/agents/{slug}/events  — event history
POST /api/agents/interpret      — terminal command parser
"""

import json
import re
from datetime import datetime, timezone
from typing import Literal

import msgspec
from litestar import Controller, Request, delete, get, post, put
from litestar.exceptions import HTTPException
from backend.api.helpers.http_errors import internal_http_error
from sqlalchemy import select

from backend.api.rbac import (
    cap_guard, cap_guard_any, has_cap, normalise_role,
    require_any_capability, require_capability, resolve_role_from_connection,
)
from backend.api.database import async_session
from backend.api.models import Agent, AgentEvent, User
from backend.api.routes.alerts import VALID_ALERT_MODES, agent_event_mode_filter_expr
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)
from backend.api.routes.agents_fire_at import fire_at_extra
# Extracted helpers — re-exported so every name still resolves from this module.
from backend.api.routes.agents_schemas import (  # noqa: F401
    AgentCreateRequest,
    AgentEventInfo,
    AgentInfo,
    AgentUpdateRequest,
    InterpretRequest,
    InterpretResponse,
    RendererInfo,
    _LIFESPAN_TYPES,
    _parse_iso_dt,
)
from backend.api.routes.agents_validation import (  # noqa: F401
    _AI_PROMPT_PREFIX,
    _AI_WHY_PREFIX,
    _VALID_KINDS_INPUT,
    _VALID_TRADE_MODES,
    _age_apply_kv_to_conditions,
    _age_build_ai_agent_row,
    _age_coerce_val,
    _age_given_names,
    _age_normalize_kind,
    _age_reject_stray_notify_key,
    _age_resolve_trade_mode,
    _age_validate_action_entries,
    _age_validate_event_spec,
    _age_validate_preamble_entries,
    _age_validate_template_shape,
    _age_validate_threshold_conditions,
    _compose_ai_description,
    _normalize_fire_at,
)
from backend.api.routes.agents_dry_run import (  # noqa: F401
    _build_dry_run_response,
    _check_debounce_gate,
    _check_dry_run_gates,
    _dry_run_bound_label_values,
    _dry_run_context,
    _flatten_dry_run_matches,
)
from backend.api.routes.agents_info import (  # noqa: F401
    _age_is_builtin_agent,
    _age_lifespan_expires_at_iso,
    _agent_to_info,
    _event_agent_resolved_channels,
    _is_builtin_seeded_event_agent,
)
from backend.api.routes.agents_ai_refine import (  # noqa: F401
    _AI_REFINE_ACTION_INTENT_KEYWORDS,
    _AI_REFINE_CHANNEL_INTENT_KEYWORDS,
    _AI_REFINE_SUPPRESSED_WARNING_PREFIX,
    _AI_REFINE_TRADE_MODE_INTENT_PATTERNS,
    _AI_REFINE_WRITABLE_FIELDS,
    _ai_refine_actions_safe_to_write,
    _ai_refine_filtered_warnings,
    _ai_refine_is_tree_driven,
    _ai_refine_lifespan_safe_to_write,
    _ai_refine_mentions_action_intent,
    _ai_refine_mentions_channel_intent,
    _ai_refine_mentions_trade_mode_intent,
    _ai_refine_prompt_context,
    _ai_refine_writable_fields,
)







async def _age_resolve_actor_user_id(session, request: Request) -> int | None:
    """Resolve the calling user's `User.id` from the JWT `sub` claim
    stamped on `request.state.token_payload`. Returns `None` for an
    anonymous/demo caller (no payload) or a `sub` that no longer
    resolves to a real `User` row. Mirrors
    `strategies.py:_strat_check_update_auth`'s identical lookup —
    reused by pattern, not by import, since that function is private to
    its own module and this one needs to run inside an ALREADY-OPEN
    session (the caller's own `async with async_session()` block, same
    transaction as the mutation it's gating)."""
    payload = getattr(request.state, "token_payload", None) or {}
    username = str(payload.get("sub") or "").strip()
    if not username:
        return None
    return (await session.execute(
        select(User.id).where(User.username == username)
    )).scalar_one_or_none()


async def _age_check_mutation_auth(
    session, request: Request, agent: Agent, *, allow_disable_any: bool = False,
) -> None:
    """Ownership + capability gate for a single agent mutation — the
    Wave 1/W5 RBAC fix (2026-12-06). Call this AFTER fetching `agent`
    and BEFORE mutating it, inside the same session/transaction, from
    every one of `update_agent` / `activate_agent` / `deactivate_agent`
    / `delete_agent` (REST) and their MCP equivalents
    (`lab.py:_res_flip_agent_status_db` / `_res_apply_agent_update_db`).

    Raises `HTTPException(403)` (matching this codebase's existing
    ownership-refusal convention — see `strategies.py:
    _strat_check_update_auth`) when the caller is not authorized.

    Resolution order:
      1. `designated` bypasses every check below — full matrix access,
         same as every other `manage_own_agents`-gated route.
      2. `allow_disable_any=True` (deactivate_agent ONLY) additionally
         bypasses every check below for a caller holding
         `disable_any_agent` (today: `risk`, in addition to
         `designated` already covered by step 1) — Part 2 of the Wave
         1/W5 fix. This is the ONE path that lets `risk` touch an agent
         it doesn't own, or a built-in one, and it is intentionally
         narrower than step 1: it is never consulted for update/
         activate/delete, only for deactivate.
      3. A built-in agent (`_age_is_builtin_agent`) refuses EVERY
         remaining caller (i.e. every plain `trader`) — regardless of
         `owner_user_id`. A builtin should never carry a non-NULL
         owner in the first place, but this check does not depend on
         that staying true.
      4. Any other, non-`trader` caller that reaches this point is
         refused outright — defensive: today the only roles that can
         even reach this function are `designated`/`trader` (via
         `manage_own_agents`) or, for deactivate, additionally `risk`
         (via `disable_any_agent`, already handled by step 2) — but a
         future cap-matrix edit must not silently fall through to the
         ownership check below for some OTHER role that was never meant
         to have agent-mutation rights at all.
      5. A `trader` may act only on an agent whose `owner_user_id`
         equals their own resolved `User.id`. An unowned (`NULL`) row
         is refused — the same outcome as a row owned by a DIFFERENT
         trader. See `Agent.owner_user_id`'s own model-column comment
         and `database.py:_migrate_agents_owner_user_id`'s docstring
         for why NULL was deliberately chosen to mean "not this
         trader's", not "any trader's".
    """
    role = normalise_role(resolve_role_from_connection(request))
    if role == "designated":
        return
    if allow_disable_any and has_cap(role, "disable_any_agent"):
        return
    if _age_is_builtin_agent(agent):
        raise HTTPException(
            status_code=403,
            detail="Cannot modify a built-in agent. Ask a designated "
                   "partner, or use risk's deactivate-any capability.",
        )
    if role != "trader":
        raise HTTPException(status_code=403, detail="Not authorized to modify this agent.")
    actor_id = await _age_resolve_actor_user_id(session, request)
    if actor_id is None or getattr(agent, "owner_user_id", None) != actor_id:
        raise HTTPException(
            status_code=403,
            detail="You can only modify agents you own. Ask a designated "
                   "partner to reassign ownership, or use an agent you own.",
        )


# ─────────────────────────────────────────────────────────────────────────
# `agent ai refine` channel-fork guard (2026-10 routing-tree activation
# plan, Step 2 / council risk 2). `_cmd_ai_refine` genuinely writes
# `setattr(row, fld, new[fld])` for any field the LLM's response diffs
# from the stored row — `events` included. For a tree-driven event agent
# (kind='event', events currently empty — its channels come from
# alert_routing.py's resolver, not a stored literal), an unrelated
# refine instruction could have the LLM "helpfully" populate a channel
# list, silently and permanently forking that agent off the routing
# tree with no `seed_spec_hash`/`modified_skip` protection catching it
# (that protection only guards `seed_event_agents()`'s own write path,
# not this one).
#
# `trade_mode` safety guard (follow-up fix, same session). `_clamp_safety`
# (agent_ai.py) unconditionally forces `draft["trade_mode"] = "paper"` on
# every `draft_agent_from_prompt()` call — correct for the CREATE path (a
# fresh AI draft should land conservatively in paper), but `_cmd_ai_refine`
# reuses the same `draft_agent_from_prompt()` call to refine an EXISTING
# agent. Without a guard, ANY refine instruction — even one unrelated to
# trade mode — would silently flip an already-live `kind='cycle'` trading
# agent back to paper via the diff-apply loop below. `trade_mode` is
# therefore excluded from `_AI_REFINE_WRITABLE_FIELDS` unconditionally
# (unlike `events`, which is only conditionally excluded for tree-driven
# agents) — a refine must never change it, full stop. The operator's own
# dedicated P/L chip on /agents is the only way to flip trade mode.
# ─────────────────────────────────────────────────────────────────────────


async def _cmd_fire_mode_label(agent, ctx: dict) -> str:
    """Sprint 6 (OD-2) — the real `_resolve_mode()` outcome for a Test
    Fire, rendered as `_cmd_fire`'s own output label. Reads the REAL
    resolved mode (never a hardcoded string), so the message is
    accurate on both branches:
      - dev: `_resolve_mode()`'s dev branch returns `"paper"` when
        `force_paper` is set (Test Fire always does), otherwise
        `"shadow"` when `execution.shadow_mode` is on, otherwise
        `"paper"`. So a Test Fire reports "(paper)" on dev, and a normal
        fire reports the active dev session's own mode.
      - prod: `ctx["force_paper"]` (set by `_cmd_fire` itself, always
        `True`) is now an explicit reason `_resolve_mode()` maps to
        `"halt"` (OD-2) — never the old `"paper"`, which no longer
        exists as a prod outcome after Sprint 6. This is the one place
        that distinction needs to reach the operator.

    `"place_order"` stands in for whichever broker action type this
    fire actually has — `_resolve_mode`'s dev/prod branch doesn't vary
    by the specific action, only by whether it's a `BROKER_ACTIONS`
    member at all. An agent with no broker actions at all still gets a
    meaningful label this way (what WOULD have happened had it tried
    one), strictly more informative than the pre-Sprint-6 hardcoded
    `"(paper)"` string that reported the same text regardless of mode.
    """
    from backend.api.algo.actions import _resolve_mode
    from backend.shared.helpers.utils import is_prod_branch

    resolve_ctx = dict(ctx)
    if is_prod_branch():
        from backend.shared.helpers.settings import get_bool_fresh
        resolve_ctx["halt_live_trading"] = await get_bool_fresh(
            "execution.halt_live_trading", False,
        )
    resolved = _resolve_mode("place_order", agent, resolve_ctx)
    if resolved == "halt":
        return "halt — Test Fire executes on dev only"
    return resolved



def _extract_ai_prompt(raw: str, prefix_pattern: str) -> str:
    """Strip the fixed command prefix (case-insensitive) and any
    surrounding matched quotes from a natural-language `agent ai …`
    payload. Returns "" when the prompt is empty after cleanup so the
    caller can render a usage hint.

    Args:
      raw: the full trimmed command line, e.g. `'agent ai create "hedge"'`
      prefix_pattern: raw regex string for the prefix to strip. Must
        include trailing `\\s+` — the caller controls whether the slug
        is part of the prefix (refine) or not (create).
    """
    m = re.match(prefix_pattern, raw, re.IGNORECASE)
    prompt = raw[m.end():].strip() if m else ""
    if len(prompt) >= 2 and (
        (prompt[0] == '"' and prompt[-1] == '"') or
        (prompt[0] == "'" and prompt[-1] == "'")
    ):
        prompt = prompt[1:-1].strip()
    return prompt



class AgentController(Controller):
    # Controller-level guard sets the BASE access: anonymous demo
    # can READ everything on this controller (every route inherits
    # `view_agents_catalog`). Per-route overrides tighten to
    # `manage_own_agents` for mutating endpoints (POST / PUT /
    # DELETE), which demo + observer don't hold. cap_guard() chains
    # through auth_or_demo_guard internally for demo-eligible caps,
    # so the legacy demo-state plumbing still works.
    path = "/api/agents"
    guards = [cap_guard("view_agents_catalog")]

    @get("/")
    async def list_agents(self) -> list[AgentInfo]:
        async with async_session() as session:
            result = await session.execute(select(Agent).order_by(Agent.id))
            agents = result.scalars().all()
        return [_agent_to_info(a) for a in agents]

    @post("/validate-condition", guards=[cap_guard("manage_own_agents")])
    async def validate_condition(self, data: dict) -> dict:
        """
        Dry-check a condition tree against the live Grammar Registry.

        Request body: the condition tree JSON that will be saved into
        Agent.conditions. Response: { ok, errors, grammar }. `grammar`
        is always "v2" since the legacy evaluator has been retired;
        structurally invalid trees report a single top-level error.
        """
        from backend.api.algo.agent_evaluator import validate as v2_validate
        from backend.api.algo.agent_engine import is_grammar_tree

        cond = data or {}
        if not is_grammar_tree(cond):
            return {
                "ok": False,
                "errors": ["condition tree must be a grammar node: "
                           "a metric/scope leaf, an all/any/not composite, "
                           "or a {$ref: <fragment>} reference"],
                "grammar": "v2",
            }
        errors = v2_validate(cond)
        return {"ok": not errors, "errors": errors, "grammar": "v2"}

    @post("/help", guards=[cap_guard("manage_own_agents")])
    async def help_lookup_route(self, data: dict) -> dict:
        """
        Item 4 (grammar-unification plan) — thin HTTP wrapper for the
        `help` DSL action's own resolver, `help_lookup` (`actions.py`),
        the SAME function `_NOOP_ACTION_HANDLERS["help"]` dispatches a
        real `help(<name>)` agent-action call through — no parallel
        implementation. Read-only catalog introspection: `help_lookup`
        never reads its `ctx` argument at all (confirmed by inspection),
        so this route passes `None` rather than building a real
        agent-engine context, which this lookup has no use for.

        Request body: `{"name": "<token name>"}`. Response: whatever
        `help_lookup` returns — `{action, status, name, matches}`, where
        `matches` is a list of `{grammar_kind, token_kind, token,
        description, signature, docstring}` (one entry per catalog row
        sharing that name — a name can be reused across `token_kind`s).
        Console's own submit path renders this inline rather than only
        logging it, since an operator typing `help pnl` wants to SEE the
        answer immediately.
        """
        from backend.api.algo.actions import help_lookup

        name = str((data or {}).get("name") or "")
        return await help_lookup(None, {"name": name})

    @get("/renderers")
    async def list_renderers(self) -> list[RendererInfo]:
        """Every renderer key an event agent's `actions: [{"type": "render",
        "render": <key>}]` can name — lets the frontend's renderer picker
        read the live catalogue from event_agents.RENDERS instead of
        hardcoding it. `label` is derived from the key; `description` is
        the renderer function's own one-line docstring (empty when none).

        Static path — registered ahead of `/{slug:str}` below so a GET
        here resolves to this handler, not a "slug=renderers" agent lookup
        (Litestar's router prefers literal segments over path params
        regardless of declaration order, but this placement keeps the
        source readable in router-match order too).
        """
        from backend.api.algo.event_agents import RENDERS
        out = []
        for key in sorted(RENDERS):
            fn = RENDERS[key]
            doc = (fn.__doc__ or "").strip()
            description = doc.splitlines()[0].strip() if doc else ""
            out.append(RendererInfo(
                key=key,
                label=key.replace("_", " ").title(),
                description=description,
            ))
        return out

    @get("/{slug:str}")
    async def get_agent(self, slug: str) -> AgentInfo:
        async with async_session() as session:
            result = await session.execute(select(Agent).where(Agent.slug == slug))
            agent = result.scalar_one_or_none()
        if not agent:
            raise HTTPException(status_code=404, detail=f"Agent '{slug}' not found")
        return _agent_to_info(agent)

    @post("/", guards=[cap_guard("manage_own_agents")])
    async def create_agent(self, data: AgentCreateRequest, request: Request) -> dict:
        async with async_session() as session:
            # Wave 1/W5 RBAC fix (2026-12-06) — a `trader`-created agent
            # is owned by that trader going forward, so the ownership
            # gate on update/activate/deactivate/delete has something
            # real to check. A `designated`-created agent is left
            # unowned (`None`) — `designated` already bypasses the
            # ownership gate entirely, so stamping an owner here would
            # be meaningless and could only ever confuse a later
            # ownership decision.
            owner_role = normalise_role(resolve_role_from_connection(request))
            owner_user_id = (
                await _age_resolve_actor_user_id(session, request)
                if owner_role == "trader" else None
            )
            existing = await session.execute(select(Agent).where(Agent.slug == data.slug))
            if existing.scalar_one_or_none():
                raise HTTPException(status_code=409, detail=f"Agent '{data.slug}' already exists")
            lifespan_type = (data.lifespan_type or "persistent").lower()
            if lifespan_type not in _LIFESPAN_TYPES:
                raise HTTPException(status_code=400,
                    detail=f"lifespan_type must be one of {sorted(_LIFESPAN_TYPES)}")
            kind = _age_normalize_kind(data.kind)
            # The "bracket" create-time refusal block was removed
            # (Bracket/Template-GTT removal, T3.1, 2026-11) — it is now
            # unreachable: `_age_normalize_kind` already raises 400 for
            # any `kind` not in `_VALID_KINDS_INPUT`, which no longer
            # contains "bracket".
            if kind == "event":
                _age_validate_event_spec(data.slug, data.conditions, data.events, data.actions)
            elif kind == "template":
                _age_validate_template_shape(data.conditions, data.events,
                                               is_create=True, slug=data.slug)
            else:
                _age_validate_action_entries(data.actions)
            # 2026-11-08 audit fix (item 9) — `preamble` is kind-agnostic
            # (any agent kind can carry a preamble), so this runs
            # unconditionally, outside the kind-specific branch above.
            _age_validate_preamble_entries(data.preamble)
            _age_validate_threshold_conditions(data.conditions, data.given)
            tm = _age_resolve_trade_mode(data.trade_mode)
            agent = Agent(
                slug=data.slug, name=data.name,
                long_name=getattr(data, "long_name", None),
                description=data.description,
                conditions=data.conditions, events=data.events, actions=data.actions,
                scope=data.scope, schedule=data.schedule,
                cooldown_minutes=data.cooldown_minutes, status="inactive",
                fire_at_time=_normalize_fire_at(data.fire_at_time),
                lifespan_type=lifespan_type,
                lifespan_max_fires=data.lifespan_max_fires,
                lifespan_expires_at=_parse_iso_dt(data.lifespan_expires_at),
                trade_mode=tm,
                debounce_minutes=max(0, int(data.debounce_minutes or 0)),
                tags=list(data.tags or []),
                blackout_windows=list(data.blackout_windows or []),
                kind=kind, run_priority=data.run_priority,
                tier=(data.tier or "medium"),
                topic=(data.topic or "general"),
                cli_source=data.cli_source,
                group_name=data.group,
                given=list(data.given or []),
                preamble=list(data.preamble or []),
                has_explicit_alert=bool(data.has_explicit_alert),
                owner_user_id=owner_user_id,
            )
            session.add(agent)
            await session.commit()
        if kind == "event":
            # Force the event-dispatch cache to see this row immediately —
            # it's cached for 60s (event_agents._CACHE_S) so without this
            # a freshly-created+activated event agent could sit dark for
            # up to a minute after this request returns.
            from backend.api.algo import event_agents as _ea
            _ea._cache["at"] = float("-inf")
        elif kind == "template":
            # Make a freshly-created template immediately $ref-resolvable
            # — TemplateRegistry's in-memory cache is otherwise only
            # rebuilt on app startup or an explicit /fragments mutation.
            from backend.api.algo.template_registry import REGISTRY as _tmpl_registry
            await _tmpl_registry.reload()
        logger.info(f"Agent created: {data.slug} [lifespan={lifespan_type}] [kind={kind}]")
        return {"detail": f"Agent '{data.slug}' created", **fire_at_extra(data.fire_at_time)}

    def _age_apply_lifespan_fields(self, agent, data: 'AgentUpdateRequest') -> None:
        """Apply lifespan_type, lifespan_max_fires, lifespan_expires_at updates.

        Extracted from update_agent to reduce CC there."""
        new_lt = (data.lifespan_type or '').lower() if data.lifespan_type else None
        if new_lt is not None and new_lt != 'n_fires':
            agent.lifespan_max_fires = data.lifespan_max_fires
        elif data.lifespan_max_fires is not None:
            agent.lifespan_max_fires = data.lifespan_max_fires
        if data.lifespan_type is not None:
            lt = data.lifespan_type.lower()
            if lt not in _LIFESPAN_TYPES:
                raise HTTPException(status_code=400,
                    detail=f"lifespan_type must be one of {sorted(_LIFESPAN_TYPES)}")
            agent.lifespan_type = lt
        if data.lifespan_expires_at is not None:
            agent.lifespan_expires_at = _parse_iso_dt(data.lifespan_expires_at)

    def _age_guard_update_kind_and_content(self, agent, data: 'AgentUpdateRequest') -> None:
        """Pre-mutation guards for update_agent — extracted to keep that
        handler's own cyclomatic complexity under the project's radon
        gate. Raises HTTPException; never mutates `agent`."""
        # kind is fixed at creation — reject any attempt to re-point an
        # existing row between 'cycle' and 'event'. Simplest safe rule:
        # the two kinds have completely different dispatch pipelines
        # (agent_engine.run_cycle vs event_agents.dispatch_rows) and
        # different column semantics (schedule/cooldown/trade_mode are
        # meaningless for 'event' rows), so silently flipping kind
        # mid-life would be a correctness landmine, not a convenience.
        if data.kind is not None:
            requested = _age_normalize_kind(data.kind)
            if requested != agent.kind:
                raise HTTPException(status_code=400,
                    detail="kind cannot be changed after creation "
                           f"(agent is {agent.kind!r})")
        # System templates (Sprint D2) — body + description are
        # code-owned, same guard the retired agent_templates.py CRUD
        # route's PATCH enforced for `is_system` fragments. Status
        # (activate/deactivate) still works — that's a separate
        # endpoint, untouched here.
        if agent.kind == "template" and agent.is_system:
            if data.conditions is not None or data.events is not None \
                    or data.description is not None:
                raise HTTPException(status_code=400,
                    detail="System templates can only toggle status "
                           "(activate/deactivate); body + description "
                           "are owned by code seeds.")
        # The `kind == "bracket"` update-time read-only guard was removed
        # (Bracket/Template-GTT removal, T3.1, 2026-11) — it protected a
        # bracket row's mirror sync (`bracket_registry.mirror_bracket_
        # upsert`), which no longer runs, and its error message pointed
        # at the now-deleted `PATCH /api/admin/templates/{id}` route.
        # Existing `kind='bracket'` rows (schema drop is a later
        # sub-sprint) can now have their display fields edited through
        # this endpoint like any other agent — harmless, since
        # `kind='bracket'` rows are still excluded from `run_cycle()`'s
        # evaluation (the `Agent.kind != "bracket"` filter in
        # `agent_engine.py` is unchanged).

    @put("/{slug:str}", guards=[cap_guard("manage_own_agents")])
    async def update_agent(self, slug: str, data: AgentUpdateRequest, request: Request) -> dict:
        async with async_session() as session:
            result = await session.execute(select(Agent).where(Agent.slug == slug))
            agent = result.scalar_one_or_none()
            if not agent:
                raise HTTPException(status_code=404, detail=f"Agent '{slug}' not found")
            # Wave 1/W5 RBAC fix (2026-12-06) — ownership gate, BEFORE
            # any field is touched. See `_age_check_mutation_auth`'s own
            # docstring.
            await _age_check_mutation_auth(session, request, agent)
            self._age_guard_update_kind_and_content(agent, data)
            for field in ('name', 'long_name', 'description', 'conditions',
                          'events', 'actions', 'scope', 'schedule',
                          'cooldown_minutes', 'debounce_minutes',
                          'tags', 'blackout_windows', 'tier', 'topic',
                          'cli_source', 'given', 'preamble', 'has_explicit_alert', 'run_priority'):
                val = getattr(data, field, None)
                if val is not None:
                    setattr(agent, field, val)
                    # Audit finding #8 (2026-11-24): a builtin's
                    # additive events-channel sync (agent_engine.py
                    # _ae_sync_existing_builtin) must stop touching
                    # this row's events once an operator has explicitly
                    # edited them — otherwise a deliberately-removed
                    # channel (e.g. ntfy) silently comes back on the
                    # next restart.
                    if field == 'events':
                        agent.events_operator_edited = True
            # group maps to the ORM attribute `group_name` (`group` is a
            # reserved SQL keyword) — can't live in the setattr loop above
            # since the request field name and the ORM attribute name
            # differ. Absent = unchanged; null clears it (#201), unlike
            # the other optional fields here.
            if data.group is not msgspec.UNSET:
                agent.group_name = data.group
            if data.fire_at_time is not None:
                agent.fire_at_time = _normalize_fire_at(data.fire_at_time)
            if data.trade_mode is not None:
                tm = data.trade_mode.lower()
                if tm not in _VALID_TRADE_MODES:
                    raise HTTPException(status_code=400,
                        detail=f"trade_mode must be one of {sorted(_VALID_TRADE_MODES)}")
                agent.trade_mode = tm
            self._age_apply_lifespan_fields(agent, data)
            # Re-validate the MERGED spec for event agents — by this point
            # agent.conditions/events/actions already reflect the merge
            # (unchanged fields kept their prior value via the `val is not
            # None` guard above; changed fields were just overwritten), so
            # validating straight off `agent` here covers a save that only
            # touches e.g. `actions` while leaving a previously-valid
            # `conditions`/`events` alone.
            if agent.kind == "event":
                _age_validate_event_spec(agent.slug, agent.conditions,
                                          agent.events, agent.actions)
            elif agent.kind == "template":
                _age_validate_template_shape(agent.conditions, agent.events,
                                               is_create=False)
            else:
                _age_validate_action_entries(agent.actions)
            # 2026-11-08 audit fix (item 9) — kind-agnostic, same as the
            # create-path call above. `getattr(..., None)` mirrors the
            # `given` access on the next line — a test double / older
            # in-memory row may not carry this attribute at all.
            _age_validate_preamble_entries(getattr(agent, "preamble", None))
            _age_validate_threshold_conditions(agent.conditions, getattr(agent, "given", None))
            await session.commit()
        if agent.kind == "event":
            from backend.api.algo import event_agents as _ea
            _ea._cache["at"] = float("-inf")
        elif agent.kind == "template":
            # Make an edited template's new body immediately $ref-resolvable.
            from backend.api.algo.template_registry import REGISTRY as _tmpl_registry
            await _tmpl_registry.reload()
        logger.info(f"Agent updated: {slug}")
        return {"detail": f"Agent '{slug}' updated", **fire_at_extra(data.fire_at_time)}

    async def _age_set_status(
        self, slug: str, status: str, request: Request,
        *, allow_disable_any: bool = False,
    ) -> dict:
        """Shared body for activate/deactivate — extracted so `/interpret`
        can call the plain function directly instead of invoking the
        `@put`-decorated route handler as if it were one (2026-09-27 audit
        fix: `await self.activate_agent(slug)` from `/interpret` doesn't
        call the underlying async function at all — Litestar wraps a
        decorated method into a route-handler descriptor, and awaiting
        THAT object raises `TypeError: 'put' object can't be awaited`,
        so activate/deactivate via the terminal always threw).

        `allow_disable_any` (Wave 1/W5 Part 2, 2026-12-06) — set True
        ONLY by the deactivate path (REST `deactivate_agent` and
        `/interpret agent deactivate`), never by activate. Threaded into
        `_age_check_mutation_auth`, which is what actually lets `risk`
        deactivate an agent it doesn't own."""
        async with async_session() as session:
            result = await session.execute(select(Agent).where(Agent.slug == slug))
            agent = result.scalar_one_or_none()
            if not agent:
                raise HTTPException(status_code=404, detail=f"Agent '{slug}' not found")
            # Wave 1/W5 RBAC fix (2026-12-06) — ownership (or, for
            # deactivate, `disable_any_agent`) gate, BEFORE any field is
            # touched.
            await _age_check_mutation_auth(
                session, request, agent, allow_disable_any=allow_disable_any,
            )
            # Grammar-unification plan (2026-10) — a genuine
            # inactive/paused -> active transition re-arms this agent's
            # once-per-activation preamble entries (order/close_position/
            # cancel_order/bracket/...) by resetting `preamble_fired_at`
            # to NULL, so agent_engine._cycle_claim_preamble_activation()
            # fires them again on the next poll cycle. Re-clicking
            # activate on an ALREADY-active agent (status already
            # "active") must NOT reset this — that would re-fire a real
            # broker order every time an operator happens to hit
            # Activate on a row that's already running. The internal
            # cooldown->active flip (_cycle_persist_untriggered_state)
            # never calls this function at all, so it can't trigger this
            # reset either — only the real operator-facing activate
            # route (and /interpret, which shares this body) can.
            # "status != active" alone is WRONG here — "cooldown" is a
            # live, actively-polled state (`_cycle_load_agents` selects
            # `status.in_(["active", "cooldown"])`), so clicking Activate
            # on a cooldown agent must not re-arm the one-shot either;
            # only a genuine inactive/paused -> active transition does.
            if status == "active" and agent.status not in ("active", "cooldown"):
                agent.preamble_fired_at = None
                # Same real-activation transition also re-arms the
                # alert/log cooldown clock (Design item 2) — a fresh
                # activation should alert immediately, not inherit a
                # stale cooldown timestamp from a PRIOR activation's
                # last preamble alert.
                agent.preamble_alert_last_fired_at = None
            agent.status = status
            await session.commit()
        return {"detail": f"Agent '{slug}' {'activated' if status == 'active' else 'deactivated'}"}

    @put("/{slug:str}/activate", status_code=200, guards=[cap_guard("manage_own_agents")])
    async def activate_agent(self, slug: str, request: Request) -> dict:
        return await self._age_set_status(slug, "active", request)

    # Wave 1/W5 RBAC fix, Part 2 (2026-12-06) — `cap_guard_any` (OR
    # semantics), not `cap_guard`: this route must admit a caller
    # holding EITHER `manage_own_agents` (designated/trader — the
    # existing own-agent path, now ownership-checked inside
    # `_age_set_status`) OR `disable_any_agent` (risk/designated — the
    # new "kill ANY agent" path). `risk` holds only the latter, so a
    # plain `cap_guard("manage_own_agents")` would 403 it before this
    # handler ever ran.
    @put("/{slug:str}/deactivate", status_code=200,
         guards=[cap_guard_any("manage_own_agents", "disable_any_agent")])
    async def deactivate_agent(self, slug: str, request: Request) -> dict:
        return await self._age_set_status(slug, "inactive", request, allow_disable_any=True)

    @delete("/{slug:str}", status_code=200, guards=[cap_guard("manage_own_agents")])
    async def delete_agent(self, slug: str, request: Request) -> dict:
        async with async_session() as session:
            result = await session.execute(select(Agent).where(Agent.slug == slug))
            agent = result.scalar_one_or_none()
            if not agent:
                raise HTTPException(status_code=404, detail=f"Agent '{slug}' not found")
            # Wave 1/W5 RBAC fix (2026-12-06) — ownership gate for a
            # `trader` (and, via `_age_is_builtin_agent`, a built-in
            # refusal that also covers a `trader` here). Runs BEFORE the
            # pre-existing unconditional builtin-delete block below,
            # which stays unconditional ON PURPOSE: nobody — not even
            # `designated` — may ever delete a built-in agent. That is a
            # stronger, orthogonal rule to ownership and must not be
            # weakened by this fix.
            await _age_check_mutation_auth(session, request, agent)
            if agent.is_system or _is_builtin_seeded_event_agent(agent):
                raise HTTPException(status_code=403, detail="Cannot delete system agent")
            deleted_kind = agent.kind
            await session.delete(agent)
            await session.commit()
        if deleted_kind == "template":
            from backend.api.algo.template_registry import REGISTRY as _tmpl_registry
            await _tmpl_registry.reload()
        return {"detail": f"Agent '{slug}' deleted"}

    @get("/{slug:str}/dry-run", guards=[cap_guard("manage_own_agents")])
    async def dry_run(self, slug: str) -> dict:
        """Phase 22 — evaluate this agent's condition tree against the
        CURRENT live market state. Returns what would fire WITHOUT
        firing — no audit row, no Telegram ping, no action execution.

        Use before activating an agent to answer "if I flip this on
        right now, would it immediately fire?". Closes the gap
        between the simulator (synthetic data) and activate (live
        data with no preview).

        Industry analogue: Datadog 'Test Notifications', Grafana
        'Preview Alerts'. Universal in production alerting platforms.

        Returns:
            {
              "agent_slug": str,
              "matches": list[dict],   # per-leaf match objects
              "would_fire": bool,      # matches non-empty + no schedule/cooldown block
              "blocked_by": str | None,  # 'schedule' | 'cooldown' | 'fire_at_time' | 'blackout' | 'debounce' | None
              "evaluated_at": ISO timestamp,
            }
        """
        from datetime import datetime, timezone
        from backend.api.algo.agent_engine import (
            _build_context, _in_blackout_window, _fire_at_window_active,
        )
        from backend.api.algo.agent_evaluator import (
            evaluate as v2_evaluate, Context,
        )

        async with async_session() as session:
            result = await session.execute(select(Agent).where(Agent.slug == slug))
            agent = result.scalar_one_or_none()
        if not agent:
            raise HTTPException(status_code=404, detail=f"Agent '{slug}' not found")

        now = datetime.now(timezone.utc)
        try:
            ctx = await _dry_run_context(now)
        except HTTPException:
            raise
        except Exception as e:
            logger.exception("dry-run: _dry_run_context raised")
            raise internal_http_error(e, status_code=502, detail="Could not build live context", context="agents.dry-run")

        # Belt-and-suspenders: log the actual traceback for any unexpected
        # error in the gates/eval/response-builder below. Litestar's default
        # 500 handler swallows tracebacks silently.
        try:
            return _build_dry_run_response(agent, slug, ctx, now)
        except HTTPException:
            raise
        except Exception as e:
            logger.exception(f"dry-run [{slug}]: response build raised — {e!r}")
            raise internal_http_error(e, detail="dry-run failed", context="agents.dry-run")

    # The actual gate / eval / response build logic lives in
    # _build_dry_run_response() at module scope so it's easily
    # try/except-able and re-usable from tests.

    @get("/{slug:str}/events")
    async def get_events(self, slug: str, n: int = 50) -> list[AgentEventInfo]:
        async with async_session() as session:
            agent_result = await session.execute(select(Agent).where(Agent.slug == slug))
            agent = agent_result.scalar_one_or_none()
            if not agent:
                raise HTTPException(status_code=404, detail=f"Agent '{slug}' not found")
            result = await session.execute(
                select(AgentEvent)
                .where(AgentEvent.agent_id == agent.id)
                .order_by(AgentEvent.id.desc())
                .limit(n)
            )
            events = result.scalars().all()
        return [
            AgentEventInfo(
                id=e.id, agent_id=e.agent_id, event_type=e.event_type,
                trigger_condition=e.trigger_condition, detail=e.detail,
                timestamp=e.timestamp.isoformat() if e.timestamp else "",
                sim_mode=bool(e.sim_mode),
            )
            for e in events
        ]

    @get("/events/recent")
    async def get_recent_events(self, n: int = 100, mode: str = "live") -> list[AgentEventInfo]:
        """
        Recent agent events across every agent.

        `mode` (2026-12-05, Sprint 18, D5 — widened from the original
        live/sim/all vocabulary) filters by the resolved `AgentEvent.mode`
        column (falling back to `sim_mode` for a pre-Sprint-18 NULL row —
        see `routes/alerts.py:agent_event_mode_filter_expr()`, the exact
        same expression `alert_history()` uses, so the two endpoints can
        never disagree on how a NULL row resolves):
          - "live" (default) → only real fires. This is what the /agents
            page wants so simulated fires from a finished sim don't
            linger in the agent log after Stop.
          - "sim"   → only sim-resolved fires (same data /api/simulator/events
            returns, exposed here for convenience).
          - "paper"/"shadow"/"replay"/"halt" — NEW — the other modes the
            execution ladder can resolve to.
          - "all"   → every mode.
        An unknown value raises 422 (mirrors `alerts.py:alert_history`'s
        own `event_type` validation pattern) — BEHAVIOUR CHANGE: before
        Sprint 18 an unrecognised value silently fell through to "all"
        (no filter) rather than erroring. No current caller (frontend
        `fetchRecentAgentEvents()`) passes `mode` at all, so this is safe
        in practice; flagged here in case a caller is added later that
        relied on the old silent fallback.

        Excludes events attributed to the built-in `MANUAL_AGENT` sentinel
        (slug='manual') — those rows exist only so order-origin labeling
        elsewhere (alert/fill notifications) has an agent_id to key off;
        they are not real automation-agent fires and must not pollute the
        Agents tab. Filtered via a NOT IN subquery (rather than an INNER
        JOIN on Agent) so an orphaned AgentEvent row (agent_id pointing at
        an already-deleted Agent) is never silently dropped by this change
        — it is excluded only when it actually resolves to the 'manual'
        slug. Applied in SQL, before LIMIT, so a manual-origin row can
        never displace a real agent event out of the `n`-row window.
        """
        if mode not in VALID_ALERT_MODES:
            raise HTTPException(
                status_code=422,
                detail=f"mode must be one of {sorted(VALID_ALERT_MODES)}",
            )
        # `mode` here is never `None` (default `"live"`) — no `sim_mode`
        # back-compat alias exists for this endpoint, so `resolve_
        # effective_mode()` would be a pure passthrough; used directly
        # instead for clarity.
        effective_mode = mode
        async with async_session() as session:
            query = (
                select(AgentEvent)
                .where(AgentEvent.agent_id.not_in(
                    select(Agent.id).where(Agent.slug == "manual")
                ))
                .order_by(AgentEvent.id.desc())
                .limit(n)
            )
            if effective_mode != "all":
                # `AgentEvent` here resolves through THIS module's own
                # (possibly test-monkeypatched) module-level name — see
                # `agent_event_mode_filter_expr()`'s own docstring for
                # why passing it explicitly (never the function's
                # default, which is `routes/alerts.py`'s OWN `AgentEvent`
                # binding) matters.
                query = query.where(agent_event_mode_filter_expr(AgentEvent) == effective_mode)
            result = await session.execute(query)
            events = result.scalars().all()
        return [
            AgentEventInfo(
                id=e.id, agent_id=e.agent_id, event_type=e.event_type,
                trigger_condition=e.trigger_condition, detail=e.detail,
                timestamp=e.timestamp.isoformat() if e.timestamp else "",
                sim_mode=bool(e.sim_mode),
            )
            for e in events
        ]

    async def _age_dispatch_slug_cmd(
        self, action: str, parts: list[str], request: Request,
    ) -> InterpretResponse | None:
        """Handle the five slug-argument sub-commands: status, activate,
        deactivate, events, config, fire.  Caller guarantees len(parts) > 2.
        Returns None when action doesn't match any slug command.

        Wave 1/W5 RBAC fix (2026-12-06) — `request` is threaded through
        so `activate`/`deactivate`/`config` can run the SAME ownership
        gate (`_age_check_mutation_auth`, via `_age_set_status` /
        `_cmd_config`) the REST routes run. `status`/`events` are
        read-only. `fire` is deliberately left ungated here: it never
        persists an agent row (it runs `run_cycle` with `force_paper=
        True`, which resolves to paper on dev and halt on prod — see
        `_cmd_fire`'s own docstring), so it has no mutation for this
        gate to protect and is a lower-severity residual, not fixed in
        this pass."""
        slug = parts[2]
        if action == "status":
            return await self._cmd_status(slug)
        if action == "activate":
            await self._age_set_status(slug, "active", request)
            return InterpretResponse(output=f"Agent '{slug}' activated")
        if action == "deactivate":
            await self._age_set_status(slug, "inactive", request, allow_disable_any=True)
            return InterpretResponse(output=f"Agent '{slug}' deactivated")
        if action == "events":
            return await self._cmd_events(slug)
        if action == "config":
            return await self._cmd_config(parts[2:], request)
        if action == "fire":
            return await self._cmd_fire(slug)
        return None

    async def _age_interpret_dispatch(
        self, action: str, parts: list[str], raw: str, request: Request,
    ) -> InterpretResponse | None:
        """Route a parsed agent command to its handler.

        Returns the response when a handler matches, or None when the
        action is unknown. Extracted from interpret to reduce CC there."""
        if action == "list":
            return await self._cmd_list()
        if action == "ai":
            return await self._dispatch_ai_command(parts, raw, request)
        if action == "help":
            return InterpretResponse(output=self._help_text())
        if len(parts) > 2:
            result = await self._age_dispatch_slug_cmd(action, parts, request)
            if result is not None:
                return result
        return None

    # 2026-09-27 audit fix (critical): this endpoint's class-level guard
    # is `view_agents_catalog`, which demo/anonymous sessions hold — every
    # OTHER mutating route on this controller (create/update/activate/
    # deactivate/delete) overrides that with `manage_own_agents`. (The
    # `/ai-draft` route this comment originally also listed was removed
    # in Sprint 9 — /automation's Ask AI UI was retired; `agent ai
    # create`/`agent ai refine` below still exist via /interpret.)
    # /interpret is a single free-text endpoint dispatching to BOTH
    # read-only sub-commands (list/status/events/help — fine for demo,
    # matches the class-level guard's intent) and mutating ones (config/
    # activate/deactivate/fire/ai create/ai refine) that had NO capability
    # check of their own, letting any anonymous demo visitor rewrite live
    # agent conditions, fire a real broker fetch and get back unmasked
    # account codes in the response, or burn Gemini quota via `ai create`.
    _MUTATING_INTERPRET_ACTIONS = frozenset({
        "config", "activate", "deactivate", "fire", "ai",
    })

    @post("/interpret")
    async def interpret(self, data: InterpretRequest, request: Request) -> InterpretResponse:
        """Parse and execute a terminal agent command."""
        parts = data.command.strip().split()
        if not parts or parts[0].lower() != "agent":
            return InterpretResponse(
                output="Usage: agent <command> [args]", success=False,
            )
        action = parts[1].lower() if len(parts) > 1 else "help"
        # Wave 1/W5 RBAC fix, Part 2 (2026-12-06) — `deactivate` is the
        # ONE mutating action `risk` may also reach (via
        # `disable_any_agent`), matching the REST route's
        # `cap_guard_any`. Every other mutating action keeps the plain
        # `manage_own_agents`-only check it already had.
        if action == "deactivate":
            await require_any_capability(
                request, ("manage_own_agents", "disable_any_agent"),
            )
        elif action in self._MUTATING_INTERPRET_ACTIONS:
            await require_capability(request, "manage_own_agents")
        result = await self._age_interpret_dispatch(
            action, parts, data.command.strip(), request,
        )
        if result is not None:
            return result
        return InterpretResponse(
            output=f"Unknown command: agent {action}\n\n{self._help_text()}",
            success=False,
        )

    async def _dispatch_ai_command(
        self, parts: list[str], raw: str, request: Request,
    ) -> InterpretResponse:
        """Route `agent ai create ...` / `agent ai refine <slug> ...` to
        the create + refine handlers respectively. Common quote-strip
        + empty-prompt guard live in _extract_ai_prompt.

        Forms:
          agent ai create "<natural-language prompt>"
          agent ai refine <slug> "<natural-language refinement>"
        """
        sub = parts[2].lower() if len(parts) > 2 else ""
        if sub == "create":
            prompt = _extract_ai_prompt(
                raw, r"^agent\s+ai\s+create\s+",
            )
            if not prompt:
                return InterpretResponse(
                    output="Usage: agent ai create \"<prompt>\"",
                    success=False,
                )
            return await self._cmd_ai_create(prompt, request)
        if sub == "refine" and len(parts) > 3:
            slug = parts[3]
            prompt = _extract_ai_prompt(
                raw, r"^agent\s+ai\s+refine\s+\S+\s+",
            )
            if not prompt:
                return InterpretResponse(
                    output="Usage: agent ai refine <slug> \"<refinement prompt>\"",
                    success=False,
                )
            return await self._cmd_ai_refine(slug, prompt, request)
        return InterpretResponse(
            output=(
                "Usage:\n"
                "  agent ai create \"<prompt>\"\n"
                "  agent ai refine <slug> \"<prompt>\""
            ),
            success=False,
        )

    async def _cmd_list(self) -> InterpretResponse:
        agents = await self.list_agents()
        if not agents:
            return InterpretResponse(output="No agents configured.")
        lines = [f"{'SLUG':<22} {'NAME':<28} {'STATUS':<12} {'TRIGGERS':<8} {'LAST TRIGGERED'}"]
        lines.append("-" * 90)
        for a in agents:
            last = a.last_triggered_at[:16] if a.last_triggered_at else "—"
            lines.append(f"{a.slug:<22} {a.name:<28} {a.status:<12} {a.trigger_count:<8} {last}")
        return InterpretResponse(output="\n".join(lines))

    async def _cmd_status(self, slug: str) -> InterpretResponse:
        try:
            a = await self.get_agent(slug)
        except HTTPException:
            return InterpretResponse(output=f"Agent '{slug}' not found", success=False)
        lines = [
            f"Agent: {a.name} ({a.slug})",
            f"Status: {a.status}",
            f"Scope: {a.scope} | Schedule: {a.schedule} | Cooldown: {a.cooldown_minutes}m",
            f"Triggers: {a.trigger_count} | Last: {a.last_triggered_at or '—'}",
            f"Conditions: {json.dumps(a.conditions, indent=2)}",
            f"Events: {json.dumps(a.events)}",
            f"Actions: {json.dumps(a.actions) if a.actions else 'Alert only'}",
        ]
        if a.last_error:
            lines.append(f"Last Error: {a.last_error}")
        return InterpretResponse(output="\n".join(lines))

    async def _cmd_events(self, slug: str) -> InterpretResponse:
        try:
            events = await self.get_events(slug, n=20)
        except HTTPException:
            return InterpretResponse(output=f"Agent '{slug}' not found", success=False)
        if not events:
            return InterpretResponse(output=f"No events for agent '{slug}'")
        lines = [f"{'TIME':<20} {'TYPE':<18} {'CONDITION'}"]
        lines.append("-" * 70)
        for e in events:
            t = e.timestamp[:19] if e.timestamp else ""
            cond = e.trigger_condition or "—"
            lines.append(f"{t:<20} {e.event_type:<18} {cond[:50]}")
        return InterpretResponse(output="\n".join(lines))

    async def _cmd_config(self, parts: list, request: Request) -> InterpretResponse:
        slug = parts[0]
        kv_pairs = parts[1:]
        if not kv_pairs:
            return await self._cmd_status(slug)

        async with async_session() as session:
            result = await session.execute(select(Agent).where(Agent.slug == slug))
            agent = result.scalar_one_or_none()
            if not agent:
                return InterpretResponse(output=f"Agent '{slug}' not found", success=False)
            # Wave 1/W5 RBAC fix (2026-12-06) — `agent config <slug>
            # key=value` is `update_agent` under another name (it
            # rewrites `conditions` on an existing row); it must get the
            # identical ownership gate.
            await _age_check_mutation_auth(session, request, agent)

            conditions = agent.conditions or {}
            for kv in kv_pairs:
                if "=" not in kv:
                    continue
                key, val = kv.split("=", 1)
                _age_apply_kv_to_conditions(conditions, key, val)

            agent.conditions = conditions
            await session.commit()

        return InterpretResponse(output=f"Agent '{slug}' config updated")

    async def _age_uniquify_ai_slug(self, session, base: str) -> str:
        """Find the first available slug for a new AI agent.

        Tries base, then base-2, base-3, … until an unused slug is found.
        Extracted from _cmd_ai_create to reduce CC there."""
        slug = base
        n = 1
        while True:
            existing = await session.execute(
                select(Agent).where(Agent.slug == slug)
            )
            if not existing.scalar_one_or_none():
                return slug
            n += 1
            slug = f"{base}-{n}"

    async def _cmd_ai_create(self, prompt: str, request: Request) -> InterpretResponse:
        """Build an agent draft from an NL prompt and persist it (inactive,
        paper, one_shot). Operator activates / widens via /agents."""
        from backend.api.algo.agent_ai import draft_agent_from_prompt
        d = draft_agent_from_prompt(prompt)
        if d.errors:
            err_block = "\n  ".join(d.errors)
            return InterpretResponse(
                output=f"AI draft failed:\n  {err_block}", success=False,
            )
        draft = d.draft
        base = re.sub(r"[^a-z0-9]+", "-",
                      (draft.get("name") or "ai-agent").lower()).strip("-") or "ai-agent"
        async with async_session() as session:
            # Wave 1/W5 RBAC fix (2026-12-06) — same owner-stamping rule
            # as `create_agent`: a trader's AI-drafted agent is owned by
            # them, so they can activate/edit/delete it afterward.
            owner_role = normalise_role(resolve_role_from_connection(request))
            owner_user_id = (
                await _age_resolve_actor_user_id(session, request)
                if owner_role == "trader" else None
            )
            slug = await self._age_uniquify_ai_slug(session, base)
            agent = _age_build_ai_agent_row(
                slug, prompt, draft, d.why_summary, owner_user_id=owner_user_id,
            )
            session.add(agent)
            await session.commit()
        warn_block = ("\n  ⚠ ".join(d.warnings)) if d.warnings else "(none)"
        out = (
            f"✓ Agent '{slug}' created (inactive · paper · {agent.lifespan_type})\n"
            f"  Why: {d.why_summary}\n"
            f"  Warnings:\n  ⚠ {warn_block}\n"
            f"  Activate via: agent activate {slug}"
        )
        return InterpretResponse(output=out)

    async def _cmd_fire(self, slug: str) -> InterpretResponse:
        """Manually fire an agent right now — bypasses cooldown / schedule /
        baseline / suppression. `ctx["force_paper"]=True` keeps a stray
        fire off the real broker regardless of agent.trade_mode — on
        dev that still means paper; on prod (Sprint 6, OD-2) it means
        halt, since prod no longer has a paper destination at all. The
        reported label (`_cmd_fire_mode_label`) reads the real
        `_resolve_mode()` outcome rather than assuming either. Returns whether the
        condition matched and any actions executed."""
        async with async_session() as session:
            result = await session.execute(select(Agent).where(Agent.slug == slug))
            agent = result.scalar_one_or_none()
        if not agent:
            return InterpretResponse(output=f"Agent '{slug}' not found", success=False)
        # Build context from current live data (or stub on broker outage).
        # Re-uses the same fetch + summarise plumbing the background task
        # uses each tick so the manual fire sees identical inputs to a
        # natural fire.
        try:
            from backend.api.background import (
                _fetch_holdings_direct, _fetch_positions_direct,
                _fetch_margins_direct,
            )
            from backend.shared.helpers.summarise import (
                summarise_holdings as _sum_h, summarise_positions as _sum_p,
            )
            df_h, sum_h_raw = _fetch_holdings_direct()
            df_p, _         = _fetch_positions_direct()
            df_m            = _fetch_margins_direct()
            sum_h = _sum_h(df_h, sum_h_raw, None)
            sum_p = _sum_p(df_p)
        except Exception as e:
            return InterpretResponse(
                output=f"Could not fetch live book: {e}", success=False,
            )
        from datetime import datetime, timezone
        ctx = {
            "now": datetime.now(timezone.utc),
            "sum_holdings":  sum_h,
            "sum_positions": sum_p,
            "df_margins":    df_m,
            "alert_state":   {},
            "force_paper":   True,           # never hits the real broker
            "manual_fire":   True,           # surfaces on AgentEvent.detail
        }
        from backend.api.algo.agent_engine import run_cycle
        await run_cycle(
            ctx,
            broadcast_fn=None,
            only_agent_ids=[agent.id],
            bypass_schedule=True,
            bypass_suppression=True,
        )
        # Read the latest event for this agent so the output reports the
        # actual outcome (matched/skipped/action executed).
        async with async_session() as session:
            from backend.api.models import AgentEvent
            r = await session.execute(
                select(AgentEvent)
                .where(AgentEvent.agent_id == agent.id)
                .order_by(AgentEvent.timestamp.desc())
                .limit(1)
            )
            ev = r.scalar_one_or_none()
        verdict = (
            f"event={ev.event_type} · {ev.detail or ''}".strip(' ·')
            if ev else "no event recorded"
        )
        mode_label = await _cmd_fire_mode_label(agent, ctx)
        return InterpretResponse(
            output=(f"Fired '{slug}' ({mode_label}) — {verdict}\n"
                    f"View events: agent events {slug}")
        )

    async def _cmd_ai_refine(self, slug: str, prompt: str, request: Request) -> InterpretResponse:
        """Apply a natural-language refinement to an existing agent.

        Loads the current agent JSON, asks the LLM to produce an updated
        version that incorporates the operator's instruction, validates,
        and PATCHes the row in place. Slug + status + trigger_count are
        preserved; only conditions / events / actions / scope / schedule /
        cooldown / lifespan can change — EXCEPT `events` for a tree-driven
        event agent (see `_ai_refine_writable_fields`'s docstring, 2026-10
        routing-tree activation plan, Step 2), `trade_mode`, which a
        refine can NEVER change for any agent (module-level comment block
        above `_AI_REFINE_WRITABLE_FIELDS`), and — per-refine, only when
        the safety clamp's own effect isn't actually what the instruction
        asked for — `actions` (when it would silently remove an
        already-approved destructive action) or `lifespan_type` (when it
        would silently downgrade a persistent agent to one_shot); see the
        comment block above `_ai_refine_actions_safe_to_write`."""
        async with async_session() as session:
            result = await session.execute(select(Agent).where(Agent.slug == slug))
            agent = result.scalar_one_or_none()
        if not agent:
            return InterpretResponse(output=f"Agent '{slug}' not found", success=False)
        # Wave 1/W5 RBAC fix (2026-12-06) — `agent ai refine` is
        # `update_agent` under another name (it PATCHes the row in
        # place below); run the SAME ownership gate. Checked BEFORE the
        # LLM call further down (same reasoning as the trade-mode/
        # channel-intent checks right below this one) so an
        # unauthorized attempt never burns an LLM call.
        async with async_session() as session:
            await _age_check_mutation_auth(session, request, agent)
        # Reject BEFORE ever calling the LLM — the real protection is
        # `trade_mode` being permanently absent from
        # `_AI_REFINE_WRITABLE_FIELDS`, but an instruction that's clearly
        # about trade mode would otherwise burn an LLM call only to
        # silently no-op, which looks like a bug to the operator. This
        # keyword check is a UX nicety, not the safety boundary, and
        # applies unconditionally (not gated on tree_driven).
        if _ai_refine_mentions_trade_mode_intent(prompt):
            return InterpretResponse(
                output=(
                    f"`agent ai refine` never changes trade mode, for "
                    f"either direction, even if asked. Flip the P/L chip "
                    f"on /agents to switch '{slug}' between live and paper."
                ),
                success=False,
            )
        tree_driven = _ai_refine_is_tree_driven(agent)
        # Reject BEFORE ever calling the LLM — the real protection is
        # `_ai_refine_writable_fields` excluding `events` from the
        # write-back loop below regardless of what the LLM proposes,
        # but a channel-shaped instruction on a tree-driven agent would
        # otherwise burn an LLM call only to silently no-op, which
        # looks like a bug to the operator. This keyword check is a UX
        # nicety, not the safety boundary.
        if tree_driven and _ai_refine_mentions_channel_intent(prompt):
            return InterpretResponse(
                output=(
                    f"Agent '{slug}' is tree-driven — its channels are resolved by "
                    f"the alert routing tree (backend/api/algo/alert_routing.py), not "
                    f"stored on the agent itself. Edit alert_routing.py directly to "
                    f"change which channels '{slug}' alerts on; `agent ai refine` "
                    f"cannot change channels for this agent."
                ),
                success=False,
            )
        current = _ai_refine_prompt_context(agent, tree_driven)
        refinement = (
            f"Refine this existing agent JSON. Apply the operator's instruction "
            f"as a minimal diff — only change what's necessary, preserve everything else.\n\n"
            f"Existing agent:\n{json.dumps(current, indent=2)}\n\n"
            f"Operator instruction: {prompt}"
        )
        from backend.api.algo.agent_ai import draft_agent_from_prompt
        d = draft_agent_from_prompt(refinement)
        if d.errors:
            return InterpretResponse(
                output="Refine failed:\n  " + "\n  ".join(d.errors), success=False,
            )
        new = d.draft
        # Additive side-channel from `_clamp_safety` (agent_ai.py) — see
        # the comment block above `_ai_refine_actions_safe_to_write` for
        # why `getattr` with a `{}` default (a hand-built test double
        # predating `clamp_effects` degrades to "nothing known", the
        # conservative no-extra-exclusion default; real calls always
        # populate it).
        clamp_effects = getattr(d, "clamp_effects", None) or {}
        extra_warnings: list[str] = []
        async with async_session() as session:
            result = await session.execute(select(Agent).where(Agent.slug == slug))
            row = result.scalar_one_or_none()
            if not row:
                return InterpretResponse(output=f"Agent '{slug}' disappeared", success=False)
            # Stricter PATCH — only setattr fields that genuinely DIFFER
            # from the existing value. Preserves any field the LLM
            # reproduced verbatim and reports the diff so the operator
            # sees exactly what changed. `_ai_refine_writable_fields`
            # re-checks `row.kind`/`row.events` against the freshly
            # re-read row (not the outer `agent`/`tree_driven` from
            # before the LLM call) — defends against the row changing
            # kind/events in the window between the two reads.
            writable = list(_ai_refine_writable_fields(row))
            # Destructive-action / lifespan-downgrade guard (see the
            # comment block above `_ai_refine_actions_safe_to_write`): an
            # unrelated refine instruction must never silently remove an
            # already-approved destructive action or reset lifespan_type
            # to one_shot as a side effect of `_clamp_safety`'s own
            # CREATE-path defaults. Each check is only consulted when its
            # field is still writable in the first place (e.g. `events`
            # already excluded for a tree-driven agent).
            if "actions" in writable:
                actions_ok, actions_warn = _ai_refine_actions_safe_to_write(
                    prompt, row.actions, clamp_effects,
                )
                if not actions_ok:
                    writable.remove("actions")
                    extra_warnings.append(actions_warn)
            if "lifespan_type" in writable:
                lifespan_ok, lifespan_warn = _ai_refine_lifespan_safe_to_write(
                    row.lifespan_type, clamp_effects,
                )
                if not lifespan_ok:
                    writable.remove("lifespan_type")
                    extra_warnings.append(lifespan_warn)
            changed: list[str] = []
            for fld in writable:
                if fld not in new or new[fld] is None:
                    continue
                if getattr(row, fld) != new[fld]:
                    setattr(row, fld, new[fld])
                    changed.append(fld)
            await session.commit()
        refine_warnings = _ai_refine_filtered_warnings(d.warnings) + extra_warnings
        warn_block = ("\n  ⚠ ".join(refine_warnings)) if refine_warnings else "(none)"
        diff_block = (", ".join(changed)) if changed else "(no changes — refinement was a no-op)"
        return InterpretResponse(
            output=(f"✓ Agent '{slug}' refined\n"
                    f"  Why: {d.why_summary}\n"
                    f"  Changed: {diff_block}\n"
                    f"  Warnings:\n  ⚠ {warn_block}")
        )

    def _help_text(self) -> str:
        return """Agent Commands:
  agent list                        — list all agents
  agent status <slug>               — detailed agent info
  agent activate <slug>             — activate agent
  agent deactivate <slug>           — deactivate agent
  agent fire <slug>                 — fire once now (paper on dev / halt on
                                      prod · bypasses gates)
  agent events <slug>               — recent events
  agent config <slug> key=value     — update condition params
  agent ai create "<prompt>"        — draft an agent from natural language
                                      (lands inactive · paper · one_shot)
  agent ai refine <slug> "<prompt>" — apply an NL refinement to an agent
  agent help                        — this help"""
