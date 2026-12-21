"""
`/api/research/*` (research threads, drafts, chat) and `/api/mcp/*` (MCP
tools and their audit), served on the /admin/mcp page. The old `/api/lab/*`
paths are legacy aliases over the same handlers.

A research thread captures one MCP-driven session ("Research RELIANCE")
with its transcript, the synthesized thesis, and (after promotion) the
draft Agent it produced. Read by the MCP page; written by the MCP server
(via the operator's JWT) as the chat unfolds.

No GenAI is invoked from this route — it just persists what the operator's
Claude Code session sends back. The transcript is opaque JSONB; the route
doesn't parse tool calls or LLM tokens. That keeps this layer cheap and
free of any LLM-provider dependency.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets as _secrets
import time
from datetime import datetime
from threading import Lock
from typing import Any

import msgspec
from litestar import Controller, Request, delete, get, patch, post
from litestar.exceptions import HTTPException
from backend.api.helpers.http_errors import internal_http_error
from sqlalchemy import select, delete as sa_delete

from backend.api.rbac import cap_guard
from backend.api.algo.lab_chat import run_lab_chat
from backend.api.database import async_session
from backend.api.models import Agent, GrammarToken, McpAudit, ResearchThread
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Extracted helpers — re-exported so every name still resolves from this module.
from backend.api.routes.lab_helpers import (  # noqa: F401
    _VALID_CONF,
    _VALID_SCOPE,
    _audit_link_html,
    _build_agent,
    _parse_lifespan,
    _public_base_url,
    _res_agent_action_labels,
    _res_make_place_ticket,
    _res_modify_chunks,
    _res_normalize_cancel_inputs,
    _res_normalize_modify_inputs,
    _res_normalize_place_inputs,
    _slugify,
    _to_info,
    _to_summary,
    _validate_promote_request,
)


# Extracted helpers — re-exported so every name still resolves from this module.
from backend.api.routes.lab_tokens import (  # noqa: F401
    _AGENT_UPDATE_FIELDS,
    _MINT_KIND_WHITELIST,
    _ORDER_KINDS,
    _TOKEN_TTL_SECONDS,
    _canonical_changes,
    _mint_agent_status_hash_and_purpose,
    _mint_cancel_hash_and_purpose,
    _mint_modify_hash_and_purpose,
    _mint_place_hash_and_purpose,
    _mint_update_hash_and_purpose,
    _purpose_hash_agent_status,
    _purpose_hash_cancel,
    _purpose_hash_modify,
    _purpose_hash_place,
    _purpose_hash_update_agent,
    _res_mint_dispatch,
    _res_prune_expired_tokens,
)


# Extracted helpers — re-exported so every name still resolves from this module.
from backend.api.routes.lab_schemas import (  # noqa: F401
    AgentStatusRequest,
    AgentStatusResponse,
    AgentUpdateRequest,
    AuditRow,
    CancelOrderRequest,
    ChatRequest,
    ChatResponse,
    DraftInfo,
    MintTokenRequest,
    MintTokenResponse,
    ModifyOrderRequest,
    PlaceOrderRequest,
    PlaceOrderResponse,
    PromoteRequest,
    SimpleOrderResponse,
    ThreadCreate,
    ThreadInfo,
    ThreadSummary,
    ThreadUpdate,
    TokenDraftOut,
    TokenDraftRequest,
)


# Module-level EventQueue for McpAudit rows.
# on_full="sync" preserves the compliance/forensic guarantee that every
# audit row lands even if the queue is momentarily full.
from backend.api.persistence.event_queue import EventQueue as _EventQueue


def _make_mcp_audit_queue() -> _EventQueue:
    return _EventQueue(
        McpAudit,
        name="mcp_audit",
        batch_size=500,
        flush_interval_s=1.0,
        max_queue=10_000,
        on_full="sync",
    )


mcp_audit_queue: _EventQueue = _make_mcp_audit_queue()


# ── Schemas ───────────────────────────────────────────────────────────


# ── Helpers ───────────────────────────────────────────────────────────


_token_lock: Lock = Lock()
_confirm_tokens: dict[str, dict[str, Any]] = {}


def _mint_token(user_id: int | None, purpose_hash: str) -> tuple[str, int]:
    """Generate a fresh 32-char token, return (token, expires_epoch).
    Cleans up expired entries opportunistically on each mint so the
    dict can't grow without bound."""
    tok = _secrets.token_hex(16)
    now = int(time.time())
    expires = now + _TOKEN_TTL_SECONDS
    with _token_lock:
        # Prune expired entries first.
        stale = [t for t, v in _confirm_tokens.items() if v.get("expires_at", 0) < now]
        for t in stale:
            _confirm_tokens.pop(t, None)
        _confirm_tokens[tok] = {
            "user_id":      user_id,
            "purpose_hash": purpose_hash,
            "expires_at":   expires,
            "used":         False,
        }
    return tok, expires


def _consume_token(token: str, user_id: int | None, purpose_hash: str) -> str | None:
    """Validate + consume a token in one atomic step. Returns None on
    success; a short error string otherwise (so the route can surface
    a precise reason to the operator)."""
    now = int(time.time())
    with _token_lock:
        # Phase 13 — prune expired entries on every consume so the
        # dict doesn't accumulate stale tokens during long idle
        # periods between mints. Cheap (≤ a few hundred entries) and
        # symmetric with the prune-on-mint path.
        _res_prune_expired_tokens(_confirm_tokens, now)

        entry = _confirm_tokens.get(token)
        if not entry:
            return "Unknown or already-used token"
        if entry.get("used"):
            return "Token already used"
        if entry.get("expires_at", 0) < now:
            _confirm_tokens.pop(token, None)
            return "Token expired (60s window)"
        # User binding — token issued to one user_id must be redeemed
        # by the same. Anonymous mints (user_id=None) bind to anyone
        # with the same purpose, which is fine since the auth gate
        # ahead of us already enforces admin role.
        token_user = entry.get("user_id")
        if token_user is not None and user_id is not None and token_user != user_id:
            return "Token issued to a different user"
        if entry.get("purpose_hash") != purpose_hash:
            return "Order details do not match the minted token's purpose"
        # Consume — mark used + drop the entry (single-use).
        _confirm_tokens.pop(token, None)
    return None


# ── mint_confirm_token per-kind helpers ──────────────────────────────
# Each helper validates its inputs and returns (purpose_hash, purpose_string).
# Raising HTTPException here keeps the validation logic close to the hash
# functions; the route method becomes a thin dispatcher.


# ── promote_thread helpers ────────────────────────────────────────────


def _check_promote_grammar(conditions: dict) -> None:
    """Optional grammar dry-check — log + continue when registry not loaded."""
    try:
        from backend.api.algo.agent_evaluator import validate as validate_condition
        errors = validate_condition(conditions)
        if errors:
            raise HTTPException(status_code=400,
                                detail=f"condition validation: {'; '.join(errors)}")
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"promote: skipped grammar validation: {e}")


async def _unique_slug(session, base: str) -> str:
    """Append -2, -3, … until the slug is unique in the agents table."""
    candidate = base
    n = 2
    while True:
        existing = await session.execute(select(Agent).where(Agent.slug == candidate))
        if existing.scalar_one_or_none() is None:
            return candidate
        candidate = f"{base}-{n}"
        n += 1


def _user_id(connection) -> int | None:
    payload = getattr(connection.state, "token_payload", {}) or {}
    sub = payload.get("sub")
    try:
        return int(sub) if sub is not None else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# _res_* helpers extracted to keep route-method CC ≤ 10
# ---------------------------------------------------------------------------

async def _res_mcp_audit(
    tool: str,
    user_id: int | None,
    args_redacted: dict,
    result_status: str,
    result_summary: str,
    request_id: str,
) -> None:
    """Shared audit-enqueue wrapper used by all gated MCP routes.

    Swallows enqueue errors so a queue hiccup never blocks the response.
    Extracted so each route's _audit closure can delegate here instead of
    duplicating try/except logic, reducing CC in every caller."""
    try:
        await mcp_audit_queue.enqueue(
            tool=tool,
            user_id=user_id,
            args_redacted=args_redacted,
            result_status=result_status,
            result_summary=result_summary[:1024],
            request_id=request_id,
        )
    except Exception as e:
        logger.warning(f"mcp_audit enqueue failed: {e}")


def _res_apply_audit_filters(q, tool, status, request_id, since) -> Any:
    """Apply all optional WHERE clauses for list_audit and return the
    filtered query. Extracted from list_audit to reduce CC there."""
    if tool:
        q = q.where(McpAudit.tool == tool.strip())
    if status:
        q = q.where(McpAudit.result_status == status.strip().lower())
    if request_id:
        q = q.where(McpAudit.request_id == request_id.strip())
    if since:
        try:
            since_dt = datetime.fromisoformat(since)
            q = q.where(McpAudit.created_at >= since_dt)
        except (TypeError, ValueError):
            logger.debug(f"audit: ignoring bad `since` value: {since!r}")
    return q


async def _res_cancel_live(
    oid: str,
    acct: str,
    data: Any,
    request_id: str,
    user_id: int | None,
    audit_fn: Any,
    request: Any,
) -> "SimpleOrderResponse":
    """Execute the live-mode branch of cancel_order and return the response.

    Extracted from cancel_order to reduce CC there."""
    from backend.api.routes.orders import OrdersController
    try:
        ctrl = OrdersController(owner=None)
        res = await OrdersController.cancel_order.fn(
            ctrl,
            order_id=oid, request=request,
            account=acct, variety=data.variety,
        )
    except HTTPException as e:
        await audit_fn("error", f"{e.status_code}: {e.detail}")
        raise
    except Exception as e:
        await audit_fn("error", f"unexpected: {e}")
        logger.exception("MCP cancel_order: underlying handler raised")
        raise internal_http_error(e, context="lab")

    await audit_fn("ok", f"order_id={res.order_id}")
    logger.info(f"MCP cancel_order (live) OK: user={user_id} order_id={res.order_id} acct={acct}")

    try:
        from backend.shared.helpers.utils import mask_account
        _mcp_ping(
            f"MCP CANCEL [LIVE] order_id={res.order_id}\n"
            f"acct={mask_account(acct) if acct else acct}\n"
            f"request_id={_audit_link_html(request_id)} · user_id={user_id or '-'}"
        )
    except Exception as e:
        logger.warning(f"MCP cancel_order Telegram ping failed: {e}")

    return SimpleOrderResponse(order_id=res.order_id, detail="cancelled (live)")


async def _res_cancel_paper(
    oid: str,
    acct: str,
    request_id: str,
    user_id: int | None,
    audit_fn: Any,
) -> "SimpleOrderResponse":
    """Execute the paper-mode branch of cancel_order and return the response.

    Raises HTTPException on any error (400 for bad id, 404 for not found,
    500 for engine crash). Extracted from cancel_order to reduce CC there."""
    try:
        algo_order_id = int(oid)
    except (TypeError, ValueError):
        await audit_fn("error", "paper cancel: order_id must be an integer AlgoOrder.id")
        raise HTTPException(status_code=400,
            detail="For paper cancel, order_id must be the integer AlgoOrder.id")
    try:
        from backend.api.algo.paper import get_prod_paper_engine
        engine = get_prod_paper_engine()
        # Sprint 2a fix — explicitly tag this as the genuine MCP-initiated
        # cancel path so the event log says "via MCP" here and only here,
        # not for the ordinary operator Kill button (orders.py's
        # _rco_kill_paper_mode, which uses the "operator" default).
        ok = engine.cancel_paper_order(algo_order_id, source="mcp")
    except Exception as e:
        await audit_fn("error", f"paper engine raised: {e}")
        logger.exception("MCP paper cancel raised")
        raise internal_http_error(e, context="lab")
    if not ok:
        await audit_fn("error", f"no OPEN paper order with id={algo_order_id}")
        raise HTTPException(status_code=404,
            detail=f"No OPEN paper order with AlgoOrder.id={algo_order_id}")
    await audit_fn("ok", f"paper order_id={algo_order_id} CANCELLED")
    logger.info(f"MCP cancel_order (paper) OK: user={user_id} id={algo_order_id} acct={acct}")
    try:
        from backend.shared.helpers.utils import mask_account
        _mcp_ping(
            f"MCP CANCEL [PAPER] AlgoOrder.id={algo_order_id}\n"
            f"acct={mask_account(acct) if acct else acct}\n"
            f"request_id={_audit_link_html(request_id)} · user_id={user_id or '-'}"
        )
    except Exception as e:
        logger.warning(f"MCP cancel_order (paper) Telegram ping failed: {e}")
    return SimpleOrderResponse(order_id=oid, detail="cancelled (paper)")


# `_res_resolve_template_slug` removed (Bracket/Template-GTT removal,
# T3.6, 2026-11) — it resolved an optional place_order `template_slug`
# to a `template_id`. Slug resolution itself was already a no-op since
# T3.1 (it called `template_attach.load_template_for_slug_or_id`,
# deleted along with `backend/api/algo/template_attach.py`), and the
# `template_slug` parameter it resolved no longer exists anywhere on
# `PlaceOrderRequest`/`MintTokenRequest` as of this sub-sprint.


def _res_place_telegram_ping(
    acct: str, side: str, qty: int, sym: str,
    data: Any, res: Any, request_id: str, user_id: int | None,
) -> None:
    """Send the Telegram ping after a successful MCP place_order.

    Extracted from place_order to reduce CC there. Swallows all exceptions."""
    try:
        from backend.shared.helpers.utils import mask_account
        price_chunk = (
            f" @₹{data.price:g}" if data.price else
            (f" trig=₹{data.trigger_price:g}" if data.trigger_price else "")
        )
        mode_pill = f"[{res.mode.upper()}]" if res.mode else "[?]"
        # Account masked (2026-10 audit fix) — matches the masking
        # convention every other correctly-masked alert path already uses.
        masked_acct = mask_account(acct) if acct else acct
        tg_msg = (
            f"MCP {mode_pill} {side} {qty} {sym}{price_chunk}\n"
            f"acct={masked_acct} · order_id={res.order_id} · "
            f"status={res.status}\n"
            f"request_id={_audit_link_html(request_id)} · user_id={user_id or '-'}"
        )
        _mcp_ping(tg_msg)
    except Exception as e:
        logger.warning(f"MCP place_order Telegram ping failed: {e}")


def _mcp_ping(tg_html: str) -> None:
    """Record an MCP audit ping. The event agent sends it to Telegram.

    2026-11-08 audit fix (item 3) — header/timestamp construction moved
    OUT of this producer and into the renderer
    (`event_agents.py:_render_mcp_ping`), matching every other
    renderer's convention. This function used to call
    `format_notification_header(None, None)` directly, which fabricated
    "Agent: manual" — a tool call made through MCP is an
    external-client-triggered PROCESS event, not a manual operator
    action; there's no agent concept to resolve here either. The
    renderer now classifies it `source_type="process",
    source_name="MCP"`.

    2026-10 plain-text reversal — `tg_html` (despite the parameter name,
    kept for call-site stability) is plain text; no markup to escape.

    `tg_html` must already have any `acct=` account code masked
    (`mask_account`) by its caller before reaching here — this function
    does not scrub the body itself. All 6 call sites (place, cancel live,
    cancel paper, modify paper, modify live, agent activate/deactivate —
    the last carries no account) mask at the call site as of the 2026-10
    notification-masking audit; `_mcp_ping` itself stays a thin
    pass-through."""
    logger.info("MCP ping", extra={
        "tags": ["mcp", "alert"], "alert_event": "mcp_ping", "body": tg_html,
        "source_type": "process", "source_name": "MCP",
    })


def _res_agent_status_telegram_ping(
    verb: str, slug: str, new_status: str, request_id: str,
    user_id: int | None, action: str,
) -> None:
    """Send the Telegram ping for MCP activate/deactivate. Swallows exceptions.

    Extracted from _agent_status_change to remove the try/except from that
    method's CC count."""
    try:
                _mcp_ping(
            f"MCP {verb} agent={slug} → status={new_status}\n"
            f"request_id={_audit_link_html(request_id)} · user_id={user_id or '-'}"
        )
    except Exception as e:
        logger.warning(f"MCP {action}_agent Telegram ping failed: {e}")


async def _res_flip_agent_status_db(
    slug: str, new_status: str, request: Request,
) -> None:
    """Flip an agent's status column in the DB. Raises HTTPException 404 if
    the slug doesn't exist, 500 on unexpected DB error. Extracted from
    _agent_status_change to reduce CC there.

    Wave 1/W5 RBAC fix (2026-12-06) — runs the SAME ownership/capability
    check `routes/agents.py`'s REST activate/deactivate routes run
    (`_age_check_mutation_auth`), via a function-local import (avoids a
    module-level circular import between `agents.py` and `lab.py`).
    Previously this flipped ANY agent's status for ANY caller holding
    `use_mcp_tools` (designated or trader) with zero ownership check —
    a `trader` could deactivate (or activate) another trader's agent,
    or a built-in risk guard, through the MCP tool. Deliberately does
    NOT route through `routes/agents.py:_age_set_status` itself — that
    would start re-arming `preamble_fired_at`/`preamble_alert_last_
    fired_at` on an MCP-initiated activation, a behaviour change outside
    this fix's scope (flagged as a residual, not applied here); only
    the shared AUTH CHECK is reused, not the full state-flip body.
    `allow_disable_any` is passed for a deactivate (`new_status ==
    "inactive"`) only, mirroring the REST route's `cap_guard_any`
    scope — `use_mcp_tools` itself excludes `risk` entirely today, so
    this is a no-op in practice until/unless that cap ever widens, but
    it keeps the two deactivate paths' semantics identical regardless."""
    from backend.api.routes.agents import _age_check_mutation_auth
    async with async_session() as s:
        agent = (await s.execute(
            select(Agent).where(Agent.slug == slug)
        )).scalar_one_or_none()
        if not agent:
            raise HTTPException(status_code=404, detail=f"Agent '{slug}' not found")
        await _age_check_mutation_auth(
            s, request, agent, allow_disable_any=(new_status == "inactive"),
        )
        agent.status = new_status
        await s.commit()


async def _res_apply_agent_update_db(
    slug: str, filtered: dict, request: Request,
) -> str:
    """Apply whitelisted field updates to an Agent row and return its
    current status string. Raises HTTPException 404/500. Extracted from
    update_agent to reduce CC there.

    Wave 1/W5 RBAC fix (2026-12-06) — see `_res_flip_agent_status_db`'s
    docstring immediately above for the full rationale; identical
    pattern here."""
    from backend.api.routes.agents import _age_check_mutation_auth
    async with async_session() as s:
        agent = (await s.execute(
            select(Agent).where(Agent.slug == slug)
        )).scalar_one_or_none()
        if not agent:
            raise HTTPException(status_code=404, detail=f"Agent '{slug}' not found")
        await _age_check_mutation_auth(s, request, agent)
        for key, val in filtered.items():
            setattr(agent, key, val)
        await s.commit()
        await s.refresh(agent)
        return agent.status


async def _td_existing_token_names() -> set[tuple[str, str, str]]:
    """Every `(grammar_kind, token_kind, token.lower())` triple already
    in `grammar_tokens` — ACTIVE AND INACTIVE, matching Wave 2's own
    `create_token` uniqueness pre-flight (`routes/grammar.py`), which
    has no `is_active` filter either. `agent_ai.draft_token_from_prompt`
    does no DB I/O itself (mirrors `draft_agent_from_prompt`'s
    draft-only/caller-persists split) — this is the one place that
    query lives, for the one route that needs it."""
    async with async_session() as s:
        rows = (await s.execute(
            select(GrammarToken.grammar_kind, GrammarToken.token_kind, GrammarToken.token)
        )).all()
    return {(gk, tk, (tok or "").lower()) for gk, tk, tok in rows}


async def _mcp_modify_paper(
    oid: str,
    qty: int,
    data: "ModifyOrderRequest",
    acct: str,
    chunks: str,
    request_id: str,
    user_id: int | None,
    audit_fn: Any,
) -> "SimpleOrderResponse":
    """Execute the paper-mode branch of modify_order and return the response."""
    try:
        algo_order_id = int(oid)
    except (TypeError, ValueError):
        await audit_fn("error", "paper modify: order_id must be an integer AlgoOrder.id")
        raise HTTPException(status_code=400,
            detail="For paper modify, order_id must be the integer AlgoOrder.id")
    try:
        from backend.api.algo.paper import get_prod_paper_engine
        engine = get_prod_paper_engine()
        ok = engine.modify_paper_order(
            algo_order_id,
            new_qty=qty if qty else None,
            new_price=data.price,
            new_trigger=data.trigger_price,
            new_order_type=data.order_type if data.order_type != "LIMIT" else None,
        )
    except Exception as e:
        await audit_fn("error", f"paper engine raised: {e}")
        logger.exception("MCP paper modify raised")
        raise internal_http_error(e, context="lab")
    if not ok:
        await audit_fn("error", f"no OPEN paper order matching id={algo_order_id} or no fields changed")
        raise HTTPException(status_code=404,
            detail=f"No OPEN paper order with AlgoOrder.id={algo_order_id} (or no fields changed)")
    await audit_fn("ok", f"paper order_id={algo_order_id} modified")
    logger.info(f"MCP modify_order (paper) OK: user={user_id} id={algo_order_id} acct={acct}")
    try:
        from backend.shared.helpers.utils import mask_account
        _mcp_ping(
            f"MCP MODIFY [PAPER] AlgoOrder.id={algo_order_id}\n"
            f"acct={mask_account(acct) if acct else acct} · {chunks}\n"
            f"request_id={_audit_link_html(request_id)} · user_id={user_id or '-'}"
        )
    except Exception as e:
        logger.warning(f"MCP modify_order (paper) Telegram ping failed: {e}")
    return SimpleOrderResponse(order_id=oid, detail="modified (paper)")


async def _mcp_modify_live(
    oid: str,
    qty: int,
    data: "ModifyOrderRequest",
    acct: str,
    chunks: str,
    request_id: str,
    user_id: int | None,
    audit_fn: Any,
    request: Any,
) -> "SimpleOrderResponse":
    """Execute the live-mode branch of modify_order and return the response."""
    from backend.api.routes.orders import OrdersController
    from backend.api.schemas import ModifyOrderRequest as TicketModifyRequest

    modify_req = TicketModifyRequest(
        account=acct,
        quantity=qty if qty else None,
        price=data.price,
        order_type=data.order_type,
        trigger_price=data.trigger_price,
        validity=data.validity,
        variety=data.variety,
    )
    try:
        ctrl = OrdersController(owner=None)
        res = await OrdersController.modify_order.fn(
            ctrl, order_id=oid, data=modify_req, request=request,
        )
    except HTTPException as e:
        await audit_fn("error", f"{e.status_code}: {e.detail}")
        raise
    except Exception as e:
        await audit_fn("error", f"unexpected: {e}")
        logger.exception("MCP modify_order: underlying handler raised")
        raise internal_http_error(e, context="lab")

    await audit_fn("ok", f"order_id={res.order_id}")
    logger.info(f"MCP modify_order (live) OK: user={user_id} order_id={res.order_id} acct={acct}")
    try:
        from backend.shared.helpers.utils import mask_account
        _mcp_ping(
            f"MCP MODIFY [LIVE] order_id={res.order_id}\n"
            f"acct={mask_account(acct) if acct else acct} · {chunks}\n"
            f"request_id={_audit_link_html(request_id)} · user_id={user_id or '-'}"
        )
    except Exception as e:
        logger.warning(f"MCP modify_order Telegram ping failed: {e}")
    return SimpleOrderResponse(order_id=res.order_id, detail="modified (live)")


# ── Controller ────────────────────────────────────────────────────────

class ResearchController(Controller):
    """Research workspace: threads, drafts, and the request-box chat."""
    path = "/api/research"
    # Reads use `view_research` (includes demo for the showcase tour).
    # Mutations use `manage_research_threads` (designated/trader). Chat is
    # `use_research_chat` (designated only).

    @get("/threads", guards=[cap_guard("view_research")])
    async def list_threads(self, symbol: str | None = None, limit: int = 100) -> list[ThreadSummary]:
        async with async_session() as s:
            q = select(ResearchThread).order_by(ResearchThread.updated_at.desc())
            if symbol:
                q = q.where(ResearchThread.symbol == symbol.upper())
            q = q.limit(max(1, min(500, limit)))
            rows = (await s.execute(q)).scalars().all()
        return [_to_summary(r) for r in rows]

    @get("/threads/{thread_id:int}", guards=[cap_guard("view_research")])
    async def get_thread(self, thread_id: int) -> ThreadInfo:
        async with async_session() as s:
            row = (await s.execute(
                select(ResearchThread).where(ResearchThread.id == thread_id)
            )).scalar_one_or_none()
        if not row:
            raise HTTPException(status_code=404, detail=f"Thread {thread_id} not found")
        return _to_info(row)

    @post("/threads", guards=[cap_guard("manage_research_threads")])
    async def create_thread(self, data: ThreadCreate, request: Request) -> ThreadInfo:
        sym = (data.symbol or "").upper().strip()
        if not sym:
            raise HTTPException(status_code=400, detail="symbol is required")
        if data.confidence not in _VALID_CONF:
            raise HTTPException(status_code=400,
                                detail=f"confidence must be one of {sorted(_VALID_CONF)}")
        # Auto-title via Gemini Flash free tier when title is blank.
        # Defensive: the helper falls back to a deterministic stub if
        # genai is disabled / SDK missing / quota exhausted / parse
        # fails, so this never blocks thread creation.
        title = (data.title or "").strip()
        if not title:
            try:
                from backend.shared.helpers.genai_helpers import auto_title
                title = auto_title(sym, data.thesis_text)
            except Exception as e:
                logger.warning(f"auto_title raised (using stub): {e}")
                title = f"{sym} research"
        async with async_session() as s:
            row = ResearchThread(
                symbol=sym,
                title=title[:256],
                thesis_text=data.thesis_text,
                confidence=data.confidence,
                transcript=data.transcript or [],
                created_by_user_id=_user_id(request),
            )
            s.add(row)
            await s.commit()
            await s.refresh(row)
        logger.info(f"research thread created: id={row.id} sym={sym}")
        return _to_info(row)

    @patch("/threads/{thread_id:int}", guards=[cap_guard("manage_research_threads")])
    async def update_thread(self, thread_id: int, data: ThreadUpdate) -> ThreadInfo:
        async with async_session() as s:
            row = (await s.execute(
                select(ResearchThread).where(ResearchThread.id == thread_id)
            )).scalar_one_or_none()
            if not row:
                raise HTTPException(status_code=404, detail=f"Thread {thread_id} not found")
            if data.title is not None:
                row.title = data.title[:256]
            if data.thesis_text is not None:
                row.thesis_text = data.thesis_text
            if data.confidence is not None:
                if data.confidence not in _VALID_CONF:
                    raise HTTPException(status_code=400,
                                        detail=f"confidence must be one of {sorted(_VALID_CONF)}")
                row.confidence = data.confidence
            if data.transcript is not None:
                row.transcript = data.transcript
            if data.draft_agent_id is not None:
                row.draft_agent_id = data.draft_agent_id
            row.updated_at = datetime.utcnow()
            await s.commit()
            await s.refresh(row)
        return _to_info(row)

    @delete("/threads/{thread_id:int}", status_code=204, guards=[cap_guard("manage_research_threads")])
    async def delete_thread(self, thread_id: int) -> None:
        async with async_session() as s:
            result = await s.execute(
                sa_delete(ResearchThread).where(ResearchThread.id == thread_id)
            )
            await s.commit()
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail=f"Thread {thread_id} not found")

    @post("/threads/{thread_id:int}/promote", guards=[cap_guard("manage_research_threads")])
    async def promote_thread(self, thread_id: int, data: PromoteRequest, request: Request) -> DraftInfo:
        """Promote a research thread into an inactive draft Agent.

        Creates a new agent row with status=inactive, sets
        thread.draft_agent_id = agent.id, returns the joined view. If
        the thread already has a draft_agent_id, returns 409 — operator
        must un-link first to avoid silently overwriting.

        Industry-standard safety: the agent ships INACTIVE and PAPER
        (trade_mode=paper) regardless of what the caller asks. Operator
        must explicitly flip status + trade_mode on /agents — this
        endpoint cannot create an active or live agent.
        """
        _validate_promote_request(data)
        # Optional grammar dry-check — surface a precise error if the
        # condition tree references unknown tokens. Keeps the operator
        # from landing a broken draft in the Drafts tab.
        _check_promote_grammar(data.conditions)
        lifespan_type, lifespan_max_fires, lifespan_expires_at = _parse_lifespan(data)

        async with async_session() as s:
            thread = (await s.execute(
                select(ResearchThread).where(ResearchThread.id == thread_id)
            )).scalar_one_or_none()
            if not thread:
                raise HTTPException(status_code=404, detail=f"Thread {thread_id} not found")
            if thread.draft_agent_id:
                raise HTTPException(status_code=409,
                    detail=f"Thread already promoted to agent #{thread.draft_agent_id}")

            base = _slugify(f"{thread.symbol}-{data.name}")[:48]
            slug = await _unique_slug(s, base)

            # Wave 1/W5 RBAC fix (2026-12-06) — same owner-stamping rule
            # as `agents.py:create_agent`/`_cmd_ai_create`: a trader's
            # own promoted-draft agent is owned by them.
            from backend.api.rbac import normalise_role, resolve_role_from_connection
            from backend.api.routes.agents import _age_resolve_actor_user_id
            owner_role = normalise_role(resolve_role_from_connection(request))
            owner_user_id = (
                await _age_resolve_actor_user_id(s, request)
                if owner_role == "trader" else None
            )

            agent = _build_agent(
                data, slug, thread.id, thread.symbol,
                lifespan_type, lifespan_max_fires, lifespan_expires_at,
                owner_user_id=owner_user_id,
            )
            s.add(agent)
            await s.flush()           # populate agent.id
            thread.draft_agent_id = agent.id
            await s.commit()
            await s.refresh(thread)
            await s.refresh(agent)

        logger.info(
            f"research thread #{thread.id} promoted → agent #{agent.id} "
            f"slug={slug!r} (status=inactive, trade_mode=paper)"
        )
        return DraftInfo(
            thread_id=thread.id,
            symbol=thread.symbol,
            title=thread.title or "",
            confidence=thread.confidence or "unsure",
            thesis_text=thread.thesis_text,
            agent_id=agent.id,
            agent_slug=agent.slug,
            agent_name=agent.name,
            agent_status=agent.status,
            agent_scope=agent.scope,
            agent_schedule=agent.schedule,
            agent_cooldown=int(agent.cooldown_minutes or 0),
            agent_trade_mode=agent.trade_mode,
            created_at=thread.created_at.isoformat() if thread.created_at else "",
            updated_at=thread.updated_at.isoformat() if thread.updated_at else "",
        )

    @get("/drafts", guards=[cap_guard("view_research")])
    async def list_drafts(self, limit: int = 200) -> list[DraftInfo]:
        """Threads with a linked draft Agent that's still inactive.

        Activating an agent on /agents naturally graduates it out of
        this list — no manual cleanup needed."""
        async with async_session() as s:
            rows = (await s.execute(
                select(ResearchThread, Agent)
                .join(Agent, Agent.id == ResearchThread.draft_agent_id)
                .where(ResearchThread.draft_agent_id.is_not(None))
                .where(Agent.status == "inactive")
                .order_by(ResearchThread.updated_at.desc())
                .limit(max(1, min(500, limit)))
            )).all()
        return [
            DraftInfo(
                thread_id=t.id, symbol=t.symbol, title=t.title or "",
                confidence=t.confidence or "unsure",
                thesis_text=t.thesis_text,
                agent_id=a.id, agent_slug=a.slug, agent_name=a.name,
                agent_status=a.status, agent_scope=a.scope,
                agent_schedule=a.schedule,
                agent_cooldown=int(a.cooldown_minutes or 0),
                agent_trade_mode=a.trade_mode,
                created_at=t.created_at.isoformat() if t.created_at else "",
                updated_at=t.updated_at.isoformat() if t.updated_at else "",
            )
            for (t, a) in rows
        ]

    @post("/chat", status_code=200, guards=[cap_guard("use_research_chat")])
    async def lab_chat(self, data: ChatRequest, request: Request) -> ChatResponse:
        """Answer a Lab-page request with Claude Code (`claude -p`).

        Read-only RamboQuant MCP tools only; subscription auth via
        CLAUDE_CODE_OAUTH_TOKEN. One request at a time, 120 s timeout.
        Validation, 503/502/504 mapping live in `run_lab_chat`."""
        payload = getattr(request.state, "token_payload", None) or {}
        username = str(payload.get("sub") or "unknown")
        result = await run_lab_chat(data.message, username=username)
        return ChatResponse(reply=result.reply, duration_ms=result.duration_ms)


class McpController(Controller):
    """MCP tools and their audit: confirm-token mint, gated order and agent
    mutations, and the forensic audit trail."""
    path = "/api/mcp"
    # Audit reads use `view_audit`. Confirm-token mint uses
    # `manage_research_threads`. MCP write actions use `use_mcp_tools`
    # (designated/trader) — already gated by confirm-token besides the cap check.


    @get("/audit", guards=[cap_guard("view_audit")])
    async def list_audit(
        self,
        tool:       str | None = None,
        status:     str | None = None,
        since:      str | None = None,
        request_id: str | None = None,
        limit:      int = 200,
    ) -> list[AuditRow]:
        """Forensic trail for the MCP page's Audit tab. Returns
        mcp_audit rows in reverse-chronological order. Args are
        already redacted (token material is never persisted), so
        every admin can see this without leaking authorisation state.

        Args:
            tool:       Optional filter — e.g. 'place_order'.
            status:     Optional filter — 'ok' / 'denied' / 'error'.
            since:      Optional ISO datetime — only return rows with
                        created_at >= since. Bad input silently ignored.
            request_id: Optional exact-match — used by the Telegram
                        deep-link to surface ONE specific row.
            limit:      Max rows (default 200, max 1000).
        """
        async with async_session() as s:
            q = select(McpAudit).order_by(McpAudit.created_at.desc())
            q = _res_apply_audit_filters(q, tool, status, request_id, since)
            q = q.limit(max(1, min(1000, int(limit or 200))))
            rows = (await s.execute(q)).scalars().all()
        return [
            AuditRow(
                id=r.id, tool=r.tool, user_id=r.user_id,
                args_redacted=r.args_redacted or {},
                result_status=r.result_status,
                result_summary=r.result_summary or "",
                request_id=r.request_id,
                created_at=r.created_at.isoformat() if r.created_at else "",
            )
            for r in rows
        ]

    # ── Phase 3 — confirm-token mint + gated place_order ──────────────

    @post("/confirm-token", guards=[cap_guard("manage_research_threads")])
    async def mint_confirm_token(self, data: MintTokenRequest, request: Request) -> MintTokenResponse:
        """Operator-only — mint a single-use 60s token that authorises
        ONE specific MCP place_order call. The LLM cannot call this
        endpoint via MCP (no MCP tool wraps it); only the MCP page UI
        does. The operator copies the returned token + pastes into
        Claude Code, which then passes it to place_order along with
        the IDENTICAL order details. The purpose hash binds the token
        to the exact order so it can't be swapped for a different
        symbol / side / qty.

        Industry analog: Composer.trade's "Deploy" click + IBKR
        TraderGPT's per-trade confirm. The token-based variant scales
        cleanly to multi-step LLM chains (LLM calls place_order
        without needing a UI round-trip mid-conversation, as long as
        the operator pre-minted the token)."""
        kind       = (data.kind or "place").lower().strip()
        acct       = (data.account or "").strip()
        order_type = (data.order_type or "LIMIT").upper().strip()
        qty        = int(data.quantity or 0)
        oid        = (data.order_id or "").strip()
        agent_slug = (data.agent_slug or "").strip()

        if kind not in _MINT_KIND_WHITELIST:
            raise HTTPException(status_code=400,
                detail="kind must be place, cancel, modify, activate, deactivate, or update")
        if kind in _ORDER_KINDS and not acct:
            raise HTTPException(status_code=400, detail="account is required")

        ph, purpose = _res_mint_dispatch(kind, data, acct, qty, oid, order_type, agent_slug)
        token, expires = _mint_token(_user_id(request), ph)
        now = int(time.time())
        logger.info(
            f"confirm-token minted: user={_user_id(request)} kind={kind} "
            f"purpose={purpose!r} ttl={_TOKEN_TTL_SECONDS}s"
        )
        return MintTokenResponse(
            token=token,
            expires_at=expires,
            expires_in=max(0, expires - now),
            purpose=purpose,
            purpose_hash=ph,
        )

    @post("/place-order", guards=[cap_guard("use_mcp_tools")])
    async def place_order(self, data: PlaceOrderRequest, request: Request) -> PlaceOrderResponse:
        """Gated order placement — requires a valid confirm token minted
        from /confirm-token. The MCP place_order tool calls this. Every
        call (success or failure) is recorded in the mcp_audit table.

        Mode resolution is delegated to the ticket pipeline
        (`/api/orders/ticket`, `orders_place.py`): on dev, mode='live' is
        refused and other modes resolve to the active dev session (shadow
        or paper); on prod, non-live modes are refused and mode='live'
        places a real order only while HALT is off."""
        # Compute purpose hash from the LLM's payload first — the
        # validator checks this against the token's stored hash.
        acct, sym, side, qty, order_type, mode = _res_normalize_place_inputs(data)
        ph = _purpose_hash_place(acct, sym, side, qty, order_type, mode,
                                 data.price, data.trigger_price)

        # Redact + persist the call before doing anything risky.
        request_id = _secrets.token_hex(6)
        user_id = _user_id(request)

        _place_args = {
            "account": acct, "tradingsymbol": sym, "side": side,
            "quantity": qty, "mode": mode, "order_type": order_type,
            "price": data.price, "trigger_price": data.trigger_price,
            "had_token": bool(data.confirm_token),
        }

        async def _audit(status_: str, summary: str) -> None:
            await _res_mcp_audit("place_order", user_id, _place_args,
                                 status_, summary, request_id)

        # Token gate.
        err = _consume_token(data.confirm_token or "", user_id, ph)
        if err:
            await _audit("denied", err)
            raise HTTPException(status_code=403, detail=f"Confirm token: {err}")

        # Forward to the existing ticket pipeline. Reusing the route
        # function keeps the validation / mode resolution / paper-engine
        # registration / Kite call all in one place.
        from backend.api.routes.orders import OrdersController

        ticket = _res_make_place_ticket(
            mode, side, sym, qty, data, acct, order_type,
            request_id,
        )
        try:
            ctrl = OrdersController(owner=None)
            # `.fn(ctrl, ...)` — bypass the @post route-handler wrapper.
            # The Phase-3 place_order path landed before this bug was
            # spotted; switching to `.fn` keeps the live mode functional.
            res = await OrdersController.ticket_order.fn(
                ctrl, data=ticket, request=request,
            )
        except HTTPException as e:
            await _audit("error", f"{e.status_code}: {e.detail}")
            raise
        except Exception as e:
            await _audit("error", f"unexpected: {e}")
            logger.exception("MCP place_order: ticket pipeline raised")
            raise internal_http_error(e, context="lab")

        await _audit(
            "ok",
            f"order_id={res.order_id} mode={res.mode} status={res.status}",
        )
        logger.info(
            f"MCP place_order OK: user={user_id} order_id={res.order_id} "
            f"mode={res.mode} {side} {qty} {sym} acct={acct}"
        )

        # Phase 3c — Telegram ping (swallows exceptions).
        _res_place_telegram_ping(acct, side, qty, sym, data, res, request_id, user_id)
        return PlaceOrderResponse(
            order_id=res.order_id, mode=res.mode,
            status=res.status, detail=res.detail,
        )

    # ── Phase 4 — gated cancel + modify (same token-gate pattern) ─────

    @post("/cancel-order", guards=[cap_guard("use_mcp_tools")])
    async def cancel_order(self, data: CancelOrderRequest, request: Request) -> SimpleOrderResponse:
        """LLM-initiated cancel. Requires a confirm token minted with
        kind='cancel' for THIS (account, order_id, mode). Token cannot
        be redeemed against a different order_id, mode, or account.

        Dispatch:
          - mode='live' (default) → broker cancel via Kite
          - mode='paper'          → PaperTradeEngine.cancel_paper_order
                                     (order_id is the AlgoOrder.id int)
        """
        acct, oid, mode = _res_normalize_cancel_inputs(data)
        if not acct or not oid:
            raise HTTPException(status_code=400, detail="account and order_id are required")
        if mode not in ("paper", "live"):
            raise HTTPException(status_code=400, detail="mode must be paper or live")
        ph = _purpose_hash_cancel(acct, oid, mode)

        request_id = _secrets.token_hex(6)
        user_id = _user_id(request)

        _cancel_args = {
            "account": acct, "order_id": oid, "mode": mode,
            "variety": data.variety, "had_token": bool(data.confirm_token),
        }

        async def _audit(status_: str, summary: str) -> None:
            await _res_mcp_audit("cancel_order", user_id, _cancel_args,
                                 status_, summary, request_id)

        err = _consume_token(data.confirm_token or "", user_id, ph)
        if err:
            await _audit("denied", err)
            raise HTTPException(status_code=403, detail=f"Confirm token: {err}")

        # Dispatch by mode.
        if mode == "paper":
            return await _res_cancel_paper(oid, acct, request_id, user_id, _audit)

        # Live mode — forward to existing broker cancel handler.
        return await _res_cancel_live(oid, acct, data, request_id, user_id, _audit, request)

    @post("/modify-order", guards=[cap_guard("use_mcp_tools")])
    async def modify_order(self, data: ModifyOrderRequest, request: Request) -> SimpleOrderResponse:
        """LLM-initiated modify. Token binds (account, order_id, mode)
        PLUS the new values the LLM plans to push — bait-and-switch on
        the new price / qty after the operator approves is blocked.

        Dispatch:
          - mode='live' (default) → Kite modify_order
          - mode='paper'          → PaperTradeEngine.modify_paper_order
                                     (order_id is the AlgoOrder.id int;
                                     next chase tick uses the new values)
        """
        acct, oid, qty, otype, mode = _res_normalize_modify_inputs(data)
        if not acct or not oid:
            raise HTTPException(status_code=400, detail="account and order_id are required")
        if mode not in ("paper", "live"):
            raise HTTPException(status_code=400, detail="mode must be paper or live")
        ph = _purpose_hash_modify(acct, oid, qty, otype, data.price, data.trigger_price, mode)

        request_id = _secrets.token_hex(6)
        user_id = _user_id(request)

        _modify_args = {
            "account": acct, "order_id": oid, "mode": mode,
            "quantity": qty or None, "order_type": otype,
            "price": data.price, "trigger_price": data.trigger_price,
            "variety": data.variety, "validity": data.validity,
            "had_token": bool(data.confirm_token),
        }

        async def _audit(status_: str, summary: str) -> None:
            await _res_mcp_audit("modify_order", user_id, _modify_args,
                                 status_, summary, request_id)

        err = _consume_token(data.confirm_token or "", user_id, ph)
        if err:
            await _audit("denied", err)
            raise HTTPException(status_code=403, detail=f"Confirm token: {err}")

        chunks = _res_modify_chunks(qty, otype, data.price, data.trigger_price)

        if mode == "paper":
            return await _mcp_modify_paper(
                oid, qty, data, acct, chunks, request_id, user_id, _audit,
            )
        return await _mcp_modify_live(
            oid, qty, data, acct, chunks, request_id, user_id, _audit, request,
        )

    # ── Phase 12 — gated activate / deactivate ────────────────────────

    async def _agent_status_change(
        self, data: AgentStatusRequest, request: Request,
        *, action: str,
    ) -> AgentStatusResponse:
        """Shared body for both activate + deactivate routes — only the
        action verb differs. Token gate, audit row, Telegram ping all
        share the same shape."""
        assert action in ("activate", "deactivate")
        slug = (data.agent_slug or "").strip()
        if not slug:
            raise HTTPException(status_code=400, detail="agent_slug is required")
        ph = _purpose_hash_agent_status(action, slug)

        request_id = _secrets.token_hex(6)
        user_id = _user_id(request)

        _status_args = {"agent_slug": slug, "had_token": bool(data.confirm_token)}

        async def _audit(status_: str, summary: str) -> None:
            await _res_mcp_audit(f"{action}_agent", user_id, _status_args,
                                 status_, summary, request_id)

        err = _consume_token(data.confirm_token or "", user_id, ph)
        if err:
            await _audit("denied", err)
            raise HTTPException(status_code=403, detail=f"Confirm token: {err}")

        # Inline the agent status flip — calling AgentController's
        # @put-decorated methods directly fails ("object put can't be
        # used in 'await' expression") because Litestar wraps decorated
        # methods in route-handler objects.
        new_status, verb = _res_agent_action_labels(action)
        try:
            await _res_flip_agent_status_db(slug, new_status, request)
        except HTTPException as e:
            await _audit("error", f"{e.status_code}: {e.detail}")
            raise
        except Exception as e:
            await _audit("error", f"unexpected: {e}")
            logger.exception(f"MCP {action}_agent: status flip failed")
            raise internal_http_error(e, context="lab")

        await _audit("ok", f"agent={slug} → {new_status}")
        logger.info(
            f"MCP {action}_agent OK: user={user_id} agent={slug} "
            f"new_status={new_status}"
        )
        _res_agent_status_telegram_ping(verb, slug, new_status, request_id, user_id, action)
        return AgentStatusResponse(
            agent_slug=slug, status=new_status,
            detail=f"agent {slug!r} {action}d",
        )

    @post("/activate-agent", guards=[cap_guard("use_mcp_tools")])
    async def activate_agent(self, data: AgentStatusRequest, request: Request) -> AgentStatusResponse:
        """LLM-initiated agent activation. Requires a confirm token
        minted with kind='activate' for THIS specific agent_slug. The
        token cannot be redeemed against:
          - a different agent_slug (purpose hash binds it)
          - a deactivate request (the action verb is part of the hash)
          - twice (single-use)
        Activation is the highest-stakes write the LLM can request
        because it lets the agent fire automatically on subsequent
        ticks; the token gate makes it impossible for an LLM to flip
        an agent on without explicit per-call operator approval."""
        return await self._agent_status_change(data, request, action="activate")

    @post("/deactivate-agent", guards=[cap_guard("use_mcp_tools")])
    async def deactivate_agent(self, data: AgentStatusRequest, request: Request) -> AgentStatusResponse:
        """LLM-initiated agent deactivation. Same gate as activate.
        Lower-stakes (turns off automatic firing) but still requires
        a separate token kind so a deactivate token can't be reused
        to activate, and vice versa."""
        return await self._agent_status_change(data, request, action="deactivate")

    @post("/update-agent", guards=[cap_guard("use_mcp_tools")])
    async def update_agent(self, data: AgentUpdateRequest, request: Request) -> AgentStatusResponse:
        """LLM-initiated agent edit. Requires a confirm token minted
        with kind='update' for THIS agent_slug + THIS exact
        proposed-changes JSON. The whole canonical-JSON of changes is
        part of the purpose hash — so the LLM cannot tweak any field
        between mint and update.

        Only whitelisted fields (conditions, events, actions, scope,
        schedule, cooldown_minutes, fire_at_time, description) are
        honoured. status / trade_mode / lifespan_* are silently
        dropped — the LLM cannot flip an agent active or live via
        update_agent (that's what activate_agent's separate gate is
        for, and it never opens for trade_mode).

        For inactive drafts, delete + re-promote is still fine — this
        endpoint exists mainly for ACTIVE agents where deactivating
        first would miss alerts during the window.
        """
        slug = (data.agent_slug or "").strip()
        if not slug:
            raise HTTPException(status_code=400, detail="agent_slug is required")
        filtered = _canonical_changes(data.proposed_changes or {})
        if not filtered:
            raise HTTPException(status_code=400,
                detail=(
                    "proposed_changes must include at least one of: "
                    + ", ".join(_AGENT_UPDATE_FIELDS)
                ))
        ph = _purpose_hash_update_agent(slug, filtered)

        request_id = _secrets.token_hex(6)
        user_id = _user_id(request)

        _update_args = {
            "agent_slug": slug,
            "changed_fields": sorted(filtered.keys()),
            "had_token": bool(data.confirm_token),
        }

        async def _audit(status_: str, summary: str) -> None:
            await _res_mcp_audit("update_agent", user_id, _update_args,
                                 status_, summary, request_id)

        err = _consume_token(data.confirm_token or "", user_id, ph)
        if err:
            await _audit("denied", err)
            raise HTTPException(status_code=403, detail=f"Confirm token: {err}")

        # Apply the whitelisted fields inline (same pattern as
        # activate/deactivate — avoid the @put decorator wrapper).
        try:
            current_status = await _res_apply_agent_update_db(slug, filtered, request)
        except HTTPException as e:
            await _audit("error", f"{e.status_code}: {e.detail}")
            raise
        except Exception as e:
            await _audit("error", f"unexpected: {e}")
            logger.exception("MCP update_agent: write failed")
            raise internal_http_error(e, context="lab")

        changed_list = ", ".join(sorted(filtered.keys()))
        await _audit("ok", f"agent={slug} fields={changed_list}")
        logger.info(
            f"MCP update_agent OK: user={user_id} agent={slug} "
            f"fields=[{changed_list}]"
        )
        _res_update_agent_telegram_ping(slug, changed_list, request_id, user_id)
        return AgentStatusResponse(
            agent_slug=slug, status=current_status,
            detail=f"agent {slug!r} updated: {changed_list}",
        )

    @post("/draft-token", status_code=200, guards=[cap_guard("manage_grammar_tokens")])
    async def draft_token(self, data: TokenDraftRequest) -> TokenDraftOut:
        """Wave 3 of the "Unify DSL token registration" plan — draft a
        candidate grammar token (metric / scope / notify-channel /
        action) from an operator prompt, as a reviewable diff.

        SAFETY: this endpoint never writes a file, never imports/execs
        the drafted `resolver_source`/`test_source`, and never calls
        the Wave 2 registration endpoint (`POST /api/admin/grammar/
        tokens`). It returns plain JSON. A human reviews the draft,
        writes the two files, runs the new test, and takes it through
        the normal deploy pipeline; only AFTER that deploy does Wave 2
        register it live. See `agent_ai.TokenDraft`'s docstring for the
        full boundary.

        Gated on `manage_grammar_tokens` — the same capability Wave 2's
        own token-mutation endpoints require, since this is the
        precursor step to registering a token through them.

        The LLM call is synchronous (same as `draft_agent_from_prompt`,
        called directly from `_cmd_ai_create` in `routes/agents.py`);
        run in a worker thread here so a slow Gemini round-trip never
        blocks the event loop this process also uses for chase and
        postback handling.
        """
        from backend.api.algo.agent_ai import draft_token_from_prompt

        existing = await _td_existing_token_names()
        result = await asyncio.to_thread(
            draft_token_from_prompt,
            data.prompt,
            grammar_kind=data.grammar_kind,
            token_kind=data.token_kind,
            token=data.token,
            existing_names=existing,
        )
        return TokenDraftOut(
            draft=result.draft, errors=result.errors,
            warnings=result.warnings, why_summary=result.why_summary,
        )


# Legacy aliases: the old `/api/lab/*` paths serve the same handlers as the
# new `/api/research/*` and `/api/mcp/*` controllers above. Remove once no
# client (MCP config, saved links, scripts) calls them.
class LegacyLabResearchController(ResearchController):
    path = "/api/lab"


class LegacyLabMcpController(McpController):
    path = "/api/lab"
