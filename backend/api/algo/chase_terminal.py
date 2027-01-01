"""
Chase helpers: terminal-state DB write, fill hooks and pre-fill net-qty capture.

Moved verbatim from chase.py. Every reference to a chase-module global is
resolved through the chase module (`_c`) at call time so tests that patch
`backend.api.algo.chase.<name>` keep working. Re-exported from chase.py.
"""

import asyncio

from backend.api.routes.orders_row_notify import notify_row_closed
from backend.shared.exchanges import exch_or_default
import backend.api.algo.chase as _c


async def _ch_capture_pre_fill_net_qty(
    account: str, exchange: str, symbol: str,
) -> float | None:
    """Snapshot the signed net held quantity for (account, symbol) BEFORE
    this chase places its first order.

    Forces a fresh (non-cached) broker read so a chase that starts
    moments after an unrelated earlier fill doesn't inherit a stale
    value either way. Fails open (returns None) on any error — callers
    treat a missing/None pre-fill snapshot as "not offsetting", matching
    `_is_offsetting_position`'s own existing fail-open contract.
    """
    try:
        from backend.brokers.broker_apis import _raw_cache_invalidate
        _raw_cache_invalidate("positions")
    except Exception:
        pass
    try:
        from backend.api.routes.orders_place import _fetch_net_position_qty
        return await _fetch_net_position_qty(symbol, exchange, account)
    except Exception as _e:
        _c.logger.warning("[CHASE] pre-fill position capture failed: %s", _e)
        return None


async def _ch_seed_pre_fill_net_qty(
    algo_order_id: int | None, account: str, exchange: str, symbol: str,
) -> None:
    """Capture + store the pre-fill net position for `algo_order_id`,
    guarded no-op when there's no id to key the snapshot by (only
    templated chases, which always pass algo_order_id, can reach the
    downstream offsetting check). Extracted so `chase_order()` calls this
    unconditionally as a single statement — keeps the None-guard out of
    `chase_order`'s own already-high cyclomatic complexity.

    Also notes the figure the post-fill poll compares with (#198).
    """
    from backend.api.algo import fill_baseline
    note = fill_baseline.note_before_order(account, symbol)
    if algo_order_id is None:
        return await note
    _, _c._CH_PRE_FILL_NET_QTY[algo_order_id] = await asyncio.gather(   # side by side
        note, _c._ch_capture_pre_fill_net_qty(account, exchange, symbol))


def _ch_apply_pre_fill_net_qty_to_snap(
    algo_order_id: int | None, row_snap: dict | None,
) -> None:
    """Pop the pre-fill net position captured at chase_order() entry (if
    any) and thread it onto `row_snap["pre_fill_net_qty"]` so
    `_ch_check_and_fire_template_attach` can use genuine pre-fill state
    instead of a post-fill broker re-read (Bug 1 fix, 2026-09-30).

    Pops unconditionally on every terminal outcome (not just chase_fill)
    so a cancelled/failed/unfilled chase never leaves a stale entry in
    `_CH_PRE_FILL_NET_QTY`. No-op when there's nothing to pop or nowhere
    to put it — extracted so `_emit_chase_terminal` calls this as a
    single unconditional statement.
    """
    if algo_order_id is None:
        return
    _c._ch_vwap_pop(algo_order_id)
    pre_fill_net_qty = _c._CH_PRE_FILL_NET_QTY.pop(algo_order_id, _c._SENTINEL_NO_CAPTURE)
    if pre_fill_net_qty is _c._SENTINEL_NO_CAPTURE or row_snap is None:
        return
    row_snap["pre_fill_net_qty"] = pre_fill_net_qty


def _ch_is_offsetting_sign(net_qty: float | None, side: str) -> bool:
    """Sign-only offsetting test — mirrors
    `orders_place._is_offsetting_position`'s own logic, applied to an
    already-captured net quantity instead of a fresh broker call.
    """
    if net_qty is None:
        return False
    if side.upper() == "BUY" and net_qty < 0:
        return True   # BUY closes a SHORT
    if side.upper() == "SELL" and net_qty > 0:
        return True   # SELL closes a LONG
    return False


def _chase_apply_terminal_mutation(
    row,
    new_status: str,
    attempts: int,
    final_price: float | None,
    error: str | None,
) -> None:
    """Mutate an AlgoOrder ORM row in-place for a terminal chase outcome.

    Called inside an active SQLAlchemy session before commit. Applies status
    transition, attempts, fill_price/filled_at (FILLED only), and error detail.
    """
    row.status = new_status
    if attempts:
        try:
            row.attempts = int(attempts)
        except (TypeError, ValueError):
            pass
    if new_status == "FILLED":
        if final_price is not None:
            try:
                row.fill_price = float(final_price)
            except (TypeError, ValueError):
                pass
        row.filled_at = _c.datetime.now(_c.timezone.utc)
        if not row.filled_quantity:
            row.filled_quantity = int(row.quantity or 0)  # #56 G5
    if error:
        row.detail = (row.detail or "")[:200] + f" · {error[:120]}"


def _chase_snapshot_algo_row(row, broker_order_id: str) -> dict:
    """Snapshot all AlgoOrder fields needed by downstream attach paths.

    Called AFTER the optional mutation + commit so readers see post-commit values.
    Returns a plain dict — intentionally no ORM references.
    """
    return {
        "id":                int(row.id),
        "agent_id":          getattr(row, "agent_id", None),
        "target_pct":        row.target_pct,
        "target_abs":        row.target_abs,
        "parent_order_id":   row.parent_order_id,
        "account":           str(row.account or ""),
        "symbol":            str(row.symbol or broker_order_id),
        "exchange":          exch_or_default(row.exchange),
        "transaction_type":  str(row.transaction_type or ""),
        "product":           str(row.product or "NRML"),
        "mode":              str(row.mode or "live"),
        "filled_quantity":   int(row.filled_quantity or 0),
        "quantity":          int(row.quantity or 0),
        "intent":            str(row.intent or ""),
        "is_close_intent":   bool(getattr(row, "is_close_intent", False)),
    }


def _is_stale_terminal(row, broker_order_id: str) -> bool:
    """A detached terminal write for an order this row has since replaced must
    not close the row while the replacement is live."""
    superseded = getattr(row, "superseded_broker_order_ids_json", None)
    return (bool(broker_order_id) and isinstance(superseded, str)
            and broker_order_id != row.broker_order_id and f'"{broker_order_id}"' in superseded)


async def _chase_terminal_update_db(
    algo_order_id: int | None,
    broker_order_id: str,
    outcome: str,
    attempts: int,
    final_price: float | None,
    error: str | None,
) -> tuple[int | None, dict | None]:
    """Look up AlgoOrder, mutate status/fill fields, commit, return (agent_id, row_snap).

    Lookup priority: algo_order_id (Phase 0.5 — chase passes the row
    id explicitly, immune to mid-chase broker_order_id mutation) →
    broker_order_id (legacy callers that don't yet pass the row id).

    Snapshots all fields needed by the downstream auto-TP + template
    attach paths AFTER the optional mutation + commit so subsequent
    readers see post-commit values. Returns (None, None) when no row
    is found.
    """
    _new_status = _c._OUTCOME_TO_STATUS.get(outcome)

    agent_id = None
    _row_snap: dict | None = None
    async with _c._async_session() as _s:
        # 2026-09-27 audit fix: FOR UPDATE — this path previously had no
        # locking at all, so it could race a postback delivery for the SAME
        # order (either broker firing its own terminal event concurrently
        # with chase's own poll-derived terminal outcome). See
        # orders_postback.py's identical fix for the full rationale.
        row = None
        if algo_order_id is not None:
            row = (await _s.execute(
                _c._sql_select(_c._AlgoOrder).where(_c._AlgoOrder.id == int(algo_order_id))
                .with_for_update()
            )).scalar_one_or_none()
        # 2026-10-23 audit fix — only run the broker_order_id fallback
        # lookup when it's a real (non-empty) id. Several abort paths now
        # call this with `broker_order_id=""` when nothing was ever
        # placed (see the "always write a marker" fix below) — querying
        # `WHERE broker_order_id == ''` could match an unrelated row that
        # happens to carry a stored empty string, or raise
        # MultipleResultsFound if more than one does, either of which
        # would silently mutate/crash on an arbitrary row.
        if row is None and broker_order_id:
            row = (await _s.execute(
                _c._sql_select(_c._AlgoOrder).where(
                    _c._AlgoOrder.broker_order_id == broker_order_id
                ).with_for_update()
            )).scalar_one_or_none()
        if row is not None and _is_stale_terminal(row, broker_order_id):
            row = None
        if row is not None:
            agent_id = getattr(row, "agent_id", None)
            if _new_status and row.status != _new_status:
                # 2026-09-27 audit fix: same FINAL-status guard as the
                # postback paths (models.ALGO_ORDER_FINAL_STATUSES) — a
                # row already FILLED/REJECTED must never be overwritten by
                # chase's own (possibly late/racing) terminal outcome.
                from backend.api.models import ALGO_ORDER_FINAL_STATUSES
                if row.status in ALGO_ORDER_FINAL_STATUSES:
                    _c.logger.warning(
                        "[CHASE] refusing to move AlgoOrder #%s from final "
                        "status %s to %s — late/racing terminal update, "
                        "ignoring.", getattr(row, "id", "?"), row.status, _new_status,
                    )
                else:
                    _c._chase_apply_terminal_mutation(row, _new_status, attempts, final_price, error)
                    await _s.commit()
                    notify_row_closed(row)  # no-op for FILLED (#168)
                    if _new_status == "FILLED":
                        # 2026-09-27 audit fix (finding #4): chase's own
                        # terminal-fill path never wrote FIFO ledger
                        # entries — only the Kite postback path did. A
                        # chase-filled order with a strategy_id silently
                        # never reached the strategy lot ledger.
                        from backend.api.routes.orders_postback import _pb_write_ledger_fills
                        await _pb_write_ledger_fills(_s, [row], source="chase_terminal")
                        await _s.commit()
                        # Gap fix (2026-10): chase is the primary
                        # fill-detection path for Dhan/Groww (whose
                        # postback delivery is unreliable/manually
                        # configured — see CLAUDE.md) and can also race
                        # ahead of a Kite postback. Without this, a
                        # chase-filled order's WS tick subscription
                        # silently waited for the next _task_performance
                        # cycle (up to 5 min) instead of becoming
                        # symbol-addressable immediately.
                        from backend.api.routes.orders import _subscribe_filled_pairs
                        await _subscribe_filled_pairs([(row.symbol, row.exchange)])
                        from backend.api.routes.orders_close_guard import announce_fill
                        announce_fill(row)
            from backend.api.routes.orders_partial_fill import ENDED_UNFILLED, book_row_fill
            if row.status in ENDED_UNFILLED:  # #211; FILLED is booked above
                if await book_row_fill(_s, row):
                    await _s.commit()
            # Snapshot AFTER the optional mutation + commit so the
            # downstream attach paths read post-commit values.
            _row_snap = _c._chase_snapshot_algo_row(row, broker_order_id)
    return agent_id, _row_snap


def _ch_maybe_fire_auto_tp(snap: dict, final_price: float) -> None:
    """Fire the legacy single-target TP shim.

    `template_id`/`template_overrides_json` exclusions removed (Bracket/
    Template-GTT removal, T3.6, 2026-11) along with those two
    `AlgoOrder` columns and `_chase_snapshot_algo_row`'s own snapshot of
    them — there is no longer any template concept that could
    double-arm this shim alongside a second path.
    """
    if not (snap.get("target_pct") or snap.get("target_abs")):
        return
    if snap.get("parent_order_id") is not None:
        return
    from backend.api.routes.orders import _arm_take_profit
    # 2026-09-27 audit fix (finding #5/#1 bundle): pass the parent's real
    # product (was silently defaulting to NRML — snap["product"] is already
    # captured by _chase_snapshot_algo_row) and the actual filled quantity
    # (chase can take partials — snap["filled_quantity"]).
    _c.spawn_retained(_arm_take_profit(
        parent_row_id=snap["id"],
        parent_account=snap["account"],
        parent_symbol=snap["symbol"],
        parent_exchange=snap["exchange"],
        parent_side=snap["transaction_type"],
        fill_price=float(final_price),
        target_pct=float(snap.get("target_pct") or 0.0),
        target_abs=(snap.get("target_abs") and float(snap.get("target_abs"))),
        parent_mode=snap["mode"],
        parent_product=snap["product"],
        filled_qty=snap["filled_quantity"] or None,
    ))


def _chase_terminal_fire_fill_hooks(
    row_snap: dict,
    outcome: str,
    final_price: float | None,
) -> None:
    """Fire the legacy auto-TP shim on chase_fill.

    Only runs when outcome == 'chase_fill' and a filled row_snap is
    available. Gated on parent_order_id IS NULL to prevent TP-of-TP
    chains. This function is synchronous — it only calls
    asyncio.create_task(); no awaits.

    The Bracket-calling half of this function
    (`_ch_check_and_fire_template_attach`/`_ch_maybe_fire_template_attach`)
    was removed (Bracket/Template-GTT removal, T3.1, 2026-11) along with
    `backend/api/algo/template_attach.py`.
    """
    if outcome != "chase_fill" or not final_price or row_snap is None:
        return
    try:
        _c._ch_maybe_fire_auto_tp(row_snap, final_price)
    except Exception as _tp_e:
        _c.logger.warning(f"_emit_chase_terminal TP arm failed: {_tp_e}", exc_info=True)


async def _emit_chase_terminal(
    broker_order_id: str,
    outcome: str,          # chase_fill | chase_unfilled | chase_failed | chase_cancelled
    symbol: str,
    side: str,
    qty: int,
    *,
    final_price: float | None = None,
    attempts: int = 0,
    slippage: float | None = None,
    error: str | None = None,
    algo_order_id: int | None = None,
) -> None:
    """Look up the AlgoOrder row + update its terminal status, write a
    chase-terminal AgentEvent, and on chase_fill fire any attached
    template's GTT + wing. Fire-and-forget.

    Lookup priority: algo_order_id (Phase 0.5 — chase passes the row
    id explicitly, immune to mid-chase broker_order_id mutation) →
    broker_order_id (legacy callers that don't yet pass the row id).
    Without the algo_order_id path, chased orders silently failed to
    flip to FILLED because their AlgoOrder row stayed pinned to the
    FIRST broker_order_id while _emit_chase_terminal was called with
    the LATEST one.
    """
    try:
        from backend.api.algo.agent_engine import record_chase_terminal  # circular: lazy OK

        # Audit fix — snapshot the fields the downstream Auto-TP + template
        # attach paths need BEFORE commit so we don't have to re-open a
        # second session to re-fetch the same row. Halves the DB
        # round-trips on every chase fill event.
        agent_id, _row_snap = await _c._chase_terminal_update_db(
            algo_order_id, broker_order_id, outcome, attempts, final_price, error
        )

        # Bug 1 fix (2026-09-30) — thread the pre-fill net position
        # captured at chase_order() entry onto the row snapshot.
        _c._ch_apply_pre_fill_net_qty_to_snap(algo_order_id, _row_snap)

        await record_chase_terminal(
            agent_id=agent_id,
            outcome=outcome,
            symbol=symbol,
            side=side,
            qty=qty,
            final_price=final_price,
            attempts=attempts,
            slippage=slippage,
            error=error,
        )

        # Auto TP + Template attach — fire after a chase fill on a
        # parent row (parent_order_id IS NULL so we never create
        # TP-of-TP chains).
        _c._chase_terminal_fire_fill_hooks(_row_snap, outcome, final_price)

    except Exception as _e:
        _c.logger.warning(
            f"_emit_chase_terminal failed — template attach or DB update may not have fired: {_e}",
            exc_info=True,
        )


async def _ch_not_started(account, symbol, side, qty, algo_order_id, status, detail):
    """Result for a chase that stopped before placing anything (market closed, non-prod branch).
    A row that was already created never stays pending: it is finalised REJECTED with the reason (#56)."""
    if algo_order_id is not None:
        try:
            await _emit_chase_terminal("", "chase_failed", symbol, side, qty, error=detail, algo_order_id=algo_order_id)
        except Exception as e:
            _c.logger.warning(f"[CHASE] not-started finalise failed for row {algo_order_id}: {e}")
    return _c.ChaseResult(account=account, symbol=symbol, transaction_type=side, quantity=qty, status=status, detail=detail)
