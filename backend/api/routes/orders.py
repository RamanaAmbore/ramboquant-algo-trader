"""
Orders endpoints.

GET  /api/orders/             — list all orders across all accounts (cached 15s)
POST /api/orders/ticket       — primary order-placement entry point. Routes by
                                mode (paper / live), records an AlgoOrder row,
                                supports chase + chase_aggressiveness. Every
                                frontend surface flows through this endpoint.
POST /api/orders/preflight    — pre-validate an order before it hits the broker.
                                Returns structured blockers (MARGIN_SHORTFALL,
                                SEGMENT_INACTIVE, QTY_FREEZE, ACCOUNT_UNKNOWN)
                                with actionable fix text. Does not place an order.
PUT  /api/orders/{order_id}   — modify an open order
DELETE /api/orders/{order_id} — cancel an open order
POST /api/orders/postback     — Kite postback: real-time order status updates
GET  /api/accounts/           — list accounts (masked display + unmasked ID for order form)
"""

import asyncio
import json
from datetime import datetime, timezone

from typing import Optional

import msgspec
from litestar import Controller, Request, delete, get, patch, post, put
from litestar.exceptions import HTTPException
from backend.shared.helpers.tasks import spawn_retained  # noqa: E402
from backend.api.helpers.http_errors import internal_http_error
from litestar.params import Parameter
from litestar.status_codes import HTTP_200_OK

from backend.shared.exchanges import is_commodity_exchange
from backend.api.auth_guard import jwt_guard, auth_or_demo_guard, admin_guard, is_admin_request, should_mask_accounts
from backend.api.rbac import cap_guard
from backend.api.cache import get_or_fetch, invalidate
from backend.api.routes.ws import broadcast
from backend.api.schemas import (
    AccountInfo,
    AccountsResponse,
    BasketMarginResponse,
    BasketOrderRequest,
    BasketOrderResponse,
    CancelAllOrdersRequest,
    CancelAllOrdersResponse,
    CancelOrderResponse,
    DraftOrderCreateResponse,
    DraftOrderPatchRequest,
    DraftOrderRequest,
    ModifyOrderRequest,
    ModifyOrderResponse,
    OrderRow,
    OrdersResponse,
    ReconcileSingleRequest,
    SpreadCheckResponse,
    TicketOrderRequest,
    TicketOrderResponse,
)
from backend.brokers.connections import Connections
from backend.shared.helpers.date_time_utils import timestamp_display
from backend.shared.helpers.ramboq_logger import get_logger
from backend.brokers.priority import order_to_thread
from backend.shared.helpers.utils import is_prod_branch, mask_account, mask_account_in_text, secrets

logger = get_logger(__name__)


# ── Re-exports from split sub-modules ─────────────────────────────────────────
# Symbols below were extracted in the RED-zone split (orders.py 4322→<1500 LOC).
# They are imported here so that:
#   1. All existing callers of `from backend.api.routes.orders import X` keep
#      working without change (backward-compat shim).
#   2. The controller methods that reference these names in their bodies find
#      them in the module namespace as before.
#
# DO NOT remove these re-exports until all external callers have been updated.
from backend.brokers.adapters.kite import ensure_lot_index  # noqa: E402
from backend.api.routes.orders_helpers import (  # noqa: E402
    _VARIETIES,
    _ORDER_TYPES,
    _PRODUCTS,
    _TXN_TYPES,
    _EXCHANGES,
    _ORDERS_TTL,
    _REJECTION_TRACKER,
    _REJECTION_WINDOW_S,
    _REJECTION_THRESHOLD,
    _BREAKER_ALERT_COOLDOWN_S,
    _BREAKER_LAST_ALERT,
    _rejection_key,
    _prune_rejection_window,
    _rejection_count,
    _record_rejection,
    _clear_rejections,
    _maybe_send_breaker_alert,
    _TICK_INDEX,
    _TICK_INDEX_STAMP,
    _rebuild_tick_index,
    _align_price_to_tick,
    _broker_for,
    _live_chase_config,
    _start_live_chase,
    _row_from_dict,
    _fetch_orders,
    AlgoOrderEventInfo,
    AlgoOrderInfo,
    _fetch_child_order_ids,
    _resolve_target_pct,
)
from backend.api.routes.orders_place import (  # noqa: E402
    _enforce_capacity_guard,
    _arm_take_profit,
)
from backend.api.routes.orders_postback import (  # noqa: E402
    _process_broker_postback,
)

import time as _time  # used by _postback_broadcast_fanout for ts fields
from backend.api.routes.orders_close_guard import first_fill_report
from backend.api.routes.orders_partial_fill import snapshot_entry


def _refuse_broker_mutation_on_dev(what: str) -> None:
    """Refuse a real-broker-order mutation on dev — dev shares prod's
    live broker session via conn_service (CLAUDE.md's broker-isolation
    note: "Dev (`/opt/ramboq_dev`) and prod (`/opt/ramboq`) share the
    SAME real broker connection"). Without this guard, an admin logged
    into dev.ramboq.com, holding a real broker order id, could modify
    (including resize), cancel, or kill a genuinely live order on
    prod's real account.

    Raises `HTTPException(403, ...)` on every non-prod branch
    (`is_prod_branch()` is the Sprint 1 fail-closed resolver — see
    `backend/shared/helpers/utils.py:resolve_deploy_branch`); a no-op
    on prod. Callers that must scope this to a single mode (e.g.
    `kill_chase`'s live-only branch, which must keep allowing a
    paper/sim/shadow/replay kill on dev) check that condition at the
    call site before calling this helper — it unconditionally refuses
    whenever it is actually called.
    """
    if is_prod_branch():
        return
    raise HTTPException(
        status_code=403,
        detail=(
            f"Broker order {what} is disabled on dev — "
            "dev shares prod's live broker session"
        ),
    )


# ── Chase-reconcile helpers (extracted from list_active_chases, reconcile_algo_orders, retry_template) ─
#
# 2026-10-23 (order-poll consolidation) — the "has a broker_order_id"
# branch that used to live here (`_chase_process_live_row`'s broker-id
# path, plus the standalone bulk/per-card reconcile writers
# `_rco_reconcile_one_row` / `_rco_reconcile_account` /
# `_rco_apply_reconcile_status` / `_rco_reconcile_apply_target` /
# `_rco_fetch_broker_order`) is DELETED. All four callers
# (`list_active_chases`, the admin bulk `/algo/reconcile` sweep, the
# admin per-card `/{broker_order_id}/reconcile`, and
# `background.py:_task_open_order_watchdog`) now resolve broker truth
# via the single canonical accessor
# (`orders_helpers.py:get_broker_order_truth` / `apply_order_truth`),
# which is SAFE by construction on a missing/empty broker response
# ("unavailable, don't guess" — never a guessed UNFILLED), takes the
# row lock only for a row that actually needs writing, and writes the
# FIFO ledger on a confirmed fill. See `_rco_reconcile_live_row` /
# `_rco_reconcile_no_id_row` / `_rco_reconcile_paper_row` below for the
# per-mode wrappers `list_active_chases` composes; the sweep/watchdog
# use the shared `backend/api/algo/order_poll.py:reconcile_row_and_
# followup` wrapper instead (they also need template-attach + ws
# resubscribe + an alert on a real correction, which `list_active_
# chases` deliberately does NOT fire — see that module's docstring).
#
# `_chase_process_paper_row` is UNCHANGED — paper-mode rows are not
# broker-truth (no Kite/Dhan/Groww round-trip involved), so they stay
# outside the canonical accessor's scope; its own pre-existing tests in
# test_orders_chase_helpers.py keep passing unmodified.
#
# The "no broker_order_id at all" cleanup (`_rco_reconcile_no_id_row`) is not
# broker truth: a local rule kept to `list_active_chases` only (#56 G1 guards it).


from backend.api.routes.orders_paper_row import _chase_process_paper_row


def _chase_snapshot_paper_open_ids() -> Optional[set]:
    """Snapshot paper engine's in-flight AlgoOrder ids, once per request.
    Returns None when the engine can't be reached — callers use that
    sentinel to skip the paper-row drop path.
    """
    try:
        from backend.api.algo.paper import get_prod_paper_engine
        _pe = get_prod_paper_engine()
        return {o.get("algo_order_id") for o in _pe.open_order_details()}
    except Exception:
        return None


async def _chase_snapshot_broker_status_by_id() -> dict[str, dict]:
    """Snapshot the cached live broker order book keyed by order_id.
    Values are `orders_partial_fill.snapshot_entry` dicts. On
    cache miss returns an empty dict — callers treat that as "broker
    snapshot unavailable, keep row as OPEN".
    """
    out: dict[str, dict] = {}
    try:
        await ensure_lot_index()
        _ord_resp = await asyncio.wait_for(
            get_or_fetch("orders", _fetch_orders, ttl_seconds=_ORDERS_TTL),
            timeout=10.0,
        )
        for _o in (_ord_resp.rows or []):
            _bid = str(getattr(_o, "order_id", "") or "")
            if _bid:
                out[_bid] = snapshot_entry(_o)
    except asyncio.TimeoutError:
        logger.warning("chases/active broker snapshot timed out after 10s")
    except Exception as _oe:
        logger.debug(f"chases/active broker snapshot failed: {_oe}")
    return out


async def _single_row_locked_update(row_id: int, allowed_statuses: set, mutator,
                                    guard=None) -> bool:
    """Lock exactly one AlgoOrder row by id (`.with_for_update()`,
    scoped to that single row — never the full unlocked batch) and
    apply `mutator(row)` + commit ONLY if the row's CURRENT status
    (re-read fresh under the lock, guarding against a race since the
    caller's own classification read was unlocked) is still in
    `allowed_statuses`. Returns True iff a write actually happened.

    Shared by the "no broker_order_id" and paper-engine-drop cleanups
    below — neither is broker-truth, so neither goes through
    `apply_order_truth`, but both need the identical lock-only-when-
    needed shape `list_active_chases`'s callers depend on (see
    test_chases_active_lock_scoping.py).
    """
    from sqlalchemy import select as _sru_select
    from backend.api.database import async_session as _sru_async_session
    from backend.api.models import AlgoOrder as _SruAlgoOrder
    async with _sru_async_session() as s:
        _rows = (await s.execute(
            _sru_select(_SruAlgoOrder).where(_SruAlgoOrder.id == row_id)
            .with_for_update()
        )).scalars().all()
        row = _rows[0] if _rows else None
        if row is None or row.status not in allowed_statuses:
            return False
        if guard is not None and not guard(row):
            return False  # re-checked under the lock (#56 G1)
        mutator(row)
        await s.commit()
        return True


# Moved verbatim to orders_rows (re-exported; same objects).
from backend.api.routes.orders_rows import (  # noqa: E402,F401
    _rco_mark_no_id_rejected,
    _rco_mark_paper_dropped,
    _chase_row_superseded_ids,
    _fetch_agent_name_map,
    _chase_row_to_info,
    _draft_validate_input,
)



async def _rco_reconcile_no_id_row(r) -> bool:
    """A live-mode row with NO broker_order_id: REJECTED (final) only when
    placement can no longer be in flight (#56 G1): past the grace window, not a
    HALT-deferred TP row, the broker book readable and holding no order under
    the row's tag, and the id still empty under the row lock. An order found by
    tag is adopted (id written) and left to the normal reconcile. Returns True
    iff REJECTED was written (row dropped from `kept`)."""
    from backend.api.routes.orders_postback import _pb_should_withhold_status
    from backend.api.routes import orders_no_id_guard as _g
    if _pb_should_withhold_status(r, "REJECTED") or _g.no_id_row_must_wait(r):
        return False
    available, found = await _g.find_order_id_by_tag(r)
    if not available:
        return False
    if found:
        from backend.api.algo.chase_recovery_guard import hand_to_recovery
        await _single_row_locked_update(
            r.id, {"OPEN", "CANCEL_FAILED"}, lambda row: hand_to_recovery(row, found),
            guard=lambda row: not (row.broker_order_id or "").strip())
        return False
    return await _single_row_locked_update(
        r.id, {"OPEN", "CANCEL_FAILED"}, _rco_mark_no_id_rejected,
        guard=lambda row: not (row.broker_order_id or "").strip(),
    )


async def _rco_reconcile_paper_row(r, paper_open_ids: "set | None") -> bool:
    """Returns True iff dropped from `kept`. Classification reuses the
    UNCHANGED `_chase_process_paper_row(..., dry_run=True)` (pure,
    no mutation) so the drop/write decision stays the single source of
    truth that function's own tests already cover; the write itself (only
    when actually needed) goes through `_single_row_locked_update` so a
    row that doesn't need a write never takes a lock.
    `paper_open_ids=None` (paper engine unreachable) means 'unknown,
    keep as-is' — never drop, matching the pre-existing behavior.
    """
    if paper_open_ids is None:
        return False
    drop, write_needed = _chase_process_paper_row(r, paper_open_ids, dry_run=True)
    if not drop:
        return False
    if write_needed:
        await _single_row_locked_update(r.id, {"OPEN"}, _rco_mark_paper_dropped)
    return True


async def _rco_reconcile_live_row(r, broker_status_by_id: dict) -> "tuple[bool, bool]":
    """Reconcile one live-mode row that IS known to carry a
    broker_order_id, via the canonical single-order-view accessor
    (`orders_helpers.py:get_broker_order_truth` / `apply_order_truth`).
    Returns `(dropped, filled)` — `dropped=True` means the row actually
    transitioned this call and must not appear in `kept`.

    `withhold_if_active=True` reuses `_pb_should_withhold_status`
    internally (same HELD/active-chase-retry guard the old inline
    `_chase_process_live_row` enforced) — a mid-retry row's just-
    rejected broker_order_id can't be finalized to a non-FILLED
    terminal status ahead of the retry's own `_sync_algo_order_id`
    write. A withheld write, OR a write lost to a race with another
    writer (apply_order_truth's own idempotency/final-status guards),
    both return `dropped=False` — the stale in-memory `r` keeps
    showing for at most one more ~3s poll cycle, a display-only
    staleness, never a safety issue (the authoritative DB state is
    correct either way).
    """
    from backend.api.routes.orders_helpers import get_broker_order_truth, apply_order_truth
    truth = await get_broker_order_truth(r.broker_order_id, broker_status_by_id)
    if not truth.available or truth.algo_status is None:
        return False, False
    changed = await apply_order_truth(r.id, truth, withhold_if_active=True)
    if not changed:
        return False, False
    return True, truth.algo_status == "FILLED"


# The /retry-template helper cluster (_retry_parse_overrides,
# _retry_build_gtt_entry, _retry_build_attached_payload,
# _retry_effective_parent_qty, _retry_build_result_response,
# _retry_response_for_outcome, _retry_precheck_row) was removed
# (Bracket/Template-GTT removal, T3.1, 2026-11) along with the
# /retry-template route itself and backend/api/algo/template_attach.py.






# ── Draft orders (2026-10) ────────────────────────────────────────────────────
# Server-side persistence for the OrderTicket "Add to Payoff" draft flow.
# Drafts are real AlgoOrder rows (mode='draft', status='OPEN') but NEVER
# reach a broker — no place_order / translate_qty / preflight call exists
# anywhere in this section. See DraftOrderRequest's docstring for the
# quantity-unit convention (contracts-equivalent, NOT lots).


async def _draft_delete_by_id(draft_id: int) -> bool:
    """Delete an AlgoOrder row by id, ONLY when mode=='draft'. Returns True
    when a row was actually deleted; False (no-op) when the id doesn't
    exist or exists but isn't a draft — NEVER raises. This is the guard
    that keeps this a drafts-only deletion path, not an accidental
    delete-any-order endpoint: a `mode='live'`/`'paper'`/etc. row passed
    here is left completely untouched.

    Also called (best-effort, swallowed) from
    orders_place.py:ticket_order_handler after a CONFIRMED successful
    /ticket submission that carried a `draft_id` — see that function's
    docstring for why a delete failure there must never raise.
    """
    from sqlalchemy import select as _sel
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder

    try:
        async with async_session() as s:
            row = (await s.execute(
                _sel(AlgoOrder).where(AlgoOrder.id == draft_id)
            )).scalar_one_or_none()
            if row is None or (row.mode or "").lower() != "draft":
                return False
            await s.delete(row)
            await s.commit()
            return True
    except Exception as e:
        logger.warning(f"[DRAFT] delete failed for id={draft_id}: {e}")
        return False


def _rco_invalidate_terminal_caches(status: str) -> None:
    """Invalidate API + raw-DF caches on terminal order status.

    positions/holdings caches are only busted on COMPLETE — they don't
    change on CANCELLED/REJECTED/EXPIRED, so busting them there just causes
    a cold-cache broker round-trip on the next NavStrip poll.

    funds/margins are busted on every terminal status: a fill releases margin
    and a cancel may release reserved funds.
    """
    _is_complete = str(status).upper() == "COMPLETE"
    if _is_complete:
        for _key in ("positions", "holdings"):
            try:
                invalidate(_key)
            except Exception:
                pass
    try:
        invalidate("funds")
    except Exception:
        pass
    try:
        from backend.brokers.broker_apis import _raw_cache_invalidate
        if _is_complete:
            _raw_cache_invalidate("positions")
            _raw_cache_invalidate("holdings")
        _raw_cache_invalidate("margins")
    except Exception:
        pass


# Moved verbatim to orders_parse (re-exported; same objects).
from backend.api.routes.orders_parse import (  # noqa: E402,F401
    _MCX_LOTS_CONVENTION_BROKERS,
    _mcx_postback_qty_to_contracts,
    _PB_RAW_PAYLOAD_SENSITIVE_KEYS,
    _pb_redact_payload_for_log,
    _rco_parse_dhan_postback_body,
    _rco_parse_groww_postback_body,
    _rco_parse_preflight_identity,
    _rco_parse_preflight_scalars,
    _rco_parse_preflight_body,
    _rco_validate_preflight_params,
    _GROWW_EXCHANGE_TO_KITE,
    _groww_parse_payload,
)



def _rco_broadcast_position_filled(
    account: str, exchange: str, symbol: str, txn: str, qty, price, order_id
) -> None:
    """Broadcast position_filled WS event on COMPLETE. No-op when qty is zero.

    `qty` must already be in CONTRACTS — see `_mcx_postback_qty_to_contracts`,
    applied by the caller (`_postback_broadcast_fanout`) before this runs.
    """
    try:
        _qty_int = int(qty or 0)
        if _qty_int > 0 and first_fill_report(order_id):
            _side_sign = 1 if (txn or "").upper() == "BUY" else -1
            broadcast(json.dumps({
                "event": "position_filled",
                "account": account, "exchange": exchange,
                "tradingsymbol": symbol,
                "qty": _qty_int * _side_sign,
                "fill_price": float(price or 0),
                "ts": int(_time.time() * 1000),
                "order_id": order_id,
            }))
    except Exception as _pe:
        logger.debug(f"position_filled broadcast skipped: {_pe}")


async def _positions_refresh_after_fill(
    account: str, tradingsymbol: str, qty_delta: int
) -> None:
    """Fire-and-forget: poll broker positions for up to 5 s after a fill,
    then invalidate the raw cache + broadcast positions_refreshed once the
    fill is reflected (or qty changes). The initial cache bust in
    _rco_invalidate_terminal_caches() clears stale data immediately; this
    task handles the broker-propagation lag so the UI eventually sees the
    new position without waiting for the 5-min performance poll.

    Scoped to `account` — `fetch_account_positions(account, force_refresh=True)`
    falls straight through to `_fetch_positions_local` for just that one
    account (no `@for_all_accounts` fan-out), so a multi-leg/multi-account
    fill doesn't force every OTHER account's broker session on every poll
    attempt. That single-account branch also sits entirely outside the
    30s-TTL SSOT cache that wraps the zero-arg all-accounts entry — every
    read here is already a direct, uncached broker round-trip, so
    `force_refresh=True` has no additional effect on this call shape; it's
    kept for signature parity/documentation with the all-accounts call. A
    genuinely empty `account` (Groww's postback carries none at all — see
    `order_postback_groww` below) falls back to the all-accounts scan via
    the SAME `@for_all_accounts` falsy-account check every other
    single-account caller in this codebase relies on — not a crash, just
    the pre-existing (less targeted) behaviour, preserved for that broker.
    """
    try:
        import asyncio as _aio
        from backend.api.algo.fill_baseline import FillCheck
        from backend.brokers.broker_apis import _raw_cache_invalidate

        # "Before" is the figure noted ahead of placement (#198); without one
        # (external order, restart) it is read now, ahead of the sleep.
        check = FillCheck(account, tradingsymbol, qty_delta)
        await check.start()

        # Give the broker 2 s to propagate the fill before the first poll.
        await _aio.sleep(2)
        for _attempt in range(5):
            await _aio.sleep(1)
            try:
                cur_qty = await check.read()
                if check.should_refresh(cur_qty, last=_attempt == 4):
                    _raw_cache_invalidate("positions")
                    # Bug fix (2026-09-30): only the raw broker-DataFrame
                    # cache was busted here, not the 30s route-level cache
                    # (get_or_fetch("positions", ...) in positions.py). The
                    # frontend's own loadPositions({fresh:true}) call fires
                    # ~0-1s after the fill event — before the broker has
                    # propagated it — and repopulates the route cache with
                    # a stale pre-fill frame under a fresh 30s TTL. Busting
                    # only the raw cache at that point does nothing for the
                    # route cache, so Payoff/Legs stayed stale for up to
                    # 30s. Also invalidate "holdings" the same way — a CNC
                    # sell fill moves qty from holdings to positions, and
                    # _rco_invalidate_terminal_caches() already treats the
                    # two as a paired invalidation set for every COMPLETE
                    # fill (see that function, same file), so this is the
                    # genuine parallel case, not a guess. Busts BOTH cache
                    # layers for holdings (raw + route), matching the two
                    # existing precedents in this codebase
                    # (_rco_invalidate_terminal_caches, lines above, and
                    # holdings.py's own fresh-read path) — a route-only
                    # clear would still serve a stale raw-cache frame on
                    # the very next /api/holdings request.
                    invalidate("positions")
                    invalidate("holdings")
                    _raw_cache_invalidate("holdings")
                    # A fill also moves cash and consumes/releases margin —
                    # same staleness race as positions/holdings above.
                    # _rco_invalidate_terminal_caches() already busts
                    # "funds"/"margins" once at t+0 (postback receipt), but
                    # that bust can be repopulated with stale pre-fill data
                    # by a frontend poll landing in the 0-2s propagation gap
                    # this whole poll loop exists to close for positions —
                    # nothing re-busts funds/margins after that, so they'd
                    # silently lag until the raw-cache TTL (30s) naturally
                    # expires. Bust both cache layers here too, the same
                    # confirmed-change gate as positions/holdings.
                    invalidate("funds")
                    _raw_cache_invalidate("margins")
                    broadcast(json.dumps({
                        "event": "positions_refreshed",
                        "tradingsymbol": tradingsymbol,
                        "account": account,
                        "ts": int(_time.time() * 1000),
                    }))
                    logger.debug(
                        "[FILL-POLL] positions_refreshed after %d attempt(s) "
                        "symbol=%s qty_delta=%+d",
                        _attempt + 1, tradingsymbol, qty_delta,
                    )
                    return
            except Exception as _poll_err:
                logger.debug("[FILL-POLL] attempt %d error: %s", _attempt + 1, _poll_err)
        # INFO, not WARNING (a WARNING is sent as an alert): without a figure
        # from before the order, the fill may already be in the first read.
        logger.info(
            "[FILL-POLL] no position change seen after 5 reads symbol=%s qty_delta=%+d",
            tradingsymbol, qty_delta,
        )
    except Exception as _outer:
        logger.debug("[FILL-POLL] outer error: %s", _outer)


async def _opp_cancel_is_own_chase_requote(order_id: "str | int | None") -> bool:
    """True when `order_id` (a broker_order_id) belongs to an AlgoOrder
    row that `chase.is_chase_active()` reports as currently inside an
    active `chase_order()` retry loop in THIS process.

    2026-10-23 audit fix (O4) — the signal used here is the SAME
    in-process marker `orders_postback.py:_pb_should_withhold_status`
    already relies on to decide whether a CANCELLED postback is chase's
    own cancel-and-replace cycle. A CANCELLED event for a row chase is
    actively managing is, for all practical purposes, always chase's
    own routine re-quote cancel — not an operator action or a genuinely
    unexpected broker-side cancel. Fail-safe: any lookup/import error
    returns False (treat as action-required, never silently swallow a
    genuine cancel alert because of a DB hiccup).
    """
    if not order_id:
        return False
    try:
        from sqlalchemy import select as _sql_select
        from backend.api.database import async_session as _async_s
        from backend.api.models import AlgoOrder as _AO
        from backend.api.algo.chase import is_chase_active
        async with _async_s() as _s:
            row_id = (await _s.execute(
                _sql_select(_AO.id).where(_AO.broker_order_id == str(order_id))
            )).scalars().first()
        return is_chase_active(row_id)
    except Exception:
        return False


async def _opp_cancel_alert_identity(order_id: "str | int | None") -> "tuple[int | None, str | None]":
    """`(agent_id, agent_name)` for the AlgoOrder row behind this
    `broker_order_id`, for the postback CANCELLED alert's origin header
    (2026-11-03, Wave 3 of the alert-agent audit). Degrades to
    `(None, None)` — `resolve_origin()`'s pre-existing "manual" fallback
    — on a missing row or any lookup failure; never blocks the alert.
    A second small query, separate from `_opp_cancel_is_own_chase_
    requote`'s own lookup, since that function's contract (a bare bool)
    is otherwise unrelated and has its own single caller/test coverage.
    """
    if not order_id:
        return None, None
    try:
        from sqlalchemy import select as _sql_select
        from backend.api.database import async_session as _async_s
        from backend.api.models import AlgoOrder as _AO, Agent as _Agent
        async with _async_s() as _s:
            agent_id = (await _s.execute(
                _sql_select(_AO.agent_id).where(_AO.broker_order_id == str(order_id))
                .order_by(_AO.id.desc())
            )).scalars().first()
            if agent_id is None:
                return None, None
            agent_name = (await _s.execute(
                _sql_select(_Agent.name).where(_Agent.id == agent_id)
            )).scalars().first()
        return agent_id, agent_name
    except Exception:
        return None, None


async def _opp_send_cancel_alert(
    account: str, symbol: str, txn: str, qty: object, status_message: str,
    order_id: "str | int | None" = None,
) -> None:
    """Postback CANCELLED alert (2026-11-03 log+agent conversion, Wave 3
    — final wave — of the alert-agent audit: "every alert should be
    generated by an agent... driven by tags"). Used to call
    `send_ntfy_alert` DIRECTLY, bypassing the log-record + event-agent
    pipeline entirely (documented at the time as a deliberate exception
    — there was no agent context threaded to this fan-out helper).

    Now writes ONE log record via `_DISPATCH_LOGGER`, tagged
    `action_required` exactly as `send_order_failure_alert`/chase's own
    cancel-unconfirmed record already are — the SAME binary gate
    (`event_agents.py:_apply_action_required_ntfy_gate`/`_email_gate`)
    that forces urgent ntfy + email for `action_required=True` and
    drops ntfy entirely for `action_required=False` now governs this
    alert too, instead of a bespoke if/early-return. The new
    `ORDER_CANCELLED_AGENT` (`event_agents.py`) picks this up and routes
    it through `alert_routing.py`'s per-slug override for
    `order-cancelled-alert` (2026-11 channel-authoring retirement — this
    used to carry its own per-record `channels` literal in `extra`,
    resolved via a dynamic `out[4]` override in
    `_render_order_cancelled`; every alert now routes through the
    shared tier/per-slug/catch-all chain the same way a plain log-only
    agent already does).

    2026-10 audit fix (preserved): `send_ntfy_alert(title, message,
    priority=None)` was once called with a single positional argument
    (`msg` bound to `title`), raising inside the fire-and-forget
    `create_task` this is scheduled from — every postback CANCELLED
    alert silently never sent. Not reachable here any more (no direct
    send primitive is called), but the lesson stands for why this is a
    `try`-free, never-raising function end to end.

    2026-10-23 audit fix (O4, preserved): when the row behind this
    `broker_order_id` is currently under an active chase retry loop,
    the cancel is chase's own routine cancel-and-replace re-quote, not
    action-required — no alert-tagged record is written at all (a
    debug-only log line), matching "a routine, self-resolving chase
    event never pages the operator" elsewhere in this codebase.
    Otherwise this is an operator-initiated or genuinely unexpected
    broker-side cancel — action-required, forced urgent ntfy + email.
    """
    if await _opp_cancel_is_own_chase_requote(order_id):
        logger.debug(
            "[CANCEL-ALERT] suppressed alert for chase's own re-quote cancel "
            "order_id=%s symbol=%s", order_id, symbol,
        )
        return

    agent_id, agent_name = await _opp_cancel_alert_identity(order_id)
    message = f"{mask_account(account)} {txn} {qty} {symbol} — {status_message}"
    try:
        from backend.shared.helpers.alert_utils import _DISPATCH_LOGGER
        _DISPATCH_LOGGER.warning(
            f"[CANCEL-ALERT] {message}",
            extra={
                "tags": ["orders", "alert"], "alert_event": "order_cancelled",
                "title": f"Order cancelled: {symbol}", "body": message,
                "action_required": True,
                "agent_id": agent_id, "agent_name": agent_name,
                # 2026-11-06 (operator SSOT instruction) — "Source:
                # postback triggered manually/by {agent}"
                # (event_agents.py:_render_order_cancelled).
                "source_type": "process", "source_name": "postback",
            },
        )
    except Exception as log_e:
        logger.error(f"[CANCEL-ALERT] log record failed for order_id={order_id}: {log_e}")


def _postback_broadcast_fanout(
    *,
    status: str,
    order_id,
    account: str,
    masked: str,
    symbol: str,
    txn: str,
    qty,
    price,
    broker: str,
    exchange: str = "",
    status_message: str = "",
) -> None:
    """Cache invalidation + WS broadcast trio shared by every broker
    postback handler (Kite inline, Dhan/Groww via _process_broker_postback).

    `broker` — required, no default. Identifies which broker's postback
    this is ("kite" / "dhan" / "groww" / paper's own "paper") so
    `_mcx_postback_qty_to_contracts` applies the right lots↔contracts
    convention — only "kite"/"dhan" trigger the lots→contracts multiply
    (`_MCX_LOTS_CONVENTION_BROKERS`); every other identifier, including
    "paper" (AlgoOrder quantities are already in contracts), passes
    through unconverted. Deliberately has no default so a new caller
    can't silently inherit Kite's lots-conversion behaviour for a broker
    that doesn't use it.

    Steps:
      1. `invalidate("orders")` always
      2. On terminal status: also invalidate `positions`, `holdings`,
         and the raw-DataFrame caches (positions/holdings/margins).
      3. Broadcast `order_update` with the postback payload.
      4. On COMPLETE: broadcast `position_filled` with signed qty
         delta so the frontend can patch its local positions
         table immediately (no waiting for the 5-min poll).
      5. On terminal: broadcast `book_changed` so subscribers can
         refetch their primary loaders in one coordinated pass.

    Best-effort — every step wrapped in try/except so a single
    broadcast failure can't break the postback ACK. Kite's webhook
    will retry on a non-2xx response, so swallowing fan-out errors
    here is safer than propagating.
    """
    from backend.shared.order_limits import BROKER_TERMINAL_STATUSES
    _terminal = str(status or "").upper() in BROKER_TERMINAL_STATUSES

    try:
        invalidate("orders")
        if _terminal:
            _rco_invalidate_terminal_caches(status)

        broadcast(json.dumps({
            "event": "order_update",
            "order_id": order_id, "account": account, "status": status,
            "tradingsymbol": symbol, "transaction_type": txn,
            "quantity": qty, "price": price, "status_message": status_message,
        }))

        if str(status).upper() == "COMPLETE":
            # Provisional fill qty from the postback is in LOTS for MCX/NCO
            # (same convention as Kite's positions intraday fields) — convert
            # to CONTRACTS once, before both downstream consumers, so neither
            # the WS position_filled event nor the post-fill refresh poll
            # under/over-count by lot_size. See _mcx_postback_qty_to_contracts.
            _qty_contracts = _mcx_postback_qty_to_contracts(exchange, symbol, qty, broker)
            _rco_broadcast_position_filled(account, exchange, symbol, txn, _qty_contracts, price, order_id)
            # 2026-10 fix: paper/sim/replay fills never touch a real
            # broker position — all three modes share PaperTradeEngine
            # and fan out through this SAME helper with the one literal
            # broker="paper" (see paper.py:_paper_fanout_terminal) — so
            # polling the real broker for up to 5 attempts on every
            # simulated fill was pure waste, contending with live
            # chase/postback traffic for the same shared conn-service
            # broker session.
            if broker != "paper":
                try:
                    _side_sign = 1 if (txn or "").upper() == "BUY" else -1
                    spawn_retained(
                        _positions_refresh_after_fill(account, symbol, _qty_contracts * _side_sign)
                    )
                except Exception:
                    pass

        if _terminal:
            broadcast(json.dumps({
                "event": "book_changed",
                "account": account, "exchange": exchange,
                "tradingsymbol": symbol, "reason": status,
                "ts": int(_time.time() * 1000),
            }))

        if str(status).upper() == "CANCELLED":
            spawn_retained(
                _opp_send_cancel_alert(account, symbol, txn, qty, status_message or "", order_id)
            )
    except Exception as _be:
        logger.warning(f"postback fan-out failed: {_be}")


# ── Controller-level helpers (_rco_*) ─────────────────────────────────────────
# Extracted from D-grade controller methods to reduce cyclomatic complexity.

async def _rco_kill_paper_mode(row) -> str:
    """Cancel a paper-mode chase row via the engine's canonical cancel path.
    Returns an error string on failure, empty string on success."""
    try:
        from backend.api.algo.paper import get_prod_paper_engine
        eng = get_prod_paper_engine()
        cancelled = eng.cancel_paper_order(row.id)
        if not cancelled:
            return "paper engine no longer tracking"
        return ""
    except Exception as e:
        return f"paper cancel failed: {e}"


def _rco_kill_refuse_live_on_dev(row) -> None:
    """kill_chase's narrower dev-lockdown guard — refuse ONLY the
    live-mode branch (the one that reaches a real broker.cancel_order
    call via `_rco_kill_live_mode`). Paper/sim/shadow/replay kills never
    touch the real broker regardless of branch, so they stay allowed on
    dev — deliberately narrower than `_refuse_broker_mutation_on_dev`'s
    unconditional use in modify_order/cancel_order/cancel_all_orders,
    which ALWAYS target a real broker order by construction. Extracted
    to its own function (rather than inlined in kill_chase) so the two
    extra decision points this check adds (the `if` and the `or` inside
    `row.mode or ""`) don't push kill_chase's own cyclomatic complexity
    past the radon D-grade gate.
    """
    if (row.mode or "").lower() == "live":
        _refuse_broker_mutation_on_dev("kill")


async def _mo_refuse_halt_on_qty_increase(order_id: str, new_quantity: int) -> None:
    """audit-1/F6 — refuse a quantity-INCREASING modify of a LIVE
    AlgoOrder row while HALT (`execution.halt_live_trading`) is engaged.

    `PUT /{order_id}` (`modify_order`, below) checked the dev-lockdown
    guard (`_refuse_broker_mutation_on_dev`) but never read HALT at all,
    so a resize-UP of a live order reached the broker even with HALT on
    — the one manual-order path the ticket/basket halt gates
    (`orders_place.py:_opp_live_check_mode_gates`,
    `orders_basket.py`'s own `_halt` read) didn't cover. The MCP
    `modify_order` tool (`lab.py:_mcp_modify_live`) calls
    `OrdersController.modify_order.fn` directly, so it inherits this
    fix with no separate edit.

    Only a genuine size INCREASE is gated — a resize-DOWN, or a
    price/trigger/order_type-only modify, is risk-REDUCING and stays
    allowed, the same way cancel/kill already bypass HALT entirely
    (HALT exists to stop NEW broker risk, not to freeze every mutation).
    `modify_order` only calls this helper when `data.quantity is not
    None`, so a price-only modify never reaches here at all.

    Scoped to `(row.mode or "").lower() == "live"` — mirrors
    `_rco_kill_refuse_live_on_dev`'s own mode-scoped-wrapper convention
    immediately above (a dedicated helper, not inlined), even though
    `modify_order`'s own `_refuse_broker_mutation_on_dev` dev-lockdown
    call is deliberately UNCONDITIONAL (see that function's docstring:
    modify_order "ALWAYS target[s] a real broker order by
    construction"). HALT is specifically the prod kill switch for LIVE
    trading actions, so this new gate classifies by the row's own
    `mode` field the same way every other "is this a live action" check
    in this codebase does (`_opp_live_check_mode_gates`,
    `_bk_resolve_effective_mode`) — a paper/sim/shadow/replay AlgoOrder
    row is never subject to this prod kill switch, regardless of
    quantity direction.

    Fails OPEN on a DB lookup failure or an unresolvable/missing row —
    same convention as `cancel_order`'s own inline exchange lookup
    elsewhere in this file, and `_al_modify_fetch_order_meta`'s own
    docstring ("Returns (None, None) when the row does not exist or the
    DB call fails"). Safe in practice: whenever a quantity is present,
    `_al_modify_resolve_qty` (called later in `modify_order`) already
    fails CLOSED on an unresolvable exchange/symbol for the SAME row —
    a genuinely down DB still blocks the modify overall, just via that
    existing message rather than this one.

    Deliberately a SEPARATE query from `_al_modify_fetch_order_meta`
    (not a shared/extended helper) — several existing tests
    (`test_modify_order_route_mcx_qty.py`,
    `test_actions_live_modify_qty_translate.py`) patch that function
    and assert it returns a 2-tuple `(exchange, symbol)`; widening its
    return shape would break those mocks for no benefit, since this
    check needs different fields (`quantity`, `mode`) for a different
    purpose (HALT gating, not lot-size translation).
    """
    try:
        from sqlalchemy import select as _sel
        from backend.api.database import async_session as _as
        from backend.api.models import AlgoOrder as _AO
        async with _as() as _s:
            _row = (await _s.execute(
                _sel(_AO).where(_AO.broker_order_id == order_id)
            )).scalar_one_or_none()
    except Exception:
        return
    if _row is None:
        return
    if (_row.mode or "").lower() != "live":
        return
    try:
        from backend.api.routes.orders_leg_checks import open_sizes, resting_fill
        _done = await resting_fill(_row, order_id)
        _, _now, _after = open_sizes(_row, int(new_quantity), _done)  # unfilled, not total
    except (TypeError, ValueError):
        _now, _after = 0, int(new_quantity)
    if _after <= _now:
        return
    from backend.shared.helpers.settings import get_bool_fresh
    if await get_bool_fresh("execution.halt_live_trading", False):
        raise HTTPException(
            status_code=403,
            detail="LIVE halted — HALT switch is ON; quantity increase refused",
        )


async def _rco_kill_live_mode(row) -> str:
    """Cancel a live-mode chase row at the broker. Returns error string on
    failure, empty string on success. Marks the broker_order_id as killed
    before the broker call so the chase loop sees the flag even if a poll
    lands between cancel and DB mark."""
    from backend.brokers import get_broker
    if not str(row.account or "").strip():
        return "no account on row"
    if not (row.broker_order_id or "").strip():
        return "no broker_order_id on row"
    try:
        broker = get_broker(str(row.account))
    except Exception as _ge:
        return f"broker not loaded for {row.account}: {_ge}"
    try:
        from backend.api.algo.chase import mark_killed
        mark_killed(str(row.broker_order_id))
    except Exception:
        pass
    try:
        await order_to_thread(
            broker.cancel_order,
            str(row.broker_order_id),
            variety="regular",
        )
        return ""
    except Exception as e:
        return f"broker cancel failed: {e}"


# `_rco_preview_empty_plan`/`_rco_preview_degraded_message`/
# `_preview_check_broker_gates`/`_preview_template_meta` removed
# (Bracket/Template-GTT removal, T3.1 + T3.6, 2026-11) — all four served
# only the `/orders/ticket/preview` route (`ticket_preview`), itself
# deleted in T3.6 along with `TicketPreviewRequest`/`TicketPreviewResponse`
# (schemas.py) — confirmed zero remaining callers (frontend's own caller
# was removed in T3.3/T3.4).






# Module-level, process-lifetime "already warned" set — see
# _pb_verify_shared_token's docstring. One entry per broker_id, so the
# CRITICAL log fires once per process start (not once per postback,
# which could arrive frequently under active trading) if a broker's
# secret is genuinely unconfigured.
_PB_TOKEN_WARNED: set[str] = set()


def _pb_verify_shared_token(request: Request, broker_id: str) -> bool:
    """Verify a shared-secret token query param for brokers with no native
    webhook signature scheme (Dhan, Groww) — see orders_postback.py's
    _pb_verify_signature for the HMAC-based equivalent Kite gets, since
    Kite's postback carries a real per-message checksum and Dhan/Groww's
    do not.

    2026-09 council audit fix (risk + architect council members
    independently found this): /dhan_postback and /groww_postback had
    guards=[] with NO authentication at all — any POST to these public,
    internet-reachable endpoints was trusted. For Groww specifically
    (account is always "" — Groww's payload carries no account
    identifier), the fallback order-matching path in
    _pb_fallback_lookup_row needs no order_id and no account, just a
    guessed symbol+side+qty within a 60s window matched across EVERY
    account on the platform. A forged "COMPLETE" fill flows straight
    into template-attach, which places real GTT/wing orders at the
    broker sized off the attacker-supplied fill price.

    Reads a per-broker shared secret from secrets.yaml (key
    "<broker_id>_postback_token", e.g. "dhan_postback_token") that the
    operator generates once and appends as a query string to the webhook
    URL configured in that broker's own partner dashboard — e.g.
    https://ramboq.com/api/orders/dhan_postback?token=<secret>. Dhan and
    Groww don't sign their webhook payloads, so there's no per-message
    HMAC to verify (unlike Kite); a static shared secret in the URL is
    the standard fallback for a webhook sender that doesn't support
    request signing.

    TRANSITIONAL fail-open: if no secret is configured yet for this
    broker (key absent/empty in secrets.yaml — true for every existing
    deployment until the operator configures it), returns True so
    deploying this fix doesn't immediately break existing Dhan/Groww
    webhook processing that was already relying on the unauthenticated
    endpoint. Logs a CRITICAL line once per process so the gap can never
    be silently missed — configure the secret (and update the broker's
    dashboard URL to include it) to actually close it.
    """
    import hmac as _hmac
    from backend.shared.helpers.utils import secrets as _secrets

    key = f"{broker_id}_postback_token"
    expected = str(_secrets.get(key) or "").strip()
    if not expected:
        if broker_id not in _PB_TOKEN_WARNED:
            _PB_TOKEN_WARNED.add(broker_id)
            logger.critical(
                "[POSTBACK-AUTH] %s: no '%s' configured in secrets.yaml — "
                "this webhook endpoint is UNAUTHENTICATED and internet-"
                "reachable. Generate a secret, add '%s: <secret>' to "
                "secrets.yaml, and append '?token=<secret>' to the webhook "
                "URL configured in %s's partner dashboard to close this gap.",
                broker_id, key, key, broker_id,
            )
        # #56 G15: once the tokens are configured, the operator sets
        # `orders.postback_require_token` and an unconfigured broker fails closed.
        from backend.shared.helpers.settings import get_bool
        return not get_bool("orders.postback_require_token", False)
    supplied = request.query_params.get("token", "")
    return _hmac.compare_digest(expected, str(supplied))


# The retry-attach template-apply cluster (_rco_attached_gtts_already_set,
# _rco_annotate_retry_detail, _rco_run_template_attach) was removed
# (Bracket/Template-GTT removal, T3.1, 2026-11) along with the
# /retry-template route and backend/api/algo/template_attach.py.



async def _rco_dispatch_kill(row) -> str:
    """Dispatch the mode-appropriate cancel for a chase row.
    Returns an error string on failure, empty string on success.
    """
    mode = (row.mode or "").lower()
    if mode == "paper":
        return await _rco_kill_paper_mode(row)
    if mode == "live":
        return await _rco_kill_live_mode(row)
    return ""


# Moved verbatim to orders_kill (re-exported; same objects).
from backend.api.routes.orders_kill import (  # noqa: E402,F401
    _rco_apply_kill_status,
    _KILL_RETRYABLE_STATUSES,
    _rco_kill_already_terminal_response,
    _rco_kill_predates_current_session,
    _rco_kill_force_resolve_stale,
    _RCO_KILL_GONE_HINTS,
    _rco_kill_error_looks_gone,
)


# ── 2026-10-23 Kill / CANCEL_FAILED lifecycle fix ───────────────────────
# Three linked bugs in the kill path (see .claude/PLAN.md cluster 1A):
#   1. Kill was keyed only by a `broker_order_id` snapshot read at click
#      time — if chase had just cancelled-and-replaced under a NEW id in
#      the window around the click, the broker cancel targeted a dead
#      id, failed, and the row was wrongly stamped CANCEL_FAILED while
#      chase kept chasing under the new id, unaware. Fixed via
#      `chase.mark_order_killed()` (algo-order-id-keyed, survives a
#      broker_order_id swap — see its own docstring) plus a fresh
#      re-read of the row's current state right before dispatching the
#      broker cancel.
#   2. The HTTP response always returned `ok: true` even when the
#      broker cancel genuinely failed. Fixed below — `ok` now reflects
#      whether the row actually ended up CANCELLED (or was already
#      resolved).
#   3. A CANCEL_FAILED row could never be re-killed (gate required
#      status == "OPEN"), and never aged out on its own. Fixed: the
#      gate now also accepts CANCEL_FAILED, a retry first checks real
#      broker truth (the earlier failed attempt may have actually
#      landed), and a retry whose broker call ALSO fails force-resolves
#      a row that predates the current trading session — a day-validity
#      order genuinely cannot still be resting from a prior session.



async def _rco_kill_resolve_cancel_failed(row) -> "str | None":
    """For a CANCEL_FAILED retry, consult the canonical single-order-view
    accessor (`orders_helpers.get_broker_order_truth`) BEFORE attempting
    another broker cancel call — the earlier failed attempt may have
    actually landed at the broker (or the order may have since filled),
    just never reflected onto this row. Returns the resolved terminal
    status ('CANCELLED'/'FILLED'/'REJECTED') when broker truth already
    answers the question; `None` when the order is genuinely still
    resting at the broker, or when broker truth is unavailable — either
    way a real cancel attempt is still required.
    """
    broker_order_id = str(getattr(row, "broker_order_id", "") or "")
    if not broker_order_id:
        return None
    try:
        from backend.api.routes.orders_helpers import get_broker_order_truth
        truth = await get_broker_order_truth(broker_order_id)
    except Exception:
        return None
    if not truth.available or truth.algo_status is None:
        return None
    if truth.algo_status in ("CANCELLED", "FILLED", "REJECTED"):
        return truth.algo_status
    return None



async def _rco_kill_finish_resolved(s, row, resolved) -> "dict | None":
    """Apply a CANCEL_FAILED retry's broker-truth answer and build the kill
    response; None when truth did not resolve it. FILLED goes through the shared
    truth writer (#56 G5), the rest write status + detail directly."""
    if resolved is None:
        return None
    from datetime import datetime, timezone
    from backend.api.algo.order_events import write_event as _write_event
    if resolved == "FILLED":
        from backend.api.routes.orders_helpers import apply_order_truth, get_broker_order_truth
        await apply_order_truth(row.id, await get_broker_order_truth(str(row.broker_order_id)))
    else:
        row.status = resolved
        row.detail = (row.detail or "")[:200] + f" · resolved via broker truth: {resolved}"
        await s.commit()
        from backend.api.routes.orders_partial_fill import settle_ended_orders
        await settle_ended_orders([row.id])  # #212: a part fill before the cancel
    ok = resolved != "FILLED"
    invalidate("orders")
    await _write_event(
        row.id, "killed", f"Chase kill resolved via broker truth: {resolved}",
        payload={"err": None if ok else f"order {resolved} at broker",
                 "ts": datetime.now(timezone.utc).isoformat()},
    )
    return {"ok": ok, "status": resolved,
            "err": None if ok else f"order already {resolved.lower()} at broker"}


async def _rco_kill_resolve_dispatch_race(s, row, row_id: int) -> "tuple[str, object, bool]":
    """Dispatch the broker-level cancel for *row*; if it fails WHILE
    chase is still actively running this exact row, re-resolve the
    row's CURRENT broker_order_id and retry once against the fresh id
    before giving up — closing the race where the operator's earlier
    read and this dispatch straddle a chase cancel-and-replace cycle
    that swapped in a brand-new broker_order_id.

    Returns (err_msg, row_to_use, pending):
      - `pending=True` means chase is STILL actively resolving this row
        after the retry also failed — the caller must NOT write any
        terminal status here. Chase's own loop (already aware of the
        algo-order-level kill intent `kill_chase` marked earlier) owns
        finalizing this row; a blind write here could stomp chase's
        own correct terminal write with a stale derived guess.
    """
    from backend.api.algo.chase import is_chase_active, mark_killed

    old_id = str(getattr(row, "broker_order_id", "") or "")
    err_msg = await _rco_dispatch_kill(row)
    if not err_msg or not is_chase_active(row_id):
        return err_msg, row, False

    # `row` is already identity-mapped in session `s` — a plain re-SELECT
    # by primary key within the SAME session returns the SAME cached
    # Python object (SQLAlchemy identity map), NOT a fresh read from the
    # DB. `session.refresh()` is the correct idiom to pick up a change
    # chase's OWN (different) session may have committed in the
    # meantime — e.g. its cancel-and-replace writing a new
    # broker_order_id via `_sync_algo_order_id`.
    try:
        await s.refresh(row)
    except Exception:
        return err_msg, row, False
    new_id = str(getattr(row, "broker_order_id", "") or "")
    if not new_id or new_id == old_id:
        # Nothing changed — the failure wasn't caused by a
        # broker_order_id swap, so a blind retry wouldn't help.
        return err_msg, row, False

    mark_killed(new_id)
    retry_err = await _rco_dispatch_kill(row)
    if not retry_err:
        return "", row, False
    if is_chase_active(row_id):
        return retry_err, row, True
    return retry_err, row, False


async def _rco_kill_apply_status_without_stomping(s, row, err_msg: str) -> None:
    """Re-check the row's CURRENT persisted status before writing a
    derived CANCELLED/CANCEL_FAILED guess — a concurrent chase terminal
    write (fire-and-forget, committed via a DIFFERENT session/
    transaction) may have already resolved this row while this request
    was dispatching the broker cancel above. Never overwrite an
    already-final (FILLED/REJECTED) or already-CANCELLED status with a
    stale derived one."""
    from sqlalchemy import select as _sql_select3
    from backend.api.models import AlgoOrder as _AlgoOrder3, ALGO_ORDER_FINAL_STATUSES
    fresh_status = (await s.execute(
        _sql_select3(_AlgoOrder3.status).where(_AlgoOrder3.id == row.id)
    )).scalar_one_or_none()
    if fresh_status in ALGO_ORDER_FINAL_STATUSES or fresh_status == "CANCELLED":
        row.status = fresh_status
        return
    _rco_apply_kill_status(row, err_msg)










async def _subscribe_filled_pairs(pairs: "list[tuple[str, str]]") -> None:
    """Wake the performance task and subscribe newly-filled instruments'
    ticker tokens so live ticks are addressable by symbol immediately,
    instead of waiting up to 5 minutes for the next `_task_performance`
    cycle's own `subscribe_with_sym()` call.

    Shared by every fill-detection path that can mark an AlgoOrder row
    FILLED outside — or in addition to — the primary Kite postback flow:
    Dhan/Groww postback, the open-order-watchdog reconcile sweep, the
    admin/per-card reconcile endpoints, and chase's own terminal-fill
    update. `pairs` is a list of (tradingsymbol, exchange) in Kite
    canonical form (matches `AlgoOrder.symbol` / `AlgoOrder.exchange`
    and the Dhan/Groww-normalised tradingsymbol).

    Deliberately uses `subscribe_with_sym()`, NOT the bare `subscribe()`.
    Plain `subscribe()` registers the token with the ticker's live socket
    so Kite starts streaming it, but it does NOT populate
    `_token_to_sym` / `_sym_to_token` — every tick is then published to
    the SSE bus with `sym=""`, and every symbol-keyed frontend consumer
    (`symbolStore`'s `getSnapshot(sym)`) silently drops it. The tick only
    becomes usable once the next `_task_performance` cycle's
    `subscribe_with_sym()` backfills the symbol mapping — i.e. the exact
    "lags up to 5 minutes" symptom this function exists to close.

    Best-effort: kick_performance() always fires on a non-empty call;
    token resolution + subscribe is skipped (not raised) on any failure
    or when a pair can't be resolved to a token.
    """
    try:
        from backend.api.background import kick_performance
        kick_performance()
        if not pairs:
            return
        from backend.api.persistence.instruments_store import get_or_fetch_instruments
        from backend.brokers.kite_ticker import get_ticker

        _ticker = get_ticker()
        _tok_cache: dict[str, dict] = {}
        batch: list[tuple[int, str]] = []
        for sym, exch in pairs:
            sym_u  = str(sym or "").upper()
            exch_u = str(exch or "").upper()
            if not sym_u or not exch_u:
                continue
            tok_map = _tok_cache.get(exch_u)
            if tok_map is None:
                tok_map = await get_or_fetch_instruments(exch_u)
                _tok_cache[exch_u] = tok_map
            tok = tok_map.get((sym_u, exch_u))
            if tok:
                batch.append((int(tok), sym_u))
        if batch:
            await _ticker.subscribe_with_sym_async(batch)
            logger.info(
                f"post-fill resubscribe: {[s for _, s in batch]}"
            )
    except Exception as _sub_exc:
        logger.warning(f"post-fill resubscribe failed: {_sub_exc}")


async def _groww_handle_complete_fill(body: dict, symbol: str) -> None:
    """Wake the performance task and subscribe the filled instrument's ticker token.

    Called only when the mapped kite_status is ``COMPLETE``.
    Groww exchange strings are normalised to Kite canonical names via
    ``_GROWW_EXCHANGE_TO_KITE`` before the instrument lookup. Delegates
    to `_subscribe_filled_pairs` (shared with the reconcile/chase gap
    fixes) for the actual kick + resolve + subscribe_with_sym.
    """
    raw_exchange  = str(body.get("exchange") or body.get("segment") or "").upper()
    kite_exchange = _GROWW_EXCHANGE_TO_KITE.get(raw_exchange, raw_exchange)
    await _subscribe_filled_pairs([(symbol, kite_exchange)])


class OrdersController(Controller):
    path = "/api/orders"
    guards = [auth_or_demo_guard]

    @get("/")
    async def list_orders(self, request: Request) -> OrdersResponse:
        try:
            await ensure_lot_index()
            resp = await get_or_fetch("orders", _fetch_orders, ttl_seconds=_ORDERS_TTL)
            # Mask account codes for everyone who is NOT admin/designated.
            # Copy-not-mutate so the shared cache doesn't keep the masked
            # codes (was the demo→signin lag bug — first masked caller
            # poisoned the cached resp for subsequent admin requests).
            if should_mask_accounts(request):
                import msgspec as _ms
                return _ms.structs.replace(
                    resp,
                    rows=[_ms.structs.replace(
                        r, account=mask_account(r.account)
                    ) for r in resp.rows],
                )
            return resp
        except Exception as e:
            logger.error(f"Orders API error: {e}")
            raise internal_http_error(e, context="orders")

    @get("/algo/recent")
    async def list_algo_orders(self, request: Request, n: int = 100, mode: str = "all") -> list[AlgoOrderInfo]:
        """
        Recent agent-generated orders from the algo_orders table.

        `mode`:
          - "all"  (default) → every row, newest first, including mode='draft'
            rows. Order-log tab on the agents page uses this so operators see
            every real/simulated/staged fire with a single fetch.
          - "live" → mode='live'   only
          - "sim"  → mode='sim'    only
          - "paper" → mode='paper'  only
          - "replay" → mode='replay' only
          - "shadow" → mode='shadow' only
          - "draft" → mode='draft'  only (staged orders that never reach a
            broker — see the module-level draft-order notes above)

        No validation is performed on `mode`: any other value, including a
        typo, falls through to the unfiltered "all" behaviour with no 422.
        This differs from `/api/admin/pnl/by-agent`, which rejects unknown
        values.

        Response includes `initial_price` (the LIMIT price = sim's LTP at
        trigger time, or the broker-submitted price in live mode), so the
        UI can show "SELL 50 NIFTY @ ₹175.50" inline.
        """
        from sqlalchemy import desc, select as sql_select
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        async with async_session() as s:
            q = sql_select(AlgoOrder).order_by(desc(AlgoOrder.id)).limit(max(1, min(n, 500)))
            if mode in ("live", "sim", "paper", "replay", "shadow", "draft"):
                q = q.where(AlgoOrder.mode == mode)
            rows = (await s.execute(q)).scalars().all()
            child_map = await _fetch_child_order_ids(s, [r.id for r in rows])
            agent_name_map = await _fetch_agent_name_map(s, [r.agent_id for r in rows])
        # Mask account codes for everyone who is NOT admin/designated.
        # Partner JWTs see masked codes too (audit fix). Same masking
        # the /performance grids apply — turns ZG0790 into ZG####.
        do_mask = should_mask_accounts(request)
        masked_acct = mask_account if do_mask else (lambda a: a)
        return [_chase_row_to_info(r, masked_acct, child_map, agent_name_map) for r in rows]

    @get("/chases/active")
    async def list_active_chases(self, request: Request) -> list[AlgoOrderInfo]:
        """In-flight chase orders — algo_orders rows in OPEN state
        across paper / live / shadow. Sorted newest-first.

        Two cheap inline reconciles before returning so the card
        never surfaces an order that's already dead (operator: "how
        can an order present in chase in flight when they are no
        open orders"):
          1. paper rows whose id isn't in the paper engine's open
             set — marked UNFILLED in DB, dropped from response.
          2. live rows with no broker_order_id (placement never
             succeeded) — marked REJECTED in DB, dropped.
          3. live rows WITH a broker_order_id reconcile via the
             canonical single-order-view accessor (2026-10-23 order-poll
             consolidation — see the module-level note above
             `_single_row_locked_update`).

        Live rows that DO carry a broker_order_id and resolve as
        genuinely in-flight are trusted; the operator-triggered
        reconcile endpoint does a forced-fresh broker round-trip when
        they want a thorough sweep.

        2026-10 fix (lock scoping, preserved by the 2026-10-23
        consolidation above) — this panel is polled every ~3s from
        several simultaneously-mounted UI components (`/orders`,
        `SymbolPanel`, `ActivityLogModal`), so it must never take a row
        lock across the whole unlocked batch on every poll. Each
        per-mode helper below only ever opens a session + takes a lock
        for a row it has ALREADY determined (via a cheap, lock-free
        check) needs a write — `get_broker_order_truth` itself does no
        DB work at all, and `apply_order_truth` scopes its own lock to
        exactly one row. The common case (nothing to reconcile) still
        takes zero locks. No alert fires from this endpoint — see
        `backend/api/algo/order_poll.py`'s module docstring for why
        alerting is reserved for the automatic background correctors
        (the watchdog, the periodic sweep, postback's follow-up) and
        deliberately excluded here (polled every ~3s — would spam).
        """
        from sqlalchemy import desc, select as sql_select
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder

        # Snapshot paper engine's open-order ids ONCE before the DB
        # query so we don't pay for the lock on every row.
        _paper_open_ids = _chase_snapshot_paper_open_ids()

        # Snapshot live broker orders (cached 15 s in get_or_fetch).
        # Operator: "once chase reconciled and order completed it should
        # not show in chase reconcile card. example GOLDM 146000 strike
        # completed but still listed." Postbacks can drop, leaving the
        # row stuck at OPEN; the panel polled /chases/active every 3 s
        # but never round-tripped to the broker, so a FILLED order kept
        # rendering until the operator clicked Reconcile (which also
        # had the KiteConnection bug — separate fix in this commit).
        # Inline broker lookup uses the existing /api/orders cache so we
        # pay 1 broker.orders() per account per 15 s, not 1 per 3 s poll.
        # Fed into `get_broker_order_truth(..., broker_status_by_id=...)`
        # per row below so a sweep over many rows costs one fetch, not
        # one per row.
        _broker_status_by_id = await _chase_snapshot_broker_status_by_id()

        async with async_session() as s:
            # Audit fix (H-1) — also include CANCEL_FAILED rows so the
            # operator sees orders where the Kill click hit a broker
            # failure. Pre-fix these rows fell off the chase grid
            # (status != OPEN) and the operator had no surface short of
            # browsing /orders. The order is still LIVE at the broker;
            # recovery is via Reconcile or another Kill attempt.
            # 2026-10 fix — exclude mode='draft'. Every mode other than
            # 'paper'/'live' falls through to kept.append(r) below
            # unconditionally, so a draft row (status='OPEN' by
            # construction, never cleaned up by a chase/postback since
            # it never reaches a broker) would otherwise sit in this
            # "in-flight chase" panel forever.
            #
            # UNLOCKED read — no `.with_for_update()` here. Deliberately
            # NOT given the FINAL-status write-refuse guard the
            # postback/chase paths have — reconcile is the repair path
            # that corrects stuck rows from broker truth, so it must be
            # able to write any status (enforced per-row by
            # `apply_order_truth` / `_single_row_locked_update` below,
            # not here).
            unlocked_rows = (await s.execute(
                sql_select(AlgoOrder)
                .where(
                    AlgoOrder.status.in_(["OPEN", "CANCEL_FAILED"]),
                    AlgoOrder.mode != "draft",
                )
                .order_by(desc(AlgoOrder.id))
                .limit(500)
            )).scalars().all()

            kept: list = []
            filled_ids: list[int] = []
            for r in unlocked_rows:
                mode = (r.mode or "").lower()
                if mode == "paper":
                    if await _rco_reconcile_paper_row(r, _paper_open_ids):
                        continue
                elif mode == "live":
                    if not (r.broker_order_id or "").strip():
                        if await _rco_reconcile_no_id_row(r):
                            continue
                    else:
                        dropped, filled = await _rco_reconcile_live_row(
                            r, _broker_status_by_id,
                        )
                        if dropped:
                            if filled:
                                filled_ids.append(r.id)
                            continue
                kept.append(r)

            # Bracket (template-exit) held-row surfacing removed (2026-11,
            # Track 3 cleanup) — this used to query FILLED rows carrying a
            # `hold_json.category == "template_exit"` so the operator could
            # release a withheld Bracket exit from this same card. The
            # category value was permanently unreachable the moment T3.1
            # deleted `order_hold_gate.hold_template_exit()` (the only
            # writer) and `HoldCategory.TEMPLATE_EXIT` itself — nothing has
            # created such a row since, and nothing ever will again. The
            # matching frontend predicate this relied on
            # (`isHeldPendingReleaseState()`) was already removed from the
            # frontend entirely (T3.4), so this backend-side query had been
            # feeding a dead frontend branch for a while before being
            # removed here too.
            kept = sorted(kept, key=lambda r: r.id, reverse=True)

            child_map = await _fetch_child_order_ids(s, [r.id for r in kept])
            agent_name_map = await _fetch_agent_name_map(s, [r.agent_id for r in kept])

        # Template-attach-on-reconcile fan-out removed (Bracket/
        # Template-GTT removal, T3.1, 2026-11) — it called
        # `_maybe_fire_template_attach_for_reconcile`, deleted along
        # with `backend/api/algo/template_attach.py`.
        do_mask = should_mask_accounts(request)
        masked_acct = mask_account if do_mask else (lambda a: a)
        return [_chase_row_to_info(r, masked_acct, child_map, agent_name_map) for r in kept]

    @post("/chases/{algo_order_id:int}/kill", guards=[admin_guard])
    async def kill_chase(self, algo_order_id: int, request: Request) -> dict:
        """Cancel an in-flight chase — best-effort across paper, live,
        and shadow modes. Admin-only.

        - Paper: delegate to engine.cancel_paper_order() which writes the
          canonical AlgoOrderEvent(kind='cancel') row and flips DB status
          via _safe_update_algo_order_cancel.
        - Live: call broker.cancel_order(variety, broker_order_id).
        - Shadow: just flip the row's status (nothing real to cancel).
        Sets AlgoOrder.status='CANCELLED' (or CANCEL_FAILED on error) and
        writes a 'killed' event so the timeline reflects the operator action.

        2026-10-23 Kill-lifecycle fix (see `_rco_kill_already_terminal_response`
        and friends above for the per-bug rationale):
        - Re-killable: a row already at CANCEL_FAILED may be re-killed
          (not just OPEN) — it is deliberately non-final; the earlier
          cancel may have failed while the order was still genuinely
          resting, or it may already be resolved at the broker.
        - `ok` in the response reflects whether the kill actually
          succeeded (row ended up CANCELLED/resolved-non-FILLED), never
          a blanket `true`.
        - The algo-order-id-level kill intent (`chase.mark_order_killed`)
          is set BEFORE any broker I/O and BEFORE re-reading the row's
          current broker_order_id, so a concurrently-running chase loop
          sees the kill regardless of which broker_order_id it is
          currently chasing under.
        """
        from sqlalchemy import select as _sql_select
        from datetime import datetime, timezone
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from backend.api.algo.order_events import write_event as _write_event
        from backend.api.algo.chase import mark_order_killed, mark_killed

        async with async_session() as s:
            row = (await s.execute(
                _sql_select(AlgoOrder).where(AlgoOrder.id == algo_order_id)
            )).scalar_one_or_none()
            if row is None:
                raise HTTPException(status_code=404, detail="order not found")
            if row.status not in _KILL_RETRYABLE_STATUSES:
                return _rco_kill_already_terminal_response(row.status)

            _rco_kill_refuse_live_on_dev(row)

            was_cancel_failed = row.status == "CANCEL_FAILED"

            # Mark the kill intent at the ALGO-ORDER level first, before
            # any broker call — a concurrently-running chase loop may be
            # mid cancel-and-replace right now, under a broker_order_id
            # different from the one we're about to read below. Marking
            # this signal first means the chase loop's very next guard
            # check (`_ch_loop_guards` / `_ch_post_replace_kill_check`)
            # sees the kill regardless of timing.
            mark_order_killed(algo_order_id)
            if (row.broker_order_id or "").strip():
                mark_killed(str(row.broker_order_id))

            if was_cancel_failed:
                _done = await _rco_kill_finish_resolved(s, row, await _rco_kill_resolve_cancel_failed(row))
                if _done is not None:
                    return _done

            _row_id = row.id

        # Re-resolve the row's CURRENT state in a fresh read right
        # before dispatching the broker cancel — narrows the staleness
        # window between the gate check above and the real broker call.
        # The remaining window is closed by the algo-order-level kill
        # intent marked above (a concurrent chase loop self-aborts on
        # its own next check) rather than by this re-read alone.
        async with async_session() as s:
            row = (await s.execute(
                _sql_select(AlgoOrder).where(AlgoOrder.id == _row_id)
            )).scalar_one_or_none()
            if row is None:
                return {"ok": False, "err": "order vanished during kill"}
            if row.status not in _KILL_RETRYABLE_STATUSES:
                # Chase's own loop (now aware of the kill intent marked
                # above) may already have finalized the row between the
                # two reads.
                return _rco_kill_already_terminal_response(row.status)

            err_msg, row, pending = await _rco_kill_resolve_dispatch_race(s, row, _row_id)
            if pending:
                # Chase is mid-replace: no terminal write here (its loop owns it);
                # the kill intent is persisted so a restart never resumes it (G4).
                invalidate("orders")
                from backend.api.algo.kill_intent import persist_kill_intent
                await persist_kill_intent(_row_id)
                return {
                    "ok": False, "pending": True, "status": "OPEN",
                    "err": "chase is still cancelling the replacement "
                           "order — retry shortly",
                }
            if (err_msg and was_cancel_failed
                    and _rco_kill_error_looks_gone(err_msg)
                    and _rco_kill_predates_current_session(row)):
                _rco_kill_force_resolve_stale(row, err_msg)
                err_msg = ""
            else:
                await _rco_kill_apply_status_without_stomping(s, row, err_msg)
            await s.commit()
            _final_status = row.status

        invalidate("orders")
        from backend.api.routes.orders_partial_fill import settle_ended_orders
        await settle_ended_orders([_row_id])  # #211: book a part fill
        await _write_event(
            _row_id, "killed",
            f"Chase killed by operator{' (' + err_msg + ')' if err_msg else ''}",
            payload={"err": err_msg or None,
                     "ts": datetime.now(timezone.utc).isoformat()},
        )
        return {"ok": not bool(err_msg), "err": err_msg or None, "status": _final_status}

    # The /retry-template route itself was removed (Bracket/
    # Template-GTT removal, T3.1, 2026-11) along with
    # backend/api/algo/template_attach.py.

    @post("/algo/reconcile")
    async def reconcile_algo_orders(self, request: Request) -> dict:
        """Admin sweep — re-syncs stale OPEN algo_orders rows against the
        broker via the canonical single-order-view accessor
        (`orders_helpers.py:get_broker_order_truth` / `apply_order_truth`).
        Operator-triggered after observing rows stuck at OPEN when the
        broker has already moved the order to a terminal status
        (postback miss, network drop, etc.).

        2026-10-23 (order-poll consolidation) — previously this route
        ran its own `_rco_reconcile_account`/`_rco_reconcile_one_row`
        logic, which unconditionally guessed UNFILLED whenever the
        broker no longer carried the order_id — including a transient
        API glitch or an empty response. Now: an unavailable broker
        response leaves the row untouched ("missing" below means
        *unavailable, left untouched*, not "confirmed gone" — see
        `OrderTruth.available`'s own docstring), never a guess.
        `invalidate("orders")` busts the 15s broker-snapshot cache
        FIRST so this operator-triggered sweep always reads fresh
        broker state, not up to 15s of staleness. `withhold_if_active`
        protects against finalizing a row the chase engine is actively
        mid-retry on (same `_pb_should_withhold_status` guard every
        other writer in this codebase now shares).
        """
        if not is_admin_request(request):
            raise HTTPException(status_code=403, detail="admin only")

        from sqlalchemy import select as _sql_select
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from backend.api.routes.orders_helpers import (
            get_broker_order_truth, apply_order_truth, _broker_order_snapshot,
        )

        # Pull every live OPEN algo_orders row.
        async with async_session() as s:
            rows = (await s.execute(
                _sql_select(AlgoOrder).where(
                    AlgoOrder.mode == "live",
                    AlgoOrder.status.in_(("OPEN", "CANCEL_FAILED")),
                )
            )).scalars().all()

        if not rows:
            return {"scanned": 0, "updated": 0, "missing": 0}

        invalidate("orders")
        broker_status_by_id = await _broker_order_snapshot()

        updated = 0
        missing = 0
        filled_ids: list[int] = []
        for r in rows:
            bid = str(r.broker_order_id or "")
            if not bid:
                continue
            truth = await get_broker_order_truth(bid, broker_status_by_id)
            if not truth.available:
                missing += 1
                continue
            if truth.algo_status is None:
                continue
            if await apply_order_truth(r.id, truth, withhold_if_active=True):
                updated += 1
                if truth.algo_status == "FILLED":
                    filled_ids.append(r.id)

        if updated:
            invalidate("orders")

        # Re-fetch the freshly-filled rows for attach/subscribe — the
        # `rows` fetched above predate every mutation above (each made
        # in `apply_order_truth`'s own locked session), so their
        # fill_price/filled_quantity/template fields are stale.
        attach_rows: list = []
        if filled_ids:
            async with async_session() as s2:
                attach_rows = (await s2.execute(
                    _sql_select(AlgoOrder).where(AlgoOrder.id.in_(filled_ids))
                )).scalars().all()
        # Template-attach-on-reconcile fan-out removed (Bracket/
        # Template-GTT removal, T3.1, 2026-11) — see the identical note
        # in `list_active_chases` above.
        # Gap fix (2026-10): this sweep can mark a row FILLED without
        # ever going through the primary postback flow (which already
        # kicks the performance task + resubscribes the ticker on
        # fill) — without this, a newly-filled position's WS tick
        # subscription silently waits for the next _task_performance
        # cycle (up to 5 min).
        if attach_rows:
            await _subscribe_filled_pairs(
                [(_r.symbol, _r.exchange) for _r in attach_rows]
            )

        return {"scanned": len(rows), "updated": updated, "missing": missing}

    @post("/{broker_order_id:str}/reconcile")
    async def reconcile_single_order(
        self,
        broker_order_id: str,
        request: Request,
        data: ReconcileSingleRequest,
    ) -> dict:
        """Per-card reconcile — re-sync ONE order against the broker via
        the canonical single-order-view accessor. Operator-triggered
        from the OrderCard Reconcile button so a stuck row can be
        cleared without running the full sweep across every account.

        2026-10-23 (order-poll consolidation) — a missing/unavailable
        broker response now leaves the row untouched with an explicit
        `note`, instead of the old unconditional UNFILLED guess.
        `invalidate("orders")` forces a fresh broker snapshot first —
        an operator clicking Reconcile wants broker truth NOW, not a
        cached read.
        """
        if not is_admin_request(request):
            raise HTTPException(status_code=403, detail="admin only")

        from sqlalchemy import select as _sql_select
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from backend.api.routes.orders_helpers import (
            get_broker_order_truth, apply_order_truth, _broker_order_snapshot,
        )
        from backend.brokers import get_broker

        acct = (data.account or "").strip()
        if not acct:
            raise HTTPException(status_code=400, detail="account required")
        try:
            get_broker(acct)
        except Exception as e:
            raise internal_http_error(
                e, status_code=404, detail=f"account {acct} not loaded",
                context="reconcile account lookup",
            )

        invalidate("orders")
        broker_status_by_id = await _broker_order_snapshot()
        truth = await get_broker_order_truth(broker_order_id, broker_status_by_id)

        async with async_session() as s:
            r = (await s.execute(
                _sql_select(AlgoOrder).where(
                    AlgoOrder.broker_order_id == str(broker_order_id),
                )
            )).scalars().first()

        updated = False
        algo_status = r.status if r is not None else None
        if r is None:
            note = ("broker has no order (no algo row to update)" if not truth.available
                    else f"broker status={truth.raw_broker_status} (no algo row to update)")
        elif not truth.available:
            note = "broker response unavailable for this order_id — left untouched (no guess)"
        elif truth.algo_status is None:
            note = f"broker status={truth.raw_broker_status} (not yet terminal)"
        else:
            updated = await apply_order_truth(r.id, truth, withhold_if_active=True)
            if updated:
                algo_status = truth.algo_status
                note = f"broker status={truth.raw_broker_status} → {truth.algo_status}"
            elif r.status == truth.algo_status:
                note = f"already {truth.algo_status}"
            else:
                note = ("withheld — row is HELD or under an active chase retry, "
                        "or already finalized by another writer")

        if updated:
            invalidate("orders")
            # Gap fix (2026-10): a per-card reconcile can flip a row to
            # FILLED with no postback involved. Re-fetch a fresh row for
            # the attach pipeline — `r` above predates the mutation
            # (made in `apply_order_truth`'s own locked session), so its
            # fill_price/filled_quantity/template fields are stale.
            if algo_status == "FILLED":
                async with async_session() as s2:
                    _fresh = (await s2.execute(
                        _sql_select(AlgoOrder).where(AlgoOrder.id == r.id)
                    )).scalar_one_or_none()
                if _fresh is not None:
                    # Template-attach-on-reconcile fan-out removed
                    # (Bracket/Template-GTT removal, T3.1, 2026-11).
                    await _subscribe_filled_pairs([(_fresh.symbol, _fresh.exchange)])

        return {
            "broker_order_id": str(broker_order_id),
            "broker_status":   truth.raw_broker_status,
            "algo_status":     algo_status,
            "updated":         updated,
            "note":            note,
        }

    @get("/{order_id:int}/events")
    async def order_events(self, order_id: int, request: Request) -> list[AlgoOrderEventInfo]:
        """Per-order event timeline, oldest-first.

        Returns every row in algo_order_events for the given AlgoOrder id.
        account values inside payload_json are masked for non-admin (demo)
        callers so raw account codes are never exposed.
        """
        from sqlalchemy import asc, select as _sql_select
        from backend.api.database import async_session as _async_session
        from backend.api.models import AlgoOrderEvent as _AlgoOrderEvent

        async with _async_session() as s:
            rows = (await s.execute(
                _sql_select(_AlgoOrderEvent)
                .where(_AlgoOrderEvent.order_id == order_id)
                .order_by(asc(_AlgoOrderEvent.ts))
            )).scalars().all()

        # Admin/designated only — partners + demo see masked codes.
        do_mask = should_mask_accounts(request)
        _mask = mask_account_in_text if do_mask else (lambda raw: raw)

        return [
            AlgoOrderEventInfo(
                id=r.id,
                order_id=r.order_id,
                ts=r.ts.isoformat() if r.ts else "",
                kind=r.kind,
                message=r.message,
                payload_json=_mask(r.payload_json),
            )
            for r in rows
        ]

    @get("/events/recent")
    async def recent_order_events(
        self,
        request: Request,
        limit: int = 50,
        status: str = "open",
    ) -> list[AlgoOrderEventInfo]:
        """Recent events for orders whose current status matches the filter.

        Default: status=open — useful for the navbar chase chip to show what's
        happening on actively-chasing orders without listing the whole history.

        status='open'  → OPEN orders only (default)
        status='all'   → every order regardless of status
        status=<other> → exact case-insensitive status match
        """
        from sqlalchemy import asc, desc, select as _sql_select, and_
        from backend.api.database import async_session as _async_session
        from backend.api.models import AlgoOrder as _AlgoOrder, AlgoOrderEvent as _AlgoOrderEvent

        limit = max(1, min(limit, 500))
        status_filter = (status or "open").strip().upper()

        async with _async_session() as s:
            if status_filter == "ALL":
                # All orders — pull latest N events across the full table.
                rows = (await s.execute(
                    _sql_select(_AlgoOrderEvent)
                    .order_by(desc(_AlgoOrderEvent.ts))
                    .limit(limit)
                )).scalars().all()
                # Return oldest-first within the window.
                rows = list(reversed(rows))
            else:
                # Fetch matching order ids first, then their events.
                kite_status = "OPEN" if status_filter == "OPEN" else status_filter
                order_ids_q = (await s.execute(
                    _sql_select(_AlgoOrder.id).where(
                        _AlgoOrder.status == kite_status
                    ).order_by(desc(_AlgoOrder.created_at)).limit(200)
                )).scalars().all()
                if not order_ids_q:
                    return []
                rows = (await s.execute(
                    _sql_select(_AlgoOrderEvent)
                    .where(_AlgoOrderEvent.order_id.in_(order_ids_q))
                    .order_by(asc(_AlgoOrderEvent.ts))
                    .limit(limit)
                )).scalars().all()

        # Admin/designated only — partners + demo see masked codes.
        do_mask = should_mask_accounts(request)
        _mask = mask_account_in_text if do_mask else (lambda raw: raw)

        return [
            AlgoOrderEventInfo(
                id=r.id,
                order_id=r.order_id,
                ts=r.ts.isoformat() if r.ts else "",
                kind=r.kind,
                message=r.message,
                payload_json=_mask(r.payload_json),
            )
            for r in rows
        ]

    @post("/preflight")
    async def preflight_order(self, request: Request) -> dict:
        """
        Pre-validate an order before any broker call.

        Runs four checks: ACCOUNT_UNKNOWN → SEGMENT_INACTIVE → QTY_FREEZE →
        MARGIN_SHORTFALL. Returns ok=true when all pass, or ok=false with a
        structured `blocked[]` list each carrying code / reason / fix / data.

        Gated by jwt_guard (admin) — demo callers get 403 (raised below);
        this endpoint intentionally never proxies to broker on demo
        sessions. Dhan/Groww MARGIN_SHORTFALL is log-only unless their
        `preflight.enforce_margin_*` setting is on; a server-verified
        close is exempt from the margin gate. Kite always enforces.
        """
        from backend.api.algo.actions import run_preflight

        if getattr(request.state, "is_demo", False):
            raise HTTPException(status_code=403,
                detail="Demo: preflight requires an authenticated session.")

        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

        (account, exchange, tradingsymbol, quantity, order_type,
         product, variety, side, price, trigger_price, intent,
         paired_legs) = _rco_parse_preflight_body(body)

        _rco_validate_preflight_params(account, tradingsymbol, quantity, exchange, side)

        from backend.api.routes.orders_helpers import log_order_request as _log_req
        _log_req("preflight", request, account=account, symbol=tradingsymbol,
                 exchange=exchange, side=side, qty=quantity,
                 order_type=order_type, product=product, price=price,
                 expect_lot_size=body.get("expect_lot_size"),
                 display_symbol=body.get("display_symbol"))

        result = await run_preflight(account, {
            "exchange":         exchange,
            "tradingsymbol":    tradingsymbol,
            "quantity":         quantity,
            "order_type":       order_type,
            "product":          product,
            "variety":          variety,
            "transaction_type": side,
            "intent":           intent,
            "price":            price,
            "trigger_price":    trigger_price,
        }, paired_orders=paired_legs)
        from backend.api.routes.orders_leg_checks import signed_in  # #33
        return signed_in(result, account, request)

    # `/orders/ticket/preview` (ticket_preview) removed (Bracket/
    # Template-GTT removal, T3.6, 2026-11) — it was stubbed to an empty
    # plan since T3.1, kept only because the then-unmodified frontend
    # (`OrderTicket.svelte`) still called it on every Chain-tab field
    # change. That caller was removed in T3.3/T3.4 (confirmed zero
    # remaining callers via grep of `frontend/`), so the stub had no
    # remaining purpose.

    @get("/spread-check")
    async def spread_check(
        self,
        tradingsymbol: str,
        exchange: str,
        max_spread_pct: Optional[float] = None,
    ) -> SpreadCheckResponse:
        """Reusable bid-ask spread% check for ONE tradingsymbol+exchange.

        Backs the Chain tab's pre-submission spread gate (operator:
        "if there is too much spread on the offset limit side, it
        should warn ... it should check original and offset orders").
        The frontend (`frontend/src/lib/data/spreadGate.js`) calls this
        once per leg — the parent AND the resolved offset/wing leg —
        and polls it in a bounded loop until the operator confirms,
        edits TP%/SL%/Spread%, or disables the template.

        Deliberately NOT template-aware: the caller resolves operator-
        override-vs-template-default client-side (TemplateBar's new
        Spread% field, default-seeded from `OrderTemplateOut.
        wing_max_spread_pct`) and sends the final number as
        `max_spread_pct`; omitting it falls back to the global
        `templates.wing_max_spread_pct` admin setting via
        `backend.api.algo.spread_check.resolve_max_spread_pct`. No
        template load, no wing chain-scan — safe to poll every few
        seconds (quotes are cached 2s to bound broker-call volume
        across the two legs × the gate's own poll cadence).

        Always 200 with a structured result — `backend.api.algo.
        spread_check` never raises, so a quote-fetch failure degrades
        to `status="error"`/`ok=False`, never a 5xx. Reused by any
        future declarative-agent-grammar metric that wants the same
        bid-ask threshold check (see spread_check.py's own docstring).
        """
        sym  = (tradingsymbol or "").strip().upper()
        exch = (exchange or "").strip().upper()
        if not sym:
            raise HTTPException(status_code=422, detail="tradingsymbol is required")
        if not exch:
            raise HTTPException(status_code=422, detail="exchange is required")
        if max_spread_pct is not None and max_spread_pct <= 0:
            raise HTTPException(status_code=422, detail="max_spread_pct must be > 0")

        from backend.api.algo.spread_check import check_spreads, resolve_max_spread_pct

        threshold, source = resolve_max_spread_pct(
            None, {"wing_max_spread_pct": max_spread_pct},
        )

        async def _cached_quote_fn(keys: list[str]):
            # 2s reuse of the shared quote store; the submit-time gate can
            # then reuse what this poll just fetched.
            from backend.api.helpers.quote_gateway import order_quote
            from backend.brokers.registry import get_market_data_broker
            return await order_quote(get_market_data_broker(), keys, 2.0, "spread-check")

        results = await check_spreads(
            [{"tradingsymbol": sym, "exchange": exch}],
            threshold,
            quote_fn=_cached_quote_fn,
        )
        r = results[0]
        return SpreadCheckResponse(
            ok=r.ok, tradingsymbol=r.tradingsymbol, exchange=r.exchange,
            threshold_pct=threshold, threshold_source=source,
            status=r.status, spread_pct=r.spread_pct, bid=r.bid, ask=r.ask,
            basis=r.basis, reason=r.reason,
        )

    @post("/ticket", guards=[cap_guard("place_order")])
    async def ticket_order(self, data: TicketOrderRequest, request: Request) -> TicketOrderResponse:
        """Ticket order placement. Delegates full logic to orders_place.ticket_order_handler.

        2026-10-31 security fix: real broker order placement had no
        capability guard — any authenticated-or-demo caller (controller
        guard is `auth_or_demo_guard`) could reach this handler. The
        capability matrix (`backend/api/rbac.py`) scopes `place_order` to
        `{designated, trader}` only; `cap_guard` now enforces that at the
        route layer, matching the precedent at `kill_chase` (admin_guard
        layered on this same controller) and `agents.py:create_agent`
        (cap_guard layered on a controller-level guard).
        """
        from backend.api.routes.order_idempotency import ticket_once
        from backend.api.routes.orders_place import ticket_order_handler
        return await ticket_once(data, request, ticket_order_handler)

    # ── Draft orders (2026-10) ────────────────────────────────────────────
    # Server-side CRUD for the OrderTicket "Add to Payoff" draft flow.
    # mode='draft' AlgoOrder rows — no broker call anywhere in this block.

    @post("/drafts")
    async def create_draft(self, data: DraftOrderRequest, request: Request) -> DraftOrderCreateResponse:
        from backend.api.routes.order_idempotency import create_draft_once
        _draft_validate_input(data)
        return await create_draft_once(data, request)

    @get("/drafts")
    async def list_drafts(self, request: Request) -> list[AlgoOrderInfo]:
        """All draft rows (mode='draft'), newest first. Account-masked for
        non-admin callers — same convention as /algo/recent and
        /chases/active. NOTE: AlgoOrder has no owner/user column, so this
        returns every draft, not just "the calling operator's own"."""
        from sqlalchemy import desc, select as sql_select
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder

        async with async_session() as s:
            rows = (await s.execute(
                sql_select(AlgoOrder)
                .where(AlgoOrder.mode == "draft")
                .order_by(desc(AlgoOrder.id))
            )).scalars().all()

        do_mask = should_mask_accounts(request)
        masked_acct = mask_account if do_mask else (lambda a: a)
        return [_chase_row_to_info(r, masked_acct, {}) for r in rows]

    @delete("/drafts/{draft_id:int}", status_code=HTTP_200_OK)
    async def delete_draft(self, draft_id: int, request: Request) -> dict:
        """Deletes a draft row. Refuses (404) when the id doesn't exist or
        exists but isn't mode='draft' — same uniform message either way,
        so this can never become an accidental delete-any-order endpoint."""
        deleted = await _draft_delete_by_id(draft_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Draft not found")
        return {"id": draft_id, "deleted": True}

    @patch("/drafts/{draft_id:int}")
    async def update_draft(
        self, draft_id: int, data: DraftOrderPatchRequest, request: Request,
    ) -> AlgoOrderInfo:
        """Updates only the fields supplied (non-None); omitted fields are
        left unchanged — same convention as PUT /{order_id}'s
        ModifyOrderRequest. Same mode='draft' guard as DELETE."""
        from sqlalchemy import select as sql_select
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder

        async with async_session() as s:
            row = (await s.execute(
                sql_select(AlgoOrder).where(AlgoOrder.id == draft_id)
            )).scalar_one_or_none()
            if row is None or (row.mode or "").lower() != "draft":
                raise HTTPException(status_code=404, detail="Draft not found")

            if data.symbol is not None:
                row.symbol = data.symbol.upper().strip()
            if data.exchange is not None:
                exch = data.exchange.upper()
                if exch not in _EXCHANGES:
                    raise HTTPException(status_code=400, detail=f"exchange must be one of {sorted(_EXCHANGES)}")
                row.exchange = exch
            if data.transaction_type is not None:
                side = data.transaction_type.upper()
                if side not in _TXN_TYPES:
                    raise HTTPException(status_code=400, detail="transaction_type must be BUY or SELL")
                row.transaction_type = side
            if data.quantity is not None:
                if int(data.quantity) <= 0:
                    raise HTTPException(status_code=400, detail="quantity must be > 0")
                row.quantity = int(data.quantity)
            if data.price is not None:
                row.initial_price = float(data.price)
            if data.account is not None:
                row.account = data.account.strip()

            await s.commit()
            masked_acct = mask_account if should_mask_accounts(request) else (lambda a: a)
            return _chase_row_to_info(row, masked_acct, {})

    @put("/{order_id:str}")
    async def modify_order(self, order_id: str, data: ModifyOrderRequest, request: Request) -> ModifyOrderResponse:
        if getattr(request.state, "is_demo", False):
            raise HTTPException(status_code=403,
                detail="Demo: cannot modify orders.")
        if not is_admin_request(request):
            raise HTTPException(status_code=403,
                detail="Admin access required to modify orders.")
        _refuse_broker_mutation_on_dev("modification")
        # audit-1/F6 — HALT must block a quantity-INCREASING modify of a
        # LIVE order (new broker risk), the same way the ticket/basket
        # halt gates already block a brand-new live order. A
        # quantity-decrease or a price/trigger/order_type-only modify
        # (data.quantity is None) is risk-reducing and stays allowed —
        # see `_mo_refuse_halt_on_qty_increase`'s own docstring.
        new_qty = None if data.quantity is None else int(data.quantity)
        if new_qty is not None:
            await _mo_refuse_halt_on_qty_increase(order_id, new_qty)
        if new_qty is not None or data.price is not None:  # a price rise is capped too
            from backend.api.routes.orders_leg_checks import modify_refusal
            if why := await modify_refusal(order_id, new_qty, data.price):
                raise HTTPException(status_code=400, detail=why)
        broker = _broker_for(data.account)
        masked = mask_account(data.account)
        # 2026-10 fix: ModifyOrderRequest carries no exchange/tradingsymbol,
        # so this used to send `quantity` straight to broker.modify_order()
        # unconverted — the same "qty vs lot_size" trap as the agent
        # modify_order path (see actions_live.py:_al_modify_resolve_qty's
        # docstring). Resolve the order's own exchange/symbol from its
        # AlgoOrder row and reuse the exact same G1 lot-multiple check +
        # broker.translate_qty() call the agent path already uses, instead
        # of duplicating that logic here.
        from backend.api.algo.actions_live import (
            _al_modify_fetch_order_meta, _al_modify_resolve_qty,
        )
        kwargs = {k: v for k, v in {
            "quantity":      data.quantity,
            "price":         data.price,
            "order_type":    data.order_type,
            "trigger_price": data.trigger_price,
            "validity":      data.validity,
        }.items() if v is not None}
        try:
            if "quantity" in kwargs:
                row_exchange, row_symbol = await _al_modify_fetch_order_meta(order_id)
                kwargs["quantity"] = await _al_modify_resolve_qty(
                    broker, int(kwargs["quantity"]), row_exchange, row_symbol,
                )
            await order_to_thread(broker.modify_order, order_id, variety=data.variety, **kwargs)
            from backend.api.routes.orders_modify_sync import sync_row_after_modify
            await sync_row_after_modify(order_id, quantity=data.quantity, price=data.price)
            invalidate("orders")
            logger.info(f"Order modified: {order_id} [{masked}]")
            return ModifyOrderResponse(order_id=order_id)
        except Exception as e:
            logger.error(f"Modify order failed [{masked}] {order_id}: {e}")
            raise HTTPException(status_code=400, detail=str(e))

    @post("/postback", guards=[])
    async def order_postback(self, request: Request) -> dict:
        """Kite postback. Delegates to orders_postback.kite_postback_handler."""
        from backend.api.routes.orders_postback import kite_postback_handler
        return await kite_postback_handler(request)
    @post("/dhan_postback", guards=[])
    async def order_postback_dhan(self, request: Request) -> dict:
        """Dhan order-status webhook. Same role as the Kite postback
        but parses Dhan's payload shape. Scaffold ship — caches the
        full payload to the API log on first hit so the operator can
        forward Dhan's actual structure; the parser then maps known
        fields. Operator must configure the webhook URL inside the
        Dhan partner dashboard for this account.

        Best-effort: never 5xx (Dhan retries on non-2xx and will
        rapidly back-pressure us). Always returns 200 OK; failures
        log + drop. No per-message HMAC — Dhan doesn't sign its webhook
        payloads, so authentication is a shared-secret query-string
        token instead (`_pb_verify_shared_token`); see that function's
        docstring for the 2026-09 council audit fix this closes.

        TODO(operator): the shared secret is generated and set in
        secrets.yaml (local + prod + dev) — the token check is live but
        NOT yet enforced end-to-end. Append `?token=<dhan_postback_token>`
        to this webhook's URL in Dhan's own partner dashboard
        (Settings → Postback URL, or equivalent) — until that's done,
        Dhan sends requests with no token and `_pb_verify_shared_token`
        still passes them (fail-open transitional behavior), so the auth
        gap isn't actually closed yet.
        """
        if not _pb_verify_shared_token(request, "dhan"):
            logger.critical(
                "[POSTBACK-AUTH] rejected dhan postback — missing/invalid "
                "'token' query param."
            )
            raise HTTPException(status_code=401, detail="Invalid postback token.")
        try:
            body = await request.json()
        except Exception as e:
            logger.warning(f"dhan postback non-JSON body: {e}")
            return {"status": "ok"}
        logger.info(f"dhan postback raw payload: {_pb_redact_payload_for_log(body)!r}")

        order_id, account, kite_status, kite_symbol, txn, qty, price, kite_exchange, status_msg = (
            _rco_parse_dhan_postback_body(body)
        )
        # M9: empty account means Dhan didn't send dhanClientId — we can't
        # route the postback to an AlgoOrder. Log CRITICAL for visibility
        # but return 200 OK so Dhan doesn't retry indefinitely.
        if not account:
            logger.critical(
                "[DHAN-POSTBACK] missing account (dhanClientId) in payload "
                "for order_id=%s status=%s sym=%s — postback cannot be "
                "attributed; raw payload logged above.",
                order_id, kite_status, kite_symbol,
            )
            return {"status": "ok"}
        await _process_broker_postback(
            broker_id="dhan",
            order_id=order_id,
            status=kite_status,
            account=account,
            symbol=kite_symbol,
            txn=txn,
            qty=qty,
            price=price,
            exchange=kite_exchange,
            status_message=status_msg,
        )

        # On a completed Dhan fill: wake performance task + subscribe instrument.
        try:
            from backend.api.routes.orders_postback import _broker_is_fill_status  # noqa: PLC0415
            if _broker_is_fill_status("dhan", str(body.get("orderStatus") or "")):
                _pairs = [(kite_symbol, kite_exchange)] if (kite_symbol and kite_exchange) else []
                await _subscribe_filled_pairs(_pairs)
        except Exception as _sub_exc:
            logger.warning(f"dhan postback: post-fill subscribe failed: {_sub_exc}")

        return {"status": "ok"}

    @post("/groww_postback", guards=[])
    async def order_postback_groww(self, request: Request) -> dict:
        """Groww order-status webhook. Same shape as the Dhan
        scaffold — log raw payload, best-effort parse known fields,
        delegate to the shared `_process_broker_postback` so the
        Kite-canonical mapping + invalidation + book_changed
        broadcast all reuse the same code path.

        Groww's postback support is uncertain (per the audit
        broker-API parity matrix). Route exists so we capture
        whatever Groww sends if/when the webhook is configured.

        No per-message signature — Groww doesn't sign its webhook
        payloads (and its payload carries no account identifier at
        all), so authentication is a shared-secret query-string token
        (`_pb_verify_shared_token`); see that function's docstring for
        the 2026-09 council audit fix this closes. This endpoint's
        account="" fallback-matching gap made it the more exploitable
        of the two brokers' postback routes.

        TODO(operator): same as the Dhan postback above — the shared
        secret is generated and set in secrets.yaml (local + prod + dev)
        but NOT yet appended to this webhook's URL in Groww's own
        partner dashboard. Append `?token=<groww_postback_token>` there
        to actually close the auth gap end-to-end (currently fail-open
        since Groww isn't sending the token yet).
        """
        if not _pb_verify_shared_token(request, "groww"):
            logger.critical(
                "[POSTBACK-AUTH] rejected groww postback — missing/invalid "
                "'token' query param."
            )
            raise HTTPException(status_code=401, detail="Invalid postback token.")
        try:
            body = await request.json()
        except Exception as e:
            logger.warning(f"groww postback non-JSON body: {e}")
            return {"status": "ok"}
        logger.info(f"groww postback raw payload: {_pb_redact_payload_for_log(body)!r}")

        order_id, status, symbol, txn, qty, price = _groww_parse_payload(body)

        try:
            from backend.brokers.adapters.groww import _GROWW_STATUS_TO_KITE
            kite_status = _GROWW_STATUS_TO_KITE.get(status, status)
        except Exception:
            kite_status = status

        await _process_broker_postback(
            broker_id="groww",
            order_id=order_id,
            status=kite_status,
            account="",
            symbol=str(symbol),
            txn=str(txn),
            qty=qty,
            price=price,
            exchange=str(body.get("exchange") or body.get("segment") or ""),
            status_message=str(body.get("status_message") or ""),
        )

        # On a completed Groww fill: wake performance task + subscribe instrument.
        if kite_status == "COMPLETE":
            try:
                await _groww_handle_complete_fill(body, str(symbol))
            except Exception as _sub_exc:
                logger.warning(f"groww postback: post-fill subscribe failed: {_sub_exc}")

        return {"status": "ok"}

    @post("/basket/margin")
    async def basket_margin(self, data: BasketOrderRequest, request: Request) -> BasketMarginResponse:
        """Compute offset-aware margin for a basket WITHOUT placing. Delegates to orders_basket."""
        from backend.api.routes.orders_basket import basket_margin_handler
        return await basket_margin_handler(data, request)

    @post("/basket", guards=[cap_guard("place_order")])
    async def basket_order(self, data: BasketOrderRequest, request: Request) -> BasketOrderResponse:
        """Multi-account basket order dispatch. Delegates to orders_basket.

        2026-10-31 security fix: see `ticket_order`'s docstring above —
        same gap, same fix. `basket_order_handler`'s own internal
        `is_admin_request` role check (which incorrectly allowed `admin`
        and incorrectly blocked `trader`, diverging from the capability
        matrix) is removed in the same change; this route guard is now
        the sole authority on who may place a basket order.
        """
        from backend.api.routes.orders_basket import basket_order_handler
        return await basket_order_handler(data, request)

    @delete("/{order_id:str}", status_code=HTTP_200_OK)
    async def cancel_order(
        self,
        order_id: str,
        request:  Request,
        account:  str = Parameter(query="account"),
        variety:  str = Parameter(query="variety", default="regular"),
    ) -> CancelOrderResponse:
        if getattr(request.state, "is_demo", False):
            raise HTTPException(status_code=403,
                detail="Demo: cannot cancel orders.")
        if not is_admin_request(request):
            raise HTTPException(status_code=403,
                detail="Admin access required to cancel orders.")
        _refuse_broker_mutation_on_dev("cancellation")
        broker = _broker_for(account)
        masked = mask_account(account)
        from backend.api.algo.actions_live_chase_stop import resolve_replaced_cancel, stop_running_chase
        target = order_id
        _algo_id, chased, cancelled = None, False, False
        try:
            # Exchange from the AlgoOrder row (Groww segment resolver).
            _exchange = ""
            _row = None
            try:
                from sqlalchemy import select as _sel
                from backend.api.database import async_session  # was an unbound name: lookup always failed silently
                from backend.api.models import AlgoOrder as _AO
                async with async_session() as _s:
                    _row = (await _s.execute(
                        _sel(_AO).where(_AO.broker_order_id == order_id)
                    )).scalar_one_or_none()
                if _row and _row.exchange:
                    _exchange = _row.exchange
                _algo_id = _row.id if _row else None
            except Exception:
                pass
            if _row is None:  # the chase may have replaced this id (#192)
                target, _exchange, _algo_id = await resolve_replaced_cancel(order_id, account)
                chased = _algo_id is not None
            chased = stop_running_chase(_algo_id) or chased  # before the broker call
            if target and _exchange:
                await order_to_thread(broker.cancel_order, target, variety=variety, exchange=_exchange)
            elif target:
                await order_to_thread(broker.cancel_order, target, variety=variety)
            # Successful broker cancel only: tell chase this was an operator kill (else it re-places).
            try:
                from backend.api.algo.chase import mark_killed, mark_order_killed
                mark_killed(order_id)
                mark_killed(target or order_id)
                mark_order_killed(_algo_id)   # survives a chase replace (#56)
            except Exception:
                pass
            cancelled = True
            invalidate("orders")
            logger.info(f"Order cancelled: {order_id} [{masked}]")
            return CancelOrderResponse(order_id=order_id)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Cancel order failed [{masked}] {order_id}: {e}")
            raise HTTPException(status_code=400, detail=str(e))
        finally:
            if chased:  # also when the cancel failed: a restart must not resume the chase
                from backend.api.algo.kill_intent import persist_kill_intent
                await persist_kill_intent(_algo_id)
            if cancelled:  # after the marker, off the request: the client gives up at 15s (#212)
                from backend.api.routes.orders_partial_fill import settle_cancelled
                spawn_retained(settle_cancelled([_algo_id], [order_id, target]))

    @post("/cancel-all")
    async def cancel_all_orders(
        self,
        data: CancelAllOrdersRequest,
        request: Request,
    ) -> CancelAllOrdersResponse:
        """Fleet/account-wide cancel-all, optionally narrowed by
        `symbol`/`side`. Shares its underlying implementation
        (`actions_live.cancel_all_orders_scoped`) with the
        `cancel_all_orders` agent DO-action — same scope/account/role/user
        narrowing, same `scope="account"` without `account` refusal.

        Same RBAC pattern as the single-order `cancel_order` route above
        (demo refused, admin-only) — deliberately NOT a bare/unauthenticated
        endpoint despite its destructive, fleet-wide blast radius.
        """
        if getattr(request.state, "is_demo", False):
            raise HTTPException(status_code=403,
                detail="Demo: cannot cancel orders.")
        if not is_admin_request(request):
            raise HTTPException(status_code=403,
                detail="Admin access required to cancel orders.")
        _refuse_broker_mutation_on_dev("cancellation")

        from backend.api.algo.actions_live import cancel_all_orders_scoped

        scope = str(data.scope or "total").lower()
        try:
            cancelled, errors = await cancel_all_orders_scoped(
                scope=scope, account=data.account,
                symbol=data.symbol, side=data.side,
                role=data.role, user=data.user,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

        invalidate("orders")
        masked_acct = mask_account(data.account) if data.account else None
        logger.info(
            f"cancel-all: {cancelled} cancelled, {errors} errors "
            f"(scope={scope}, account={masked_acct}, symbol={data.symbol}, "
            f"side={data.side}, role={data.role}, user={data.user})"
        )
        return CancelAllOrdersResponse(
            cancelled=cancelled, errors=errors, scope=scope,
            account=data.account, symbol=data.symbol, side=data.side,
            role=data.role, user=data.user,
        )

async def _account_country_map() -> dict[str, str]:
    """account code -> ISO-2 country from the shared broker_accounts table.
    Best-effort: any failure returns {} so callers default every account to
    "IN" (today's behaviour)."""
    try:
        from sqlalchemy import select
        from backend.api.database import shared_async_session
        from backend.api.models import BrokerAccount
        async with shared_async_session() as s:
            rows = (await s.execute(
                select(BrokerAccount.account, BrokerAccount.country)
            )).all()
        return {a: (c or "IN") for a, c in rows}
    except Exception as e:  # noqa: BLE001
        logger.debug(f"accounts: country map unavailable ({e}); defaulting to IN")
        return {}


class AccountsController(Controller):
    path = "/api/accounts"
    guards = [auth_or_demo_guard]

    @get("/")
    async def list_accounts(self, request: Request) -> AccountsResponse:
        # Raw account codes gated to admin/designated only. Partner JWTs
        # and demo (anonymous) sessions get masked codes (ZG####, D1####, …),
        # symmetric with mask_column() in row endpoints (positions/holdings/funds).
        # auth_or_demo_guard allows anonymous sessions on prod so the demo UI
        # can populate the account dropdown with all broker accounts (incl.
        # Dhan / Groww) even when those brokers have zero positions/holdings.
        conn = Connections().conn
        # Cutover branch — when conn_service owns the sessions, local
        # Connections.conn is empty. Fetch the canonical account list
        # from /internal/accounts so order modals get a populated
        # dropdown. Without this, every order surface (derivatives
        # ticket, /orders ticket, /pulse modal) saw an empty list.
        loaded_accounts: list[str] = list(conn.keys())
        if not loaded_accounts:
            from backend.brokers.client import is_cutover_on
            if is_cutover_on():
                from backend.brokers.client.remote_broker import list_remote_accounts
                loaded_accounts = [
                    r["account"] for r in list_remote_accounts() if r.get("account")
                ]
        do_mask = should_mask_accounts(request)
        country_map = await _account_country_map()
        accounts = [
            AccountInfo(
                country=country_map.get(account, "IN"),
                # Non-admin (demo / partner) callers get masked codes in BOTH
                # fields so the raw broker ID never surfaces in JS memory.
                # account_id == display for masked callers; downstream order-
                # placement guards (auth_or_demo_guard + broker checks) prevent
                # the masked code from being submitted as a real order target.
                account_id=(mask_account(account) if do_mask else account),
                display=(mask_account(account) if do_mask else account),
            )
            for account in loaded_accounts
        ]
        # Default broker account is operator-configurable from
        # /admin/settings (orders.default_account). When set + the
        # account is loaded, the frontend SymbolPanel pre-selects it.
        # Masked partners get an empty string back — the raw default
        # code would leak the unmasked ID through this surface.
        from backend.shared.helpers.settings import get_string
        default_acct = "" if do_mask else get_string("orders.default_account", "")
        # Only return the default if it's actually in the loaded set —
        # otherwise the frontend would try to pre-select an account
        # that doesn't exist (silent fail; operator sees the dropdown
        # stay empty). Stale settings shouldn't break the UI.
        if default_acct and default_acct not in loaded_accounts:
            default_acct = ""
        # orders.default_symbol setting retired — modals now use the
        # operator's recent symbol (localStorage on the FE) or open
        # with empty context. Always return blank so legacy FE code
        # paths don't latch onto a non-existent symbol.
        return AccountsResponse(
            accounts=accounts,
            default_account=default_acct,
            default_symbol="",
        )
