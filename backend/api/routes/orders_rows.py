"""
Order-row / draft serializers and reconcile marker helpers.

Moved verbatim from orders.py (no behaviour change); orders re-exports
every name. Route handlers, patched names and stateful pieces stay in orders.
This module never imports from orders.
"""

from backend.api.routes.orders_helpers import AlgoOrderInfo
from backend.api.routes.orders_helpers import _EXCHANGES
from backend.api.routes.orders_helpers import _TXN_TYPES
from backend.shared.helpers.ramboq_logger import get_logger
from litestar.exceptions import HTTPException
from backend.shared.exchanges import exch_or_default

logger = get_logger("backend.api.routes.orders")


def _rco_mark_no_id_rejected(row) -> None:
    row.status = "REJECTED"
    row.detail = ((row.detail or "")[:200]
                  + " · live placement never returned broker_order_id")


def _rco_mark_paper_dropped(row) -> None:
    row.status = "UNFILLED"
    row.detail = ((row.detail or "")[:200] + " · paper engine no longer tracking")


def _chase_row_superseded_ids(r) -> list[str]:
    """Parse `AlgoOrder.superseded_broker_order_ids_json` into a plain
    `list[str]` for the API response (fix #6). `[]` on null/empty/parse
    failure — never raises.
    """
    raw = getattr(r, "superseded_broker_order_ids_json", None)
    if not raw:
        return []
    try:
        import json as _json
        parsed = _json.loads(raw)
        return [str(x) for x in parsed] if isinstance(parsed, list) else []
    except Exception:
        return []


async def _fetch_agent_name_map(session, agent_ids: "list[int | None]") -> dict[int, str]:
    """One round-trip {agent_id: name} lookup for a batch of rows, so
    `_chase_row_to_info` resolves a real agent name instead of
    `resolve_origin()`'s generic "Agent #{id}" fallback. `None` ids are
    dropped before the query — they always mean "manual", never a lookup.
    """
    ids = sorted({a for a in agent_ids if a is not None})
    if not ids:
        return {}
    from sqlalchemy import select as _sql_select
    from backend.api.models import Agent as _Agent
    rows = (await session.execute(
        _sql_select(_Agent.id, _Agent.name).where(_Agent.id.in_(ids))
    )).all()
    return {aid: name for aid, name in rows}


def _chase_row_to_info(
    r, masked_acct, child_map: dict, agent_name_map: "dict[int, str] | None" = None,
) -> "AlgoOrderInfo":
    """Materialise an AlgoOrder ORM row into the API response Struct.
    Extracted so the list_active_chases + list_orders response builders
    can share the same mapping.
    """
    from backend.shared.helpers.alert_utils import resolve_origin
    _aid = getattr(r, "agent_id", None)
    _agent_origin = resolve_origin(_aid, (agent_name_map or {}).get(_aid))
    return AlgoOrderInfo(
        id=r.id, account=masked_acct(r.account), symbol=r.symbol,
        exchange=r.exchange,
        transaction_type=r.transaction_type, quantity=r.quantity,
        initial_price=(float(r.initial_price) if r.initial_price is not None else None),
        current_limit=(float(r.current_limit) if r.current_limit is not None else None),
        fill_price=(float(r.fill_price) if r.fill_price is not None else None),
        attempts=int(r.attempts or 0),
        status=r.status, engine=r.engine, mode=r.mode,
        detail=r.detail,
        created_at=r.created_at.isoformat() if r.created_at else "",
        target_pct=(float(r.target_pct) if r.target_pct is not None else None),
        target_abs=(float(r.target_abs) if r.target_abs is not None else None),
        parent_order_id=r.parent_order_id,
        basket_tag=r.basket_tag,
        hold_json=getattr(r, "hold_json", None),
        filled_quantity=(int(r.filled_quantity) if r.filled_quantity is not None else None),
        child_order_ids=child_map.get(r.id, []),
        interval_seconds=(int(r.interval_seconds) if getattr(r, "interval_seconds", None) is not None else None),
        last_attempt_at=(float(r.last_attempt_at) if getattr(r, "last_attempt_at", None) is not None else None),
        next_attempt_at=(float(r.next_attempt_at) if getattr(r, "next_attempt_at", None) is not None else None),
        broker_order_id=r.broker_order_id,
        source=getattr(r, "source", None),
        agent_id=_aid,
        superseded_broker_order_ids=_chase_row_superseded_ids(r),
        agent_origin=_agent_origin,
    )


def _draft_validate_input(data) -> None:
    """Raise HTTPException(400) on an obviously-invalid draft payload.
    Deliberately lightweight — unlike _ticket_validate_input there is no
    lot_size resolution or broker-facing check, since a draft never reaches
    a broker."""
    sym = (data.symbol or "").strip()
    if not sym:
        raise HTTPException(status_code=400, detail="symbol is required")
    side = (data.transaction_type or "").upper()
    if side not in _TXN_TYPES:
        raise HTTPException(status_code=400, detail="transaction_type must be BUY or SELL")
    if int(data.quantity or 0) <= 0:
        raise HTTPException(status_code=400, detail="quantity must be > 0")
    exch = exch_or_default(data.exchange).upper()
    if exch not in _EXCHANGES:
        raise HTTPException(status_code=400, detail=f"exchange must be one of {sorted(_EXCHANGES)}")
