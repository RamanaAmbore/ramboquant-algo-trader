"""Pure kind/trade-mode/fire-at/spec validators for agent create/update.

Extracted verbatim from backend/api/routes/agents.py (no behaviour change);
agents.py re-exports every name below.
"""

from backend.api.models import Agent
from litestar.exceptions import HTTPException


_VALID_TRADE_MODES = {"paper", "live"}

# Agent.kind + agent_engine.run_cycle() / event_agents.load_agents() only
# recognise the model's real vocabulary: 'cycle' (evaluated every engine
# tick), 'event' (matches each new log record), or 'template' (Sprint D
# — a reusable $ref-able sub-tree, never independently evaluated by
# either loader; both are positive kind=='cycle'/kind=='event'
# allowlists, so 'template' rows are structurally excluded from both
# with zero loader changes). 'threshold' is a plan-level synonym for
# 'cycle' accepted at the API boundary for a more descriptive name — it
# must NEVER be written to the DB column as-is: run_cycle()'s query
# filters `Agent.kind == "cycle"` and would silently skip any row stored
# with kind="threshold" forever.
# "bracket" removed (Bracket/Template-GTT removal, T3.1, 2026-11) —
# `_VALID_KINDS_INPUT` is now also the complete msgspec-level allowlist
# (see `AgentCreateRequest.kind`/`AgentUpdateRequest.kind` Literals
# above), so a POST/PUT carrying `kind="bracket"` 400s at deserialization
# before this function is even reached.
_VALID_KINDS_INPUT = {"cycle", "threshold", "event", "template"}


def _age_normalize_kind(raw: str | None) -> str:
    """Normalise an incoming `kind` value to the Agent model's real
    vocabulary ('cycle', 'event', or 'template'). Raises 400
    on anything else."""
    k = (raw or "cycle").strip().lower()
    if k not in _VALID_KINDS_INPUT:
        raise HTTPException(status_code=400,
            detail=f"kind must be one of {sorted(_VALID_KINDS_INPUT)}")
    return "cycle" if k == "threshold" else k

_AI_PROMPT_PREFIX = "[AI prompt] "
_AI_WHY_PREFIX    = "[AI why] "


def _compose_ai_description(prompt: str, why: str, llm_desc: str | None) -> str:
    """Build a structured description for AI-generated agents.

    Format:
      [AI prompt] <original NL prompt>
      [AI why] <LLM one-line summary>
      <optional LLM-provided description>

    The [AI ...] prefix makes provenance detectable from the frontend
    without a schema change. The expanded /agents row renders the
    prompt as a violet chip and surfaces 'why' as the short description.
    """
    parts = []
    if prompt:
        parts.append(f"{_AI_PROMPT_PREFIX}{prompt}")
    if why:
        parts.append(f"{_AI_WHY_PREFIX}{why}")
    if llm_desc and llm_desc.strip() and llm_desc.strip() != why.strip():
        parts.append(llm_desc.strip())
    return "\n".join(parts) if parts else (llm_desc or "")


def _normalize_fire_at(val: str | None) -> str | None:
    """Validate & canonicalise an HH:MM time string.

    Returns None for null / empty-string (clear gate) so the column
    drops back to NULL. Rejects malformed values with 400 so the UI
    catches typos before they corrupt the engine's gate check.
    """
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    # Accept HH:MM (single or double-digit hours/minutes). Reject
    # everything else so the engine's wall-clock gate never has to
    # defend against garbage.
    parts = s.split(":")
    if len(parts) != 2:
        raise HTTPException(status_code=400,
            detail=f"fire_at_time must be 'HH:MM' — got {s!r}")
    try:
        hh, mm = int(parts[0]), int(parts[1])
    except ValueError:
        raise HTTPException(status_code=400,
            detail=f"fire_at_time must be 'HH:MM' — got {s!r}")
    if not (0 <= hh < 24 and 0 <= mm < 60):
        raise HTTPException(status_code=400,
            detail=f"fire_at_time hours 0-23, minutes 0-59 — got {s!r}")
    return f"{hh:02d}:{mm:02d}"


def _age_coerce_val(val: str):
    """Coerce a string kv-value to int, float, or leave as str.

    Extracted from _cmd_config to remove duplicate try/except blocks."""
    try:
        return float(val) if "." in val else int(val)
    except ValueError:
        return val


def _age_apply_kv_to_conditions(conditions: dict, key: str, val: str) -> None:
    """Apply a key=value pair to a conditions dict in-place.

    Handles both rule-list (v1) and flat (v0) condition shapes.
    Extracted from _cmd_config to reduce CC there."""
    coerced = _age_coerce_val(val)
    if "rules" in conditions:
        for rule in conditions.get("rules", []):
            if rule.get("field") == key:
                rule["value"] = coerced
    elif conditions.get("field") == key:
        conditions["value"] = coerced


def _age_build_ai_agent_row(
    slug: str, prompt: str, draft: dict, why_summary: str,
    owner_user_id: int | None = None,
) -> "Agent":
    """Build an Agent ORM row from an AI-generated draft dict.

    All `draft.get(key) or default` defaulting lives here so that
    _cmd_ai_create doesn't accumulate one CC point per `or` expression.
    Extracted from _cmd_ai_create to reduce CC there.

    `owner_user_id` (Wave 1/W5 RBAC fix, 2026-12-06) — same semantic as
    `create_agent`'s own owner stamp: non-None only when the authoring
    caller is a `trader`, so they can later activate/edit/delete their
    own AI-drafted agent. Default `None` keeps every existing test call
    site (which predates ownership entirely) unchanged."""
    return Agent(
        slug=slug,
        name=draft.get("name") or "AI agent",
        description=_compose_ai_description(
            prompt, why_summary, draft.get("description")
        ),
        conditions=draft.get("conditions") or {},
        events=draft.get("events") or ["telegram", "email"],
        actions=draft.get("actions") or [],
        scope=draft.get("scope") or "total",
        schedule=draft.get("schedule") or "market_hours",
        cooldown_minutes=int(draft.get("cooldown_minutes") or 30),
        lifespan_type=draft.get("lifespan_type") or "one_shot",
        trade_mode="paper",
        status="inactive",
        owner_user_id=owner_user_id,
    )


def _age_resolve_trade_mode(raw: str | None) -> str:
    """Resolve trade_mode for a new agent.

    null/empty → inherit from execution.default_agent_trade_mode setting
    (fallback 'paper'). Explicit value must be in _VALID_TRADE_MODES or
    400 is raised. Extracted from create_agent to reduce CC there."""
    tm = (raw or "").lower() or None
    if tm is not None and tm not in _VALID_TRADE_MODES:
        raise HTTPException(status_code=400,
            detail=f"trade_mode must be one of {sorted(_VALID_TRADE_MODES)}")
    if tm is None:
        from backend.shared.helpers.settings import get_string
        tm = get_string("execution.default_agent_trade_mode", "paper")
        if tm not in _VALID_TRADE_MODES:
            tm = "paper"
    return tm


def _age_validate_event_spec(slug: str, conditions: dict, events: list, actions: list) -> None:
    """Build the seed-spec shape event_agents.validate_seed_spec() expects
    and raise 422 (with the full error list in `extra`) on any problem —
    unknown log tag, unknown min_level, unknown renderer, unknown channel.
    Used by both create_agent and update_agent for kind='event' agents
    instead of whatever (lack of) validation threshold agents get."""
    from backend.api.algo.event_agents import validate_seed_spec
    spec = {
        "slug": slug, "kind": "event",
        "conditions": conditions or {}, "events": events or [],
        "actions": actions or [],
    }
    errors = validate_seed_spec(spec)
    if errors:
        raise HTTPException(status_code=422,
            detail="; ".join(errors), extra={"errors": errors})


def _age_given_names(given: list | None) -> set:
    """Lowercased set of label names a statement's own `given` list
    declares — the set `agent_evaluator.validate()` checks a WHEN leaf's
    `{"$given": "<name>"}` marker reference against (see that function's
    `given_names` param). Matches the storage-key convention every OTHER
    reference to a bound label already uses (`name.lower()`)."""
    out: set = set()
    for b in (given or []):
        if isinstance(b, dict):
            name = b.get("name")
            if isinstance(name, str) and name:
                out.add(name.lower())
    return out


def _age_validate_threshold_conditions(conditions: dict, given: list | None = None) -> None:
    """Reject unknown/malformed metric-scope-op leaf tokens at save time —
    kind-agnostic companion to `_age_validate_event_spec` above. Runs for
    EVERY agent (event-kind included), since `conditions` leaves aren't
    event-specific. Before this, the only place `agent_evaluator.validate()`
    ran was the optional `/validate-condition` pre-check endpoint and the
    `/interpret ai create` CLI path — an operator (or the AI-draft UI)
    could otherwise save a typo'd or malformed call-syntax token (e.g.
    `mean_pnl(0)`) with 200/201 and it would silently never fire.

    Mirrors `/validate-condition`'s own leniency: an empty/placeholder `{}`
    conditions value (not yet a real grammar tree) is left alone — only a
    tree that actually looks like a condition attempt gets its tokens
    checked, so this never retroactively tightens behaviour for agents
    that never had real conditions to begin with.

    `given` — this same statement's OWN declared bound labels (the
    `Agent.given` list, in declaration order; `None` means the same as
    an empty list — "this statement declares zero bindings" — NOT "no
    label context available", since both real callers (create/update)
    always have the real row's own `given` field in hand, even when
    it's null). Threaded into `v2_validate()`'s `given_names` so a WHEN
    leaf referencing a label by name (`{"$given": "<name>"}`) is
    checked against what this statement ACTUALLY declares, not left
    unchecked — a typo'd label reference would otherwise save clean and
    simply never fire, the exact class of defect this function exists
    to catch. The genuinely contextless case (`given_names=None`,
    skipping the existence check entirely) is reserved for a caller
    with NO agent row at all, e.g. the standalone `/validate-condition`
    endpoint, which calls `agent_evaluator.validate()` directly and
    never goes through this wrapper."""
    from backend.api.algo.agent_evaluator import validate as v2_validate
    from backend.api.algo.agent_engine import is_grammar_tree
    if not is_grammar_tree(conditions):
        return
    errors = v2_validate(conditions, given_names=_age_given_names(given))
    if errors:
        raise HTTPException(status_code=422,
            detail="; ".join(errors), extra={"errors": errors})


def _age_validate_template_shape(conditions: dict, events: list, *,
                                   is_create: bool, slug: str | None = None) -> None:
    """kind='template' body-shape guard (Sprint D2, Agent/Bracket/Template
    unification phase) — ports the retired `agent_templates.py` CRUD
    route's `_validate_body_shape` into the unified `/api/agents/`
    endpoint, scoped to kind='template' only.

    A Template is bucketed into 'condition' vs 'notify' purely by
    CONTENT SHAPE (template_registry.py's own convention — no stored
    discriminator column), so exactly one of `conditions`/`events` must
    be non-empty — both non-empty or both empty would file the row under
    both buckets (or neither) in `reload()`. `_age_validate_threshold_
    conditions` (called unconditionally right after this, for every
    kind) separately runs the real grammar validator over a non-empty
    `conditions` body — this function only checks the shape, not the
    condition tree's own token validity.

    `is_create=True` additionally enforces the slug format the old
    route's `create_fragment` required of a Token's `name` (which WAS
    its slug) — lowercase alphanumerics + hyphens, max 64 chars — since
    a Template's slug IS the string every `$ref` references, unlike an
    ordinary agent's slug which is cosmetic to everything except its own
    URL."""
    has_cond = isinstance(conditions, dict) and bool(conditions)
    has_evt = isinstance(events, list) and bool(events)
    if has_cond and has_evt:
        raise HTTPException(status_code=400,
            detail="a template must have EITHER conditions OR events, not both")
    if not has_cond and not has_evt:
        raise HTTPException(status_code=400,
            detail="a template must have a non-empty conditions OR events body")
    if has_evt:
        for i, entry in enumerate(events):
            if not isinstance(entry, dict) or "channel" not in entry:
                raise HTTPException(status_code=400,
                    detail=f"template events[{i}] missing 'channel'")
    if is_create:
        name = (slug or "").strip().lower()
        if not name or len(name) > 64 or not all(c.isalnum() or c == "-" for c in name):
            raise HTTPException(status_code=400,
                detail="template slug must be lowercase alphanumerics + "
                       "hyphens, max 64 chars")


def _age_reject_stray_notify_key(
    entries: "list | None", *, field_label: str, override_label: str,
) -> list[str]:
    """Reject a stray `notify` key on any object entry of *entries* —
    shared by `_age_validate_action_entries` (for `actions`) and
    `_age_validate_preamble_entries` (for `preamble`) below.

    2026-11-08 audit fix (item 9) — `preamble` entries use the SAME
    shared statement vocabulary a DO-clause action does, so a
    hand-authored or API/MCP-written `notify=[...]` call could land
    there just as easily as in `actions` — the retired channel-naming
    param must be rejected on both. Extracted into its own helper
    because the REST of `_age_validate_action_entries` (unknown-
    action-type / missing-required-param checks) cannot be safely
    reused for `preamble` wholesale: a preamble entry can be
    `{"type": "alert", "events": [...]}` (no `params` key at all, and
    `"alert"` is not itself a dispatchable action type in the catalog
    `is_known_action_type()` checks) — running the full validator
    against that shape would wrongly reject every preamble containing
    an `alert(...)` call. Only this one, narrow, field-presence check
    is safe to apply to both. `field_label`/`override_label` let the
    `actions` caller keep its exact pre-existing message text
    ("action field" / "per-action override") byte-for-byte."""
    errors: list[str] = []
    for entry in entries or []:
        if isinstance(entry, dict) and "notify" in entry:
            errors.append(
                f"'notify' is no longer a supported {field_label} field — alert "
                "channel routing is resolved by alert_routing.py's "
                f"tier/per-slug/catch-all chain, not a per-{override_label} override"
            )
    return errors


def _age_validate_preamble_entries(preamble: "list | None") -> None:
    """Narrow validator for `agent.preamble` (2026-11-08 audit fix,
    item 9) — notify-key rejection only. Deliberately does NOT run the
    broader unknown-action-type/missing-required-param checks
    `_age_validate_action_entries` runs for `actions` — see
    `_age_reject_stray_notify_key()`'s own docstring for why that would
    be unsafe here. This narrows, but does not close, the documented
    "Known limitations" gap (CLAUDE.md: "`_age_validate_action_entries`
    runs on `actions` only, never on `preamble`... a validation gap,
    not an execution-safety gap") — a raw API/MCP write can still store
    an otherwise-malformed preamble entry; only a stray `notify` key is
    rejected here."""
    errors = _age_reject_stray_notify_key(preamble, field_label="preamble", override_label="entry")
    if errors:
        raise HTTPException(status_code=422,
            detail="; ".join(errors), extra={"errors": errors})


def _age_validate_action_entries(actions: list) -> None:
    """Reject unknown action types / missing required params on a cycle
    agent's `actions` array at save time — kind-agnostic companion to
    `_age_validate_threshold_conditions` above, but ONLY meaningful for
    'cycle' agents: `actions` entries there are dispatchable action specs
    (`{"type": <action_type>, "params": {...}}`) checked against the
    code-reviewed `agent_grammar.yaml` action-token catalog via
    `grammar.get_action_params_schema()` / `is_known_action_type()`.

    Deliberately NOT run for kind='event' agents — their `actions` array
    uses a completely different, already-validated shape
    (`{"type": "render", "render": <renderer key>}`, checked against
    `event_agents.RENDERS` by `_age_validate_event_spec()` above) that
    has nothing to do with the dispatchable action-type catalog here.
    Caller is responsible for the kind gate (see create_agent /
    update_agent below).

    An empty `[]` list is valid (alert-only agent) — left alone, no
    errors, same leniency convention as `_age_validate_threshold_
    conditions`'s empty/placeholder-conditions gate."""
    if not actions:
        return
    from backend.api.algo.grammar import (
        get_action_params_schema, is_known_action_type,
    )
    errors: list[str] = []
    # 2026-11 channel-authoring retirement — the `notify=[...]`
    # action-call parameter is removed with no replacement (see
    # `actions.py`'s former "Part B" block and `ACTION_NOTIFY_AGENT`'s
    # retirement in `event_agents.py`). Checked unconditionally,
    # independent of whether `type` itself is a known action — a stale
    # `notify` key must never silently round-trip through an otherwise-
    # valid save. Shared with `_age_validate_preamble_entries` via
    # `_age_reject_stray_notify_key()` (2026-11-08 audit fix, item 9).
    errors.extend(_age_reject_stray_notify_key(actions, field_label="action", override_label="action"))
    for entry in actions:
        if not isinstance(entry, dict):
            errors.append(f"action entry must be an object, got {type(entry).__name__}")
            continue
        action_type = entry.get("type")
        if not action_type or not is_known_action_type(action_type):
            errors.append(f"unknown action type '{action_type}'")
            continue
        schema = get_action_params_schema(action_type)
        params = entry.get("params") or {}
        if not isinstance(params, dict):
            errors.append(f"{action_type}: params must be an object")
            continue
        for key, spec in schema.items():
            if isinstance(spec, dict) and spec.get("required") and key not in params:
                errors.append(f"{action_type}: missing required param '{key}'")
    if not errors:  # #127: cross-param rules of the expiry close cycles
        from backend.api.algo.expiry_cycle_config import validate_actions
        errors.extend(f"expiry_close_cycle: {e}" for e in validate_actions(actions))
    if errors:
        raise HTTPException(status_code=422,
            detail="; ".join(errors), extra={"errors": errors})


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------
