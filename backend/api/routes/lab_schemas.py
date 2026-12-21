"""MCP / research route request/response schemas (msgspec).

Extracted verbatim from the routes facade (no behaviour change); the facade re-exports every name.
"""
from __future__ import annotations
import msgspec


class ThreadInfo(msgspec.Struct):
    id:                int
    symbol:            str
    title:             str
    thesis_text:       str | None
    confidence:        str            # bull / bear / neutral / unsure
    transcript:        list           # opaque list of {role, content, tool_calls?, ...}
    draft_agent_id:    int | None
    created_by_user_id: int | None
    created_at:        str
    updated_at:        str


class ThreadSummary(msgspec.Struct):
    """Lightweight row for the thread-list rail — no transcript blob."""
    id:                int
    symbol:            str
    title:             str
    confidence:        str
    draft_agent_id:    int | None
    transcript_len:    int
    created_at:        str
    updated_at:        str


class ThreadCreate(msgspec.Struct):
    symbol:            str
    title:             str = ""
    thesis_text:       str | None = None
    confidence:        str = "unsure"
    transcript:        list = msgspec.field(default_factory=list)


class ThreadUpdate(msgspec.Struct):
    title:             str | None = None
    thesis_text:       str | None = None
    confidence:        str | None = None
    transcript:        list | None = None
    draft_agent_id:    int | None = None


class PromoteRequest(msgspec.Struct):
    """Promote a research thread into a draft Agent (status=inactive).

    The agent ships disabled — the operator's next step is "Run in
    Simulator" from /agents to validate the condition tree before
    activating. Per industry pattern (Composer.trade, IBKR TraderGPT),
    no LLM-initiated draft is ever activated automatically.

    Lifespan (Phase 19): the LLM can declare an agent as one-shot or
    time-bound at promote time. The engine already enforces these in
    `run_cycle()` — when the limit is reached the row flips to
    status='completed'. Re-arming requires editing lifespan_* then
    activating again.

      lifespan_type:
        persistent — never expires (default)
        one_shot   — completes after first fire (max_fires implicit 1)
        n_fires    — completes after lifespan_max_fires fires
        until_date — completes when now >= lifespan_expires_at
    """
    name:                str
    conditions:          dict             # v2 grammar condition tree
    actions:             list = msgspec.field(default_factory=list)
    events:              list = msgspec.field(default_factory=list)
    description:         str = ""
    scope:               str = "total"     # total / per_account
    schedule:            str = "market_hours"
    cooldown_minutes:    int = 30
    # Phase 19 — lifespan params for LLM-created agents
    lifespan_type:       str = "persistent"   # persistent / one_shot / n_fires / until_date
    lifespan_max_fires:  int | None = None    # only used when lifespan_type='n_fires'
    lifespan_expires_at: str | None = None    # ISO datetime, only when lifespan_type='until_date'
    # Phase 21 — debounce ("for N minutes"). 0 = fire immediately (default,
    # backwards-compatible). N > 0 = condition must hold N consecutive
    # minutes before firing. Spike-driven false positives suppressed.
    debounce_minutes:    int = 0
    # Phase 22 — tagging + quiet hours.
    tags:                list = msgspec.field(default_factory=list)
    blackout_windows:    list = msgspec.field(default_factory=list)


class MintTokenRequest(msgspec.Struct):
    """Operator's input to the confirm-token mint endpoint.

    `kind` decides which MCP action this token authorises:
      - 'place'      (default) — full order fields apply.
      - 'cancel'     — account + order_id only; the rest are ignored.
      - 'modify'     — account + order_id + the new fields the LLM will
                       pass (quantity / price / order_type / trigger).
      - 'activate'   — agent_slug only. Token authorises flipping ONE
                       specific agent from inactive → active.
      - 'deactivate' — agent_slug only. Same shape; flips active →
                       inactive.

    The purpose hash includes `kind` + the relevant fields per kind,
    so a token minted to CANCEL #1234 cannot be redeemed to PLACE a
    new order, MODIFY #1234, CANCEL #5678, ACTIVATE a different
    agent, or DEACTIVATE the same agent (different kind).

    `template_slug` removed (Bracket/Template-GTT removal, T3.6,
    2026-11) — it used to be bound into the place hash so a token
    minted for one exit template couldn't be redeemed with a
    different template or with none; there is no longer any template
    concept to bind."""
    account:           str = ""
    kind:              str = "place"     # place / cancel / modify / activate / deactivate / update
    tradingsymbol:     str = ""
    side:              str = ""           # BUY / SELL (place only)
    quantity:          int = 0
    mode:              str = "paper"     # paper / live (place + cancel/modify)
    order_type:        str = "LIMIT"
    price:             float | None = None
    trigger_price:     float | None = None
    order_id:          str = ""           # cancel / modify only
    agent_slug:        str = ""           # activate / deactivate / update only
    # update kind only — JSON blob of the fields the LLM plans to push.
    # Hashed (canonical JSON) so the operator approves the EXACT change.
    proposed_changes:  dict = msgspec.field(default_factory=dict)


class MintTokenResponse(msgspec.Struct):
    token:          str
    expires_at:     int               # unix epoch seconds
    expires_in:     int               # seconds from now (UI convenience)
    purpose:        str               # human-readable echo of what was minted
    purpose_hash:   str               # for client-side display + debugging


class ChatRequest(msgspec.Struct):
    message: str


class ChatResponse(msgspec.Struct):
    reply: str
    duration_ms: int


class TokenDraftRequest(msgspec.Struct):
    """Draft a new DSL grammar token (metric / scope / notify-channel /
    action) from an operator prompt — Wave 3 of the "Unify DSL token
    registration" plan. `grammar_kind`/`token_kind`/`token` are OPTIONAL
    identity hints: when all three are given, a cheap collision/
    unsupported-kind check runs BEFORE any LLM call, and the LLM's own
    identity proposal is overridden by these hints afterward (see
    `agent_ai.draft_token_from_prompt`'s docstring)."""
    prompt:       str
    grammar_kind: str | None = None
    token_kind:   str | None = None
    token:        str | None = None


class TokenDraftOut(msgspec.Struct):
    """Mirrors `agent_ai.TokenDraft` field-for-field. `draft` is plain
    JSON (never executed, never written to disk by this endpoint — see
    the safety-boundary docstring on `TokenDraft` / `draft_token`
    below). Always HTTP 200 — `errors` carries the failure signal so the
    operator sees exactly what the LLM proposed even when it's rejected."""
    draft:        dict
    errors:       list[str]
    warnings:     list[str]
    why_summary:  str


class PlaceOrderRequest(msgspec.Struct):
    """LLM-initiated order. Same shape as MintTokenRequest plus the
    confirm_token the operator pasted in. Optional Lab-page fields
    (chase, aggressiveness) default to safe values; the LLM doesn't
    need to know about them."""
    confirm_token:        str
    account:              str
    tradingsymbol:        str
    side:                 str
    quantity:             int
    mode:                 str = "paper"
    order_type:           str = "LIMIT"
    price:                float | None = None
    trigger_price:        float | None = None
    exchange:             str = "NFO"
    product:              str = "NRML"
    variety:              str = "regular"
    chase:                bool = True
    chase_aggressiveness: str = "low"


class PlaceOrderResponse(msgspec.Struct):
    order_id:    str
    mode:        str
    status:      str
    detail:      str


class CancelOrderRequest(msgspec.Struct):
    """LLM-initiated cancel. Same token-gate pattern as place.

    `mode` selects the destination:
      - 'live' (default) → broker cancel via Kite (existing path).
      - 'paper'          → PaperTradeEngine.cancel_paper_order
                            (order_id must be an AlgoOrder.id integer
                            string for paper orders).
    The mode is part of the token's purpose hash so a paper-cancel
    token can't be redeemed against the broker, or vice versa.
    """
    confirm_token: str
    account:       str
    order_id:      str
    variety:       str = "regular"
    mode:          str = "live"   # live / paper


class ModifyOrderRequest(msgspec.Struct):
    """LLM-initiated modify. Token binds (account, order_id, mode,
    new quantity, new order_type, new price, new trigger).

    Live modify routes through Kite's modify_order; paper modify
    updates the paper engine's open-order dict in place (next chase
    tick picks up the new values)."""
    confirm_token: str
    account:       str
    order_id:      str
    quantity:      int = 0
    order_type:    str = "LIMIT"
    price:         float | None = None
    trigger_price: float | None = None
    variety:       str = "regular"
    validity:      str | None = None
    mode:          str = "live"   # live / paper


class SimpleOrderResponse(msgspec.Struct):
    order_id: str
    detail:   str


class AgentStatusRequest(msgspec.Struct):
    """LLM-initiated agent activate / deactivate. The endpoint name
    decides direction (activate vs deactivate); the request body just
    carries the slug + confirm token."""
    confirm_token: str
    agent_slug:    str


class AgentStatusResponse(msgspec.Struct):
    agent_slug:    str
    status:        str
    detail:        str


class AgentUpdateRequest(msgspec.Struct):
    """LLM-initiated edit of an existing Agent's condition tree /
    events / actions / scope / schedule / cooldown / fire_at_time /
    description. The full proposed-changes dict is hashed into the
    confirm token so the LLM cannot tweak any field after mint.

    Only fields in _AGENT_UPDATE_FIELDS are honoured server-side;
    others (status, trade_mode, lifespan_*) are silently dropped —
    the LLM cannot flip an agent active or live via update_agent."""
    confirm_token:    str
    agent_slug:       str
    proposed_changes: dict = msgspec.field(default_factory=dict)


class AuditRow(msgspec.Struct):
    """One audit-log entry for the Audit tab on /admin/mcp. Args
    are pre-redacted — token material is never written, so this struct
    can be shown to any admin without leaking authorisation state."""
    id:             int
    tool:           str
    user_id:        int | None
    args_redacted:  dict
    result_status:  str         # ok / denied / error
    result_summary: str
    request_id:     str | None
    created_at:     str


class DraftInfo(msgspec.Struct):
    """Joined view: thread → its linked draft agent (status=inactive).

    Drives the Drafts tab on /admin/mcp. Excludes threads whose
    draft_agent_id is NULL, and threads whose linked agent has been
    activated (status=active) — those graduate out of the Drafts list
    so it always reflects "still pending review"."""
    thread_id:         int
    symbol:            str
    title:             str
    confidence:        str
    thesis_text:       str | None
    agent_id:          int
    agent_slug:        str
    agent_name:        str
    agent_status:      str
    agent_scope:       str
    agent_schedule:    str | None
    agent_cooldown:    int
    agent_trade_mode:  str | None
    created_at:        str
    updated_at:        str
