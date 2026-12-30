"""
Order-row persistence and failure-record helpers for the placement pipeline.

Moved verbatim from orders_place.py (no behaviour change); orders_place re-exports
every name. This module never imports from orders_place or orders.
"""

from __future__ import annotations

from backend.shared.helpers.tasks import spawn_retained  # noqa: E402
from backend.shared.helpers.ramboq_logger import get_logger
from litestar.exceptions import HTTPException
import asyncio
from backend.shared.exchanges import exch_or_default

logger = get_logger("backend.api.routes.orders_place")


async def _ticket_record_preflight_block(
    data, account: str, sym: str, side: str, qty: int, pf: dict,
) -> None:
    """Persist a REJECTED AlgoOrder + preflight_block event when
    preflight blocks the order. Best-effort — swallows persistence errors
    so the caller still returns the 422 to the operator."""
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    try:
        from backend.api.algo.agent_engine import get_agent_id_by_slug as _g_aid
        from backend.api.algo.order_events import write_event as _write_ev
        _live_manual_aid: int | None = None
        try:
            _live_manual_aid = await _g_aid("manual")
        except Exception:
            pass
        async with async_session() as _s:
            _row = AlgoOrder(
                account=account, symbol=sym,
                exchange=exch_or_default(data.exchange),
                transaction_type=side, quantity=qty,
                initial_price=(float(data.price)
                               if data.price is not None else None),
                status="REJECTED", engine="live", mode="live",
                agent_id=_live_manual_aid,
                strategy_id=data.strategy_id,
                source=(data.source or "ticket"),
                mcp_request_id=getattr(data, "mcp_request_id", None),
                detail=f"preflight blocked: "
                       f"{', '.join(b.get('code','?') for b in pf['blocked'])}",
            )
            _s.add(_row)
            await _s.commit()
            _algo_id = _row.id
        await _write_ev(
            _algo_id, "preflight_block",
            f"{', '.join(b.get('reason','?') for b in pf['blocked'])[:300]}",
            payload={"blocked": pf["blocked"],
                     "diagnostics": pf.get("diagnostics", {})},
        )
        try:
            from backend.api.audit import write_audit_event as _wae
            from backend.shared.helpers.utils import mask_account
            _block_codes = ', '.join(b.get('code', '?') for b in pf['blocked'])
            _masked_account = mask_account(account)
            _wae(
                category="order.reject",
                action="PREFLIGHT_BLOCKED",
                actor_username="operator",
                actor_role="admin",
                target_type="algo_order",
                target_id=str(_algo_id),
                summary=(
                    f"preflight blocked: {_block_codes} — "
                    f"{sym} {side} {qty} acct={_masked_account}"
                )[:1000],
            )
        except Exception as _aue:
            logger.debug(f"[LIVE-TICKET] preflight_block audit write skipped: {_aue}")
    except Exception as _ev_err:
        logger.warning(f"[LIVE-TICKET] preflight_block log failed: "
                       f"{_ev_err}")


def _opl_send_failure_alert(account: str, sym: str, data, side: str,
                            qty: int, kite_msg: str) -> None:
    """Best-effort Telegram/email alert for a live ticket failure.

    Extracted from _ticket_handle_live_place_error to reduce CC there."""
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=account, symbol=sym,
            exchange=exch_or_default(data.exchange), side=side,
            qty=qty, mode="live", source="ticket",
            error=kite_msg,
        )
    except Exception:
        pass


def _opl_record_manual_failure(account: str, sym: str, data, side: str,
                                qty: int, kite_msg: str) -> None:
    """Best-effort agent_events write for a live ticket failure.

    Extracted from _ticket_handle_live_place_error to reduce CC there.

    2026-12 audit fix (sibling of 4f3160f0a, persisted-data leak, not
    HTTP) — `kite_msg` can carry a raw broker account code embedded by
    `RemoteBroker._call()` (see `_ticket_handle_live_place_error`'s own
    comment). Unlike that function's other raw-`kite_msg` consumers
    (logger, failure alert, breaker alert), this one is written
    verbatim into `AgentEvent.detail` and served unmasked by
    `/agents/{slug}/events` and `/agents/recent-events` — there is no
    downstream masking for this path, so it must be masked here, at the
    point of persistence. `account` itself (the event's own `account`
    field) is deliberately left unmasked — out of scope for this fix;
    all three `record_manual_event` call sites in this module share
    that same pre-existing convention."""
    try:
        from backend.api.algo.agent_engine import record_manual_event
        from backend.shared.helpers.utils import mask_account_in_text
        masked_kite_msg = mask_account_in_text(kite_msg) or kite_msg
        spawn_retained(record_manual_event(
            outcome="action_failure", source=data.source or "ticket",
            account=account, symbol=sym,
            exchange=exch_or_default(data.exchange), side=side,
            qty=qty, mode="live", error=masked_kite_msg,
        ))
    except Exception:
        pass


async def _opp_paper_persist_row(
    data, request, account: str, sym: str, side: str, qty: int,
) -> int:
    """Persist the paper AlgoOrder row. Returns algo_order_id. Raises 500 on DB failure.

    Sprint 22a — `session_id` stamped from `execution.get_current_
    history_id()`. This is exactly the "manual ticket placed directly on
    dev" call site that justified the module-level accessor design over
    threading the value through an agent `context` dict — this route has
    no such context at all.
    """
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.routes.execution import get_current_history_id
    from backend.api.routes.orders_helpers import _resolve_target_pct

    detail = (f"[PAPER-TICKET] manual {side} {qty} {sym} "
              f"@₹{data.price:.2f}" if data.price is not None
              else f"[PAPER-TICKET] manual {side} {qty} {sym} @MARKET")
    _manual_aid: int | None = None
    try:
        from backend.api.algo.agent_engine import get_agent_id_by_slug
        _manual_aid = await get_agent_id_by_slug("manual")
    except Exception:
        pass
    _eff_target_pct = _resolve_target_pct(data.target_pct)
    _req_id = (request.scope.get("state") or {}).get("request_id")
    try:
        async with async_session() as s:
            row = AlgoOrder(
                account=account, symbol=sym, exchange=exch_or_default(data.exchange),
                transaction_type=side, quantity=qty,
                initial_price=(float(data.price) if data.price is not None else None),
                status="OPEN", engine="paper", mode="paper",
                agent_id=_manual_aid,
                strategy_id=data.strategy_id,
                request_id=_req_id,
                target_pct=(_eff_target_pct if _eff_target_pct > 0 else None),
                # template_id / template_hold_override /
                # template_overrides_json are no longer persisted
                # (Bracket/Template-GTT removal, T3.1, 2026-11) — see
                # the identical note in _ticket_persist_live_algo_order.
                product=(data.product or "NRML"),
                source=(data.source or "ticket"),
                mcp_request_id=getattr(data, "mcp_request_id", None),
                detail=detail,
                session_id=get_current_history_id(),
            )
            s.add(row)
            await s.commit()
            return row.id
    except Exception as e:
        logger.error(f"[PAPER-TICKET] DB write failed: {e}")
        from backend.shared.helpers.utils import mask_account_in_text
        _masked_e = mask_account_in_text(str(e)) or str(e)
        raise HTTPException(status_code=500, detail=f"DB write failed: {_masked_e}")


def _opp_paper_register_chase(
    data, account: str, sym: str, side: str, qty: int, algo_order_id: int,
) -> None:
    """Register the paper order with the chase engine when chase is requested."""
    from backend.api.algo.paper import get_prod_paper_engine
    if data.price is not None and qty > 0 and data.chase:
        try:
            agg = (data.chase_aggressiveness or "low").lower()
            if agg not in ("low", "med", "high"):
                agg = "low"
            engine = get_prod_paper_engine()
            engine.register_open_order({
                "algo_order_id": algo_order_id,
                "account":       account,
                "symbol":        sym,
                "side":          side,
                "qty":           qty,
                "limit_price":   float(data.price),
                "initial_price": float(data.price),
                "exchange":      exch_or_default(data.exchange),
                "agent_slug":    "manual-ticket",
                "action_type":   "place_order",
                "chase_agg":     agg,
                "strategy_id":      data.strategy_id,
                "is_close_intent":  (getattr(data, "intent", "") or "").lower() == "close",
            })
        except Exception as e:
            logger.warning(f"[PAPER-TICKET] engine register failed: {e}")
    elif not data.chase:
        logger.info(f"[PAPER-TICKET] chase opted out — order #{algo_order_id} "
                    f"resting at limit ₹{data.price}")


async def _opp_shadow_persist_row(
    data, request, account: str, sym: str, side: str, qty: int,
) -> int:
    """Persist the shadow AlgoOrder row (audit-1/F5 fix). Mirrors
    `_opp_paper_persist_row`'s field shape (account/symbol/exchange/
    quantity/price/strategy_id/product/source/detail/session_id), but
    with `engine='shadow', mode='shadow'`, no `agent_id` lookup and no
    chase registration — a shadow order is a dry-run (log + persist
    only, no fill ever tracked), matching `basket_order_handler`'s own
    `eff_mode == "shadow"` leg branch in `orders_basket.py`, which also
    omits `agent_id` for the same reason (nothing is ever dispatched
    for a shadow row, so there is no action to attribute to an agent).
    Raises 500 on DB failure, same convention as the paper persist
    helper."""
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.routes.execution import get_current_history_id
    from backend.api.routes.orders_helpers import _resolve_target_pct

    detail = (f"[SHADOW-TICKET] manual {side} {qty} {sym} "
              f"@₹{data.price:.2f}" if data.price is not None
              else f"[SHADOW-TICKET] manual {side} {qty} {sym} @MARKET")
    _eff_target_pct = _resolve_target_pct(data.target_pct)
    _req_id = (request.scope.get("state") or {}).get("request_id")
    try:
        async with async_session() as s:
            row = AlgoOrder(
                account=account, symbol=sym, exchange=exch_or_default(data.exchange),
                transaction_type=side, quantity=qty,
                initial_price=(float(data.price) if data.price is not None else None),
                status="OPEN", engine="shadow", mode="shadow",
                strategy_id=data.strategy_id,
                request_id=_req_id,
                target_pct=(_eff_target_pct if _eff_target_pct > 0 else None),
                product=(data.product or "NRML"),
                source=(data.source or "ticket"),
                mcp_request_id=getattr(data, "mcp_request_id", None),
                detail=detail,
                session_id=get_current_history_id(),
            )
            s.add(row)
            await s.commit()
            return row.id
    except Exception as e:
        logger.error(f"[SHADOW-TICKET] DB write failed: {e}")
        from backend.shared.helpers.utils import mask_account_in_text
        _masked_e = mask_account_in_text(str(e)) or str(e)
        raise HTTPException(status_code=500, detail=f"DB write failed: {_masked_e}")
