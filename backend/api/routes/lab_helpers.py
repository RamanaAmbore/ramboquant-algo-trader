"""Research / MCP route pure helpers: serializers, agent-promotion builders, input normalisers and ticket builders.

Extracted verbatim from the routes facade (no behaviour change); the facade re-exports every name.
"""
from __future__ import annotations
from datetime import datetime
from typing import Any
from litestar.exceptions import HTTPException
from backend.shared.helpers.utils import resolved_deploy_branch
from backend.api.models import Agent, ResearchThread
from backend.api.routes.lab_schemas import ThreadInfo, ThreadSummary


def _to_info(row: ResearchThread) -> ThreadInfo:
    return ThreadInfo(
        id=row.id,
        symbol=row.symbol,
        title=row.title or "",
        thesis_text=row.thesis_text,
        confidence=row.confidence or "unsure",
        transcript=row.transcript or [],
        draft_agent_id=row.draft_agent_id,
        created_by_user_id=row.created_by_user_id,
        created_at=row.created_at.isoformat() if row.created_at else "",
        updated_at=row.updated_at.isoformat() if row.updated_at else "",
    )


def _to_summary(row: ResearchThread) -> ThreadSummary:
    return ThreadSummary(
        id=row.id,
        symbol=row.symbol,
        title=row.title or "",
        confidence=row.confidence or "unsure",
        draft_agent_id=row.draft_agent_id,
        transcript_len=len(row.transcript or []),
        created_at=row.created_at.isoformat() if row.created_at else "",
        updated_at=row.updated_at.isoformat() if row.updated_at else "",
    )


_VALID_CONF  = {"bull", "bear", "neutral", "unsure"}


_VALID_SCOPE = {"total", "per_account"}


def _public_base_url() -> str:
    """Best-effort public URL for THIS instance. Used to build the
    audit deep-link in Telegram pings — the link goes from the
    operator's phone straight to /admin/mcp?audit_request=<id>
    on the right host.

    Derives from deploy_branch since the API doesn't otherwise know
    its own public hostname. Operators on a different domain can
    override via backend_config.yaml::public_base_url."""
    try:
        from backend.shared.helpers.utils import config as _cfg
        override = (_cfg or {}).get("public_base_url")
        if override:
            return str(override).rstrip("/")
        branch = resolved_deploy_branch() or ""
        if branch == "main":
            return "https://ramboq.com"
    except Exception:
        pass
    return "https://dev.ramboq.com"


def _audit_link_html(request_id: str) -> str:
    """Plain-text request_id plus a bare URL to the MCP page Audit tab
    pre-filtered to THIS exact row (2026-10 plain-text reversal — the
    name is kept despite no HTML being built here any more, since
    several tests `patch.object(lab, "_audit_link_html", ...)` by this
    exact name). Telegram auto-links a bare URL in plain text, so the
    operator still gets a one-tap forensic drill-down with no markup."""
    rid = (request_id or "").strip()
    if not rid:
        return ""
    href = f"{_public_base_url()}/admin/mcp?audit_request={rid}"
    return f"{rid} {href}"


def _validate_promote_request(data: "PromoteRequest") -> None:
    """Raise 400 if the PromoteRequest fields are not well-formed."""
    if not data.name or not data.name.strip():
        raise HTTPException(status_code=400, detail="name is required")
    if data.scope not in _VALID_SCOPE:
        raise HTTPException(status_code=400,
                            detail=f"scope must be one of {sorted(_VALID_SCOPE)}")
    if not isinstance(data.conditions, dict) or not data.conditions:
        raise HTTPException(status_code=400, detail="conditions must be a non-empty dict")


def _parse_lifespan(data: "PromoteRequest") -> tuple[str, int | None, datetime | None]:
    """Parse + validate lifespan fields. Returns (lifespan_type, max_fires, expires_at)."""
    lifespan_type = (data.lifespan_type or "persistent").lower().strip()
    if lifespan_type not in ("persistent", "one_shot", "n_fires", "until_date"):
        raise HTTPException(status_code=400,
            detail="lifespan_type must be one of persistent, one_shot, n_fires, until_date")

    lifespan_max_fires: int | None = data.lifespan_max_fires
    if lifespan_type == "n_fires":
        if not lifespan_max_fires or int(lifespan_max_fires) < 1:
            raise HTTPException(status_code=400,
                detail="lifespan_max_fires (≥ 1) is required when lifespan_type='n_fires'")
    else:
        lifespan_max_fires = None

    lifespan_expires_at: datetime | None = None
    if lifespan_type == "until_date":
        if not data.lifespan_expires_at:
            raise HTTPException(status_code=400,
                detail="lifespan_expires_at (ISO datetime) is required when lifespan_type='until_date'")
        try:
            lifespan_expires_at = datetime.fromisoformat(data.lifespan_expires_at)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400,
                detail=f"lifespan_expires_at must be ISO format, got {data.lifespan_expires_at!r}")

    return lifespan_type, lifespan_max_fires, lifespan_expires_at


def _build_agent(data: "PromoteRequest", slug: str, thread_id: int,
                 thread_symbol: str,
                 lifespan_type: str, lifespan_max_fires: int | None,
                 lifespan_expires_at: "datetime | None",
                 owner_user_id: int | None = None) -> "Agent":
    """Construct an Agent row from validated promote inputs (not yet added to session).

    `owner_user_id` (Wave 1/W5 RBAC fix, 2026-12-06) — missed in the
    original fix: `promote_thread` is a SECOND trader-reachable agent
    creation path (`manage_research_threads` also admits `trader`), so
    without this the trader who just promoted their own thread into a
    draft agent could never activate/edit/delete it afterward — the new
    row would be born "unowned" and refused like any other legacy row.
    Default `None` keeps every pre-existing call/test unaffected."""
    description = (
        data.description.strip()[:1024] if data.description
        else f"Promoted from research thread #{thread_id} ({thread_symbol})"
    )
    return Agent(
        slug=slug,
        name=data.name.strip()[:128],
        description=description,
        conditions=data.conditions,
        events=data.events,
        actions=data.actions,
        scope=data.scope,
        schedule=data.schedule,
        cooldown_minutes=max(1, int(data.cooldown_minutes or 30)),
        debounce_minutes=max(0, int(data.debounce_minutes or 0)),
        status="inactive",
        trade_mode="paper",
        lifespan_type=lifespan_type,
        lifespan_max_fires=lifespan_max_fires,
        lifespan_expires_at=lifespan_expires_at,
        tags=list(data.tags or []),
        blackout_windows=list(data.blackout_windows or []),
        owner_user_id=owner_user_id,
    )


def _slugify(s: str) -> str:
    """Lower-kebab-case, ascii-safe. Used for auto-generating an Agent
    slug from a thread + name pair when the LLM doesn't supply one."""
    out = []
    prev_dash = True
    for ch in (s or "").lower():
        if ch.isalnum():
            out.append(ch)
            prev_dash = False
        elif not prev_dash:
            out.append("-")
            prev_dash = True
    return "".join(out).strip("-") or "draft"


def _res_normalize_place_inputs(data: Any) -> tuple:
    """Normalise PlaceOrderRequest string fields for place_order.

    Returns (acct, sym, side, qty, order_type, mode). Extracted from
    place_order to remove `or` expressions from that method's CC count."""
    acct       = (data.account or "").strip()
    sym        = (data.tradingsymbol or "").upper().strip()
    side       = (data.side or "").upper().strip()
    qty        = int(data.quantity or 0)
    order_type = (data.order_type or "LIMIT").upper().strip()
    mode       = (data.mode or "paper").lower().strip()
    return acct, sym, side, qty, order_type, mode


def _res_normalize_cancel_inputs(data: Any) -> tuple[str, str, str]:
    """Normalise CancelOrderRequest string fields for cancel_order.

    Returns (acct, oid, mode). Extracted from cancel_order to remove
    `or` expressions from that method's CC count."""
    acct = (data.account or "").strip()
    oid  = (data.order_id or "").strip()
    mode = (data.mode or "live").lower().strip()
    return acct, oid, mode


def _res_normalize_modify_inputs(data: Any) -> tuple[str, str, int, str, str]:
    """Normalise ModifyOrderRequest string fields for modify_order.

    Returns (acct, oid, qty, otype, mode). Extracted from modify_order
    to remove `or` expressions from that method's CC count."""
    acct  = (data.account or "").strip()
    oid   = (data.order_id or "").strip()
    qty   = int(data.quantity or 0)
    otype = (data.order_type or "LIMIT").upper().strip()
    mode  = (data.mode or "live").lower().strip()
    return acct, oid, qty, otype, mode


def _res_modify_chunks(
    qty: int, otype: str, price: float | None, trigger_price: float | None,
) -> str:
    """Build a human-readable summary of what fields a modify touches.

    Extracted from modify_order to remove the 4-branch filter() list
    comprehension from that method's CC count."""
    parts = []
    if qty:
        parts.append(f"qty={qty}")
    if otype:
        parts.append(f"type={otype}")
    if price:
        parts.append(f"@₹{price:g}")
    if trigger_price:
        parts.append(f"trig=₹{trigger_price:g}")
    return " ".join(parts) or "(no-op)"


def _res_make_place_ticket(
    mode: str, side: str, sym: str, qty: int, data: Any, acct: str, order_type: str,
    request_id: str,
) -> Any:
    """Build a TicketOrderRequest from place_order inputs.

    Extracted from place_order to reduce CC there. `request_id` carries
    this call's mcp_audit request_id onto the created AlgoOrder row
    (AlgoOrder.mcp_request_id) for audit-to-order linkage."""
    from backend.api.schemas import TicketOrderRequest
    return TicketOrderRequest(
        mode=mode, side=side, tradingsymbol=sym, quantity=qty,
        exchange=data.exchange, product=data.product,
        order_type=order_type, variety=data.variety,
        price=data.price, trigger_price=data.trigger_price,
        account=acct, chase=data.chase,
        chase_aggressiveness=data.chase_aggressiveness,
        source="mcp",
        mcp_request_id=request_id,
    )


def _res_agent_action_labels(action: str) -> tuple[str, str]:
    """Return (new_status, verb) for activate/deactivate actions.

    Extracted from _agent_status_change to remove two ternary branches
    from that method's CC count."""
    if action == "activate":
        return "active", "ACTIVATE"
    return "inactive", "DEACTIVATE"


def _res_mask_out(text):
    """#33: the MCP client is outside the app, so ticket text goes to it masked."""
    from backend.shared.helpers.utils import mask_account_in_text
    if isinstance(text, dict):  # the 422 preflight detail is structured
        return {k: _res_mask_out(v) for k, v in text.items()}
    if isinstance(text, list):
        return [_res_mask_out(v) for v in text]
    return mask_account_in_text(text) if isinstance(text, str) else text
