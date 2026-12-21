"""AI-refine safety guards: writable-field, intent and lifespan/actions checks.

Extracted verbatim from backend/api/routes/agents.py (no behaviour change);
agents.py re-exports every name below.
"""

import re
from backend.api.routes.agents_info import _event_agent_resolved_channels


_AI_REFINE_WRITABLE_FIELDS: tuple[str, ...] = (
    "name", "description", "conditions", "events", "actions",
    "scope", "schedule", "cooldown_minutes", "lifespan_type",
)

# Heuristic only, for the UX rejection message — NOT the safety
# boundary. The real protection is `_ai_refine_writable_fields` below,
# which excludes `events` unconditionally for a tree-driven agent
# regardless of whether the operator's prompt happens to mention any
# of these words.
_AI_REFINE_CHANNEL_INTENT_KEYWORDS: tuple[str, ...] = (
    "channel", "telegram", "ntfy", "email", "notify", "notification",
    "alert via", "send to", "send via", "webhook",
)

# Same UX-only heuristic as above, for `trade_mode`. The real protection
# is `trade_mode` being permanently absent from `_AI_REFINE_WRITABLE_FIELDS`
# — this check only decides whether the operator gets an early, specific
# rejection message instead of a silent no-op diff.
#
# Deliberately NOT a bare substring check on "live"/"paper" — this app's
# own vocabulary contains "live cash" (vs "sod_cash"), "live price",
# "live quote", etc., and bare substring matching also false-positives on
# ordinary English words that happen to CONTAIN "live" (e.g. "delivery",
# "alive"). A false NEGATIVE here only costs a silent no-op (the real
# safety boundary — the field exclusion above — still holds); a false
# POSITIVE blocks a legitimate, unrelated refine with a confusing
# rejection. Bias narrow: word-boundary, mode-context regexes only.
_AI_REFINE_TRADE_MODE_INTENT_PATTERNS: tuple[re.Pattern, ...] = tuple(
    re.compile(p, re.IGNORECASE) for p in (
        r"\b(trade|trading|paper|live)\s+mode\b",
        r"\bgo(ing)?\s+live\b",
        r"\bto\s+(live|paper)\b(?!\s+(cash|price|prices|quote|quotes|ltp|feed|data|ticks?|margin|pnl))",
        r"\bpaper\s+trad(e|ing)\b",
    )
)


def _ai_refine_mentions_trade_mode_intent(prompt: str) -> bool:
    return any(pat.search(prompt) for pat in _AI_REFINE_TRADE_MODE_INTENT_PATTERNS)


# `_clamp_safety` (agent_ai.py) always appends "AI agents land in paper
# mode (was '...'). Flip the P/L chip on /agents to enable live." to
# `d.warnings` whenever the draft's `trade_mode` isn't already 'paper' —
# correct and informative for `_cmd_ai_create` (a fresh draft genuinely
# WILL be saved in paper mode), but for `_cmd_ai_refine` it would be
# actively misleading: `trade_mode` is never written back by a refine
# (see `_AI_REFINE_WRITABLE_FIELDS` above), so the row's real trade_mode
# is untouched regardless of what the LLM's draft echoed. Displaying
# that warning verbatim on a refine of a LIVE agent would tell the
# operator the agent is "now in paper mode" when it demonstrably is not.
_AI_REFINE_SUPPRESSED_WARNING_PREFIX = "AI agents land in paper mode"


def _ai_refine_filtered_warnings(warnings: list[str]) -> list[str]:
    return [w for w in warnings if not w.startswith(_AI_REFINE_SUPPRESSED_WARNING_PREFIX)]


def _ai_refine_is_tree_driven(agent) -> bool:
    """True when `agent` is a `kind='event'` row whose own `events` is
    currently empty — its channel set comes from
    `alert_routing.py`'s per-slug/tier resolver (see
    `_event_agent_resolved_channels` above), not a stored literal.
    `not agent.events` covers both `None` and `[]` — either means
    there's nothing stored to protect, and nothing the LLM could
    diff against except by inventing a new list from scratch."""
    return getattr(agent, "kind", None) == "event" and not agent.events


def _ai_refine_mentions_channel_intent(prompt: str) -> bool:
    p = prompt.lower()
    return any(kw in p for kw in _AI_REFINE_CHANNEL_INTENT_KEYWORDS)


def _ai_refine_writable_fields(row) -> tuple[str, ...]:
    """Fields `_cmd_ai_refine`'s diff-apply loop may write back onto
    `row`. Excludes `events` when `_ai_refine_is_tree_driven(row)` is
    true — this is the actual safety boundary; the channel-intent
    keyword check above only decides whether the operator gets an
    early, specific rejection message instead of a silent no-op diff."""
    if _ai_refine_is_tree_driven(row):
        return tuple(f for f in _AI_REFINE_WRITABLE_FIELDS if f != "events")
    return _AI_REFINE_WRITABLE_FIELDS


def _ai_refine_prompt_context(agent, tree_driven: bool) -> dict:
    """The `current = {...}` dict fed to the LLM as refinement context.
    For a tree-driven agent, `events` is deliberately omitted (there's
    nothing meaningful stored there) and replaced with
    `resolved_channels` — the real, live-dispatched channel set, from
    `_event_agent_resolved_channels` — labeled read-only so the LLM can
    still reason about "what channels does this alert on" without
    being invited to propose a replacement `events` list (which
    `_ai_refine_writable_fields` would discard anyway, but a prompt
    that doesn't ask for it in the first place is cleaner than one
    that silently ignores the answer)."""
    current = {
        "name":             agent.name,
        "description":      agent.description,
        "conditions":       agent.conditions,
        "actions":          agent.actions,
        "scope":            agent.scope,
        "schedule":         agent.schedule,
        "cooldown_minutes": agent.cooldown_minutes,
        "lifespan_type":    agent.lifespan_type,
        # Deliberately omitted, not just excluded from write-back: a
        # refine can never change `trade_mode` (see the comment block
        # above `_AI_REFINE_WRITABLE_FIELDS`), so showing the LLM the
        # current live value only invites it to "helpfully" echo or
        # change it in its response — a value `_ai_refine_writable_fields`
        # will always discard. Same reasoning as omitting `events` for a
        # tree-driven agent below.
        "trade_mode_note": (
            "READ-ONLY — not shown and cannot be changed by this command. "
            "Flip the P/L chip on /agents to change trade mode."
        ),
    }
    if tree_driven:
        current["resolved_channels"] = _event_agent_resolved_channels(agent)
        current["resolved_channels_note"] = (
            "READ-ONLY — resolved live by the alert routing tree "
            "(alert_routing.py), not a stored field. Do not propose an "
            "'events' field; this agent has none and any 'events' value "
            "in your response will be ignored."
        )
    else:
        current["events"] = agent.events
    return current


# ─────────────────────────────────────────────────────────────────────────
# `agent ai refine` destructive-action / lifespan-downgrade guard (follow-up
# to the `trade_mode` fix above, same session). `_clamp_safety` (agent_ai.py)
# strips any destructive action from the draft it's handed, and defaults a
# missing `lifespan_type` to `one_shot` — both correct for the CREATE path
# (`_cmd_ai_create`: a fresh draft should never silently carry a destructive
# action the LLM invented, and should land conservatively one-shot). For
# `_cmd_ai_refine`, reusing the same call without a guard meant an UNRELATED
# refine instruction (e.g. "lower the cooldown") on an agent that already
# has an approved destructive action (`chase_close_positions`, etc.) could
# silently strip it via the diff-apply loop below, because the clamp always
# removes it from the LLM's draft regardless of why the draft was asked for
# — and a persistent agent's `lifespan_type` could get silently reset to
# `one_shot` the same way if the LLM's draft happened to omit it.
#
# `AgentDraft.clamp_effects` (additive side-channel, agent_ai.py) is what
# makes this distinguishable: it reports exactly which fields the clamp
# itself changed, as opposed to what the LLM's own draft already proposed.
# `d` here may be a hand-built test double (`SimpleNamespace`) that predates
# `clamp_effects` and doesn't set it — `getattr(..., {})` degrades that case
# to "no clamp effects known", which is the conservative default: nothing
# extra gets excluded, matching behavior before this fix existed. Real
# production calls always go through `draft_agent_from_prompt`, which
# always populates `clamp_effects`.
# ─────────────────────────────────────────────────────────────────────────

# Heuristic only — NOT the full safety boundary by itself. It's consulted
# only once a stronger, structural signal already fired (the clamp stripped
# a destructive action type that the row's CURRENT `actions` already
# contains — see `_ai_refine_actions_safe_to_write` below); this keyword
# check then decides whether the operator's instruction plausibly asked for
# that, in which case the normal write proceeds. Deliberately narrower than
# a bare "action"/"remove" substring match (which would false-positive on
# ordinary phrasing like "take action" or "remove the cooldown") — biased
# toward NOT recognising intent, since a false negative here only costs a
# safe, explicit-edit-required no-op, while a false positive would let a
# live destructive action get silently deleted.
_AI_REFINE_ACTION_INTENT_KEYWORDS: tuple[str, ...] = (
    "action", "actions", "close position", "close the position",
    "close positions", "cancel order", "cancel orders", "cancel all",
    "remove action", "add action", "delete action", "chase_close",
    "chase close",
)


def _ai_refine_mentions_action_intent(prompt: str) -> bool:
    p = prompt.lower()
    return any(kw in p for kw in _AI_REFINE_ACTION_INTENT_KEYWORDS)


def _ai_refine_actions_safe_to_write(
    prompt: str, row_actions: list | None, clamp_effects: dict,
) -> tuple[bool, str | None]:
    """Decide whether `_cmd_ai_refine`'s diff-apply loop may write the
    LLM's (clamp-already-filtered) `actions` list back onto the row.

    Returns `(True, None)` when it's safe to proceed with the normal
    diff-write — either the clamp stripped nothing, or it only stripped a
    NEWLY-LLM-proposed destructive action the row never had (the original,
    correct safety behavior: a refine must never let a destructive action
    sneak in that the operator never approved — unchanged by this fix).

    Returns `(False, <warning>)` when the clamp stripped a destructive
    action type the row's CURRENT `actions` already contains, and the
    operator's instruction doesn't look like it's actually about actions —
    i.e. this refine would have silently deleted an already-approved
    destructive action as a side effect of something unrelated. The caller
    must exclude `"actions"` from this refine's write-back in that case.
    """
    stripped = clamp_effects.get("stripped_actions") or []
    if not stripped:
        return True, None
    current_types = {
        a.get("type") for a in (row_actions or []) if isinstance(a, dict)
    }
    overlapping = [t for t in stripped if t in current_types]
    if not overlapping:
        return True, None
    if _ai_refine_mentions_action_intent(prompt):
        return True, None
    action_type = overlapping[0]
    return False, (
        f"This refine would have removed '{action_type}' from the agent's "
        f"actions — left unchanged. Edit actions explicitly if you intend "
        f"to remove it."
    )


def _ai_refine_lifespan_safe_to_write(
    row_lifespan_type: str | None, clamp_effects: dict,
) -> tuple[bool, str | None]:
    """Decide whether `_cmd_ai_refine`'s diff-apply loop may write
    `lifespan_type` back onto the row.

    `_clamp_safety` only defaults `lifespan_type` to `one_shot` when the
    LLM's own draft omitted it — `clamp_effects['lifespan_type_defaulted']`
    is the signal for that. When the clamp didn't inject anything (the
    LLM's draft explicitly carried its own `lifespan_type`, whatever the
    operator's instruction actually asked for), the normal write proceeds
    unconditionally — that's a genuine LLM-produced value, not a clamp
    artifact, and the existing diff check (`getattr(row, fld) != new[fld]`)
    already no-ops when it happens to match the current value anyway.

    When the clamp DID inject the default, honoring it is only safe if the
    row's own current `lifespan_type` was already unset/`one_shot` — an
    unrelated refine must never downgrade an explicitly persistent agent
    to one-shot as a side effect of the LLM's draft simply omitting the
    field.
    """
    if not clamp_effects.get("lifespan_type_defaulted"):
        return True, None
    if row_lifespan_type in (None, "", "one_shot"):
        return True, None
    return False, (
        "This refine would have reset lifespan_type to 'one_shot' — left "
        "unchanged to preserve this agent's persistent lifespan. Edit "
        "lifespan_type explicitly if you intend to change it."
    )
