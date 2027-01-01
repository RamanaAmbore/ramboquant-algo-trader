"""
Chase helpers: killed / active / ambiguous-abort registries and backstop reconcile.

Moved verbatim from chase.py. Every reference to a chase-module global is
resolved through the chase module (`_c`) at call time so tests that patch
`backend.api.algo.chase.<name>` keep working. Re-exported from chase.py.
"""

import backend.api.algo.chase as _c


def mark_killed(broker_order_id: str) -> None:
    """Signal the chase loop that this broker_order_id was killed by
    the operator. The loop checks `is_killed()` after every status
    poll and terminates instead of placing a fresh order. Idempotent;
    multiple kills (same id) are fine."""
    if not broker_order_id:
        return
    with _c._KILLED_LOCK:
        _c._KILLED_ORDER_IDS[str(broker_order_id)] = _c._time.monotonic() + _c._KILLED_TTL_SECONDS


def is_killed(broker_order_id: str) -> bool:
    if not broker_order_id:
        return False
    with _c._KILLED_LOCK:
        now = _c._time.monotonic()
        # Lazy sweep — drop every expired entry on read so the dict
        # stays bounded without a background task. Iterating in a list
        # snapshot so we can mutate during traversal.
        for k, expires in list(_c._KILLED_ORDER_IDS.items()):
            if expires <= now:
                _c._KILLED_ORDER_IDS.pop(k, None)
        return str(broker_order_id) in _c._KILLED_ORDER_IDS


def mark_order_killed(algo_order_id: "int | None") -> None:
    """Signal the chase loop that the WHOLE chase for this AlgoOrder id
    was killed by the operator — survives a cancel-and-replace cycle
    that swaps the broker_order_id out from under a stale
    `mark_killed(broker_order_id)` call. No-op for `None`. Idempotent."""
    if algo_order_id is None:
        return
    with _c._KILLED_LOCK:
        _c._KILLED_ALGO_ORDER_IDS[int(algo_order_id)] = _c._time.monotonic() + _c._KILLED_TTL_SECONDS


def is_order_killed(algo_order_id: "int | None") -> bool:
    if algo_order_id is None:
        return False
    with _c._KILLED_LOCK:
        now = _c._time.monotonic()
        for k, expires in list(_c._KILLED_ALGO_ORDER_IDS.items()):
            if expires <= now:
                _c._KILLED_ALGO_ORDER_IDS.pop(k, None)
        return int(algo_order_id) in _c._KILLED_ALGO_ORDER_IDS


# Rows recovery marked active before its chase task starts (#212).
_HELD: set[int] = set()


def hold_chase_active(algo_order_id: int) -> None:
    """Mark a row active while recovery cancels and relaunches it; the chase it
    launches takes this reference over, so postbacks never see a gap."""
    _ch_mark_chase_active(algo_order_id)
    _HELD.add(int(algo_order_id))


def release_chase_hold(algo_order_id: int) -> None:
    """Drop a hold no chase took over. No-op otherwise."""
    if int(algo_order_id) in _HELD:
        _HELD.discard(int(algo_order_id))
        _ch_mark_chase_inactive(algo_order_id)


def _ch_mark_chase_active(algo_order_id: int | None) -> None:
    """Increment the active-chase refcount for `algo_order_id`. No-op
    for None (untracked/legacy callers — `is_chase_active(None)` always
    reports False anyway)."""
    if algo_order_id is None:
        return
    if int(algo_order_id) in _HELD:
        _HELD.discard(int(algo_order_id))
        return
    with _c._ACTIVE_CHASE_LOCK:
        _c._ACTIVE_CHASE_REFCOUNT[int(algo_order_id)] = (
            _c._ACTIVE_CHASE_REFCOUNT.get(int(algo_order_id), 0) + 1
        )


def _ch_mark_chase_inactive(algo_order_id: int | None) -> None:
    """Decrement (and prune at zero) the active-chase refcount for
    `algo_order_id`. Always called from the `chase_order()` wrapper's
    `finally` block, so it runs on every return/exception path."""
    if algo_order_id is None:
        return
    with _c._ACTIVE_CHASE_LOCK:
        key = int(algo_order_id)
        if key not in _c._ACTIVE_CHASE_REFCOUNT:
            return
        _c._ACTIVE_CHASE_REFCOUNT[key] -= 1
        if _c._ACTIVE_CHASE_REFCOUNT[key] <= 0:
            _c._ACTIVE_CHASE_REFCOUNT.pop(key, None)


def is_chase_active(algo_order_id: "int | None") -> bool:
    """True when `algo_order_id` is CURRENTLY inside an active
    `chase_order()` retry loop in THIS process.

    Used by the postback handlers (`orders_postback.py`) and the
    `/chases/active` reconcile sweep (`orders.py`) to withhold a
    non-FILLED terminal status write for a row chase may still retry.
    Also used directly by `backend/api/algo/order_poll.py:
    reconcile_row_and_followup` (2026-10-23) as a full no-op gate —
    including for a FILLED resolution, which the non-FILLED-only
    withhold above deliberately does NOT cover — so a background
    corrector (the open-order watchdog, the periodic order-poll sweep,
    postback's follow-up verification) can never race ahead of chase's
    own fill detection and fire a false action-required alert for a
    perfectly normal, self-resolving chase fill.
    """
    if algo_order_id is None:
        return False
    with _c._ACTIVE_CHASE_LOCK:
        return int(algo_order_id) in _c._ACTIVE_CHASE_REFCOUNT


def _ch_mark_ambiguous_abort(algo_order_id: "int | None") -> None:
    """Flag `algo_order_id` for the one-shot backstop reconcile run by
    `chase_order()`'s wrapper after this chase_order() call returns.
    No-op for None (legacy callers with no row to reconcile)."""
    if algo_order_id is None:
        return
    with _c._CH_AMBIGUOUS_ABORT_LOCK:
        _c._CH_AMBIGUOUS_ABORT_IDS.add(int(algo_order_id))


def _ch_pop_ambiguous_abort(algo_order_id: "int | None") -> bool:
    """True + clears the flag when `algo_order_id` was marked ambiguous
    by this same chase_order() call. False (no-op) otherwise."""
    if algo_order_id is None:
        return False
    with _c._CH_AMBIGUOUS_ABORT_LOCK:
        key = int(algo_order_id)
        if key in _c._CH_AMBIGUOUS_ABORT_IDS:
            _c._CH_AMBIGUOUS_ABORT_IDS.discard(key)
            return True
        return False


async def _ch_backstop_reconcile_one(algo_order_id: int) -> None:
    """One-shot broker-truth reconcile for a single row, run immediately
    after an ambiguous abort.

    2026-10-23 (coordinator redirect) — uses the canonical single-
    order-view accessor (`orders_helpers.py:get_broker_order_truth` /
    `apply_order_truth`), the SAME one chase's own periodic in-loop
    check (`_ch_periodic_broker_truth_check`) calls, instead of reusing
    `orders.py:list_active_chases`'s own inline reconcile logic as an
    interim measure. Both of chase's item-8 auto-reconcile triggers now
    go through one shared accessor rather than two divergent ones.
    `list_active_chases` itself, the admin bulk/per-card reconcile
    routes, and `background.py:_task_open_order_watchdog` have since
    ALSO migrated onto this same accessor (the "Order poll" follow-up
    plan referenced above) — see `orders_helpers.py`'s module-level
    note next to `OrderTruth`, and `backend/api/algo/order_poll.py`
    for the shared wrapper the watchdog + the new periodic sweep +
    postback's follow-up verification use.

    2026-10-23 audit fix (O5) — now routes the actual reconcile through
    `order_poll.py:reconcile_row_and_followup` (this function already
    runs AFTER `chase_order()`'s `finally` calls `_ch_mark_chase_inactive`,
    so `is_chase_active(algo_order_id)` is already False by the time
    this runs — no `owning_chase` bypass needed here, unlike the
    periodic in-loop check below), so a fill this ambiguous-abort
    backstop resolves gets the same template-attach / ws-resubscribe
    treatment the watchdog and order-poll sweep already get, closing
    the scope gap the previous direct `apply_order_truth` call left
    (that call deliberately omits those side effects — see its own
    docstring).

    Best-effort: any exception is logged and swallowed; this is a
    backstop on top of an already-written CANCEL_FAILED/chase_unfilled
    row, never a new way for the chase itself to fail.
    """
    try:
        from backend.api.cache import invalidate as _cache_invalidate
        # Invalidate the 15s-cached "orders" broker snapshot so the
        # reconcile below reads fresh broker state instead of a
        # pre-ambiguity-abort cache entry.
        _cache_invalidate("orders")
    except Exception:
        pass
    try:
        async with _c._async_session() as _s:
            row = (await _s.execute(
                _c._sql_select(_c._AlgoOrder)
                .where(
                    _c._AlgoOrder.id == int(algo_order_id),
                    _c._AlgoOrder.status.in_(["OPEN", "CANCEL_FAILED"]),
                )
            )).scalar_one_or_none()
            if row is None:
                return   # nothing left to reconcile (already final elsewhere)
        from backend.api.algo.order_poll import reconcile_row_and_followup
        truth = await reconcile_row_and_followup(row, source="chase-backstop")
        if truth is not None:
            _c.logger.info(
                "[CHASE] backstop reconcile for AlgoOrder #%s applied "
                "broker truth (%s) after an ambiguous abort.",
                algo_order_id, truth.algo_status,
            )
    except Exception as _e:
        _c.logger.debug(
            "[CHASE] backstop reconcile for AlgoOrder #%s failed "
            "(non-fatal — leaves the row for the periodic/manual sweep): %s",
            algo_order_id, _e,
        )


# algo_order_id -> {broker order id: (filled qty, average price)}; #56 G7.
_CH_FILL_BOOK: dict = {}


def _ch_vwap_note(algo_order_id, order_id, filled_qty, avg_price) -> float:
    """Record one order's own fill and return the chase-wide volume-weighted
    average price. A chase that fills across several orders must not record
    the last order's average for the whole quantity. Unusable inputs pass the
    average through unchanged."""
    if algo_order_id is None or not order_id or not filled_qty or not avg_price:
        return avg_price
    book = _CH_FILL_BOOK.setdefault(int(algo_order_id), {})
    book[str(order_id)] = (int(filled_qty), float(avg_price))
    qty = sum(q for q, _ in book.values())
    return sum(q * p for q, p in book.values()) / qty if qty else avg_price


def _ch_vwap_pop(algo_order_id) -> None:
    if algo_order_id is not None:
        _CH_FILL_BOOK.pop(int(algo_order_id), None)


async def _ch_clear_row_broker_id(algo_order_id: "int | None") -> None:
    """After a timed-out place the row's `broker_order_id` still names the
    cancelled superseded order; a reconcile reading it would resolve the row
    CANCELLED while the new order may be live. Null it so the no-id path (tag
    lookup, #56 G1/G2) judges the row instead. Best-effort, only on a
    non-final row."""
    if algo_order_id is None:
        return
    try:
        async with _c._async_session() as _s:
            row = (await _s.execute(
                _c._sql_select(_c._AlgoOrder).where(_c._AlgoOrder.id == int(algo_order_id))
                .with_for_update()
            )).scalar_one_or_none()
            if row is None or row.status in ("FILLED", "REJECTED", "CANCELLED", "UNFILLED"):
                return
            row.broker_order_id = None
            await _s.commit()
    except Exception as _e:
        _c.logger.warning(f"chase: clear stale broker id on row #{algo_order_id} failed: {_e}")


async def _ch_reject_unstarted(algo_order_id: "int | None") -> None:
    """A chase refused before placing anything ends the row it was created for,
    so restart recovery never places it later."""
    if not algo_order_id or _c.is_chase_active(algo_order_id):
        return
    try:
        from sqlalchemy import func, update
        from backend.api.models import AlgoOrder
        async with _c._async_session() as s:
            await s.execute(update(AlgoOrder).where(
                AlgoOrder.id == algo_order_id, AlgoOrder.status == "OPEN",
                AlgoOrder.mode == "live", AlgoOrder.next_attempt_at.is_not(None),
                func.coalesce(AlgoOrder.broker_order_id, "") == "",
                func.coalesce(AlgoOrder.filled_quantity, 0) == 0,
                func.coalesce(AlgoOrder.detail, "").not_like("%released by%"),
            ).values(status="REJECTED", next_attempt_at=None, detail=func.substr(
                func.coalesce(AlgoOrder.detail, ""), 1, 200)
                + " · not placed: another chase held this contract"))
            await s.commit()
    except Exception as e:
        _c.logger.warning(f"[CHASE] refused row #{algo_order_id} not ended: {e}")


async def _ch_mark_row_chased(algo_order_id: int | None) -> None:
    """Set `next_attempt_at` before the first placement, so restart recovery
    finds a row whose order id was never saved. Best-effort: a failed write
    never stops the order."""
    if not algo_order_id:
        return
    try:
        from sqlalchemy import update
        from backend.api.models import AlgoOrder
        async with _c._async_session() as s:
            await s.execute(update(AlgoOrder).where(
                AlgoOrder.id == algo_order_id, AlgoOrder.status == "OPEN",
                AlgoOrder.next_attempt_at.is_(None),
            ).values(next_attempt_at=_c._time.time()))
            await s.commit()
    except Exception as e:
        _c.logger.warning(f"[CHASE] #{algo_order_id} not marked as chased: {e}")


def _ch_cfg_with_tag(cfg, algo_order_id: "int | None"):
    """Copy of `cfg` whose orders carry the row's tag `rq-<id>` (#56 G2), so an
    order whose id never came back can be found in the broker book."""
    import dataclasses
    if (algo_order_id is None or getattr(cfg, "tag", None)
            or not dataclasses.is_dataclass(cfg) or isinstance(cfg, type)):
        return cfg
    return dataclasses.replace(cfg, tag=f"rq-{int(algo_order_id)}")


async def _ch_append_superseded_id(
    algo_order_id: "int | None", old_broker_order_id: "str | None",
) -> None:
    """Append `old_broker_order_id` to this row's
    `superseded_broker_order_ids_json` (fix #6) — called at cancel-confirm
    time, BEFORE the replacement order is placed, so the frontend's
    duplicate-open-order-card dedup has an authoritative, race-free
    answer by the time the new order becomes visible broker-side. A
    direct column write (not derived from algo_order_events, which is a
    batched `on_full="drop"` queue and misses the rejected_continue /
    cancelled_continue replacement paths entirely). Best-effort — never
    raises; a failure here must never block placing the replacement
    order.
    """
    if algo_order_id is None or not old_broker_order_id:
        return
    try:
        import json as _json
        async with _c._async_session() as _s:
            row = (await _s.execute(
                _c._sql_select(_c._AlgoOrder).where(_c._AlgoOrder.id == int(algo_order_id))
                .with_for_update()
            )).scalar_one_or_none()
            if row is None:
                return
            try:
                ids = _json.loads(row.superseded_broker_order_ids_json or "[]")
                if not isinstance(ids, list):
                    ids = []
            except Exception:
                ids = []
            old_id = str(old_broker_order_id)
            if old_id not in ids:
                ids.append(old_id)
                row.superseded_broker_order_ids_json = _json.dumps(ids)
                await _s.commit()
    except Exception as _e:
        _c.logger.debug(
            "[CHASE] _ch_append_superseded_id failed for #%s (old id %s): %s",
            algo_order_id, old_broker_order_id, _e,
        )
