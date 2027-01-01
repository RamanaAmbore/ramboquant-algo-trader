"""
Chase helpers: broker-status sync, partial-fill bookkeeping and status polling.

Moved verbatim from chase.py. Every reference to a chase-module global is
resolved through the chase module (`_c`) at call time so tests that patch
`backend.api.algo.chase.<name>` keep working. Re-exported from chase.py.
"""

import backend.api.algo.chase as _c
from backend.shared.order_limits import BROKER_TO_ALGO_STATUS


async def _sync_algo_order_id(algo_order_id: int | None,
                              new_broker_order_id: str,
                              current_limit: float | None = None,
                              interval_seconds: int | None = None,
                              attempt: int | None = None) -> bool:
    """Update AlgoOrder.broker_order_id to the latest one the chase
    just placed. Best-effort — never raises. Phase 0.5 — without this
    every chase cancel-and-replace orphaned the row from its broker
    id, so the terminal lookup in _emit_chase_terminal (and the
    postback handler) couldn't match the row by broker_order_id.

    2026-10 fix — also writes `attempts` (the current cancel-and-replace
    attempt number) on every call, same as the other per-attempt sync
    fields below. Before this, `attempts` was only written once, at the
    very end, by `_chase_apply_terminal_mutation` — so the operator-facing
    "Attempts" column (ChaseCard.svelte / OrderCard.svelte) showed a
    stale count while a chase was actively running.

    Audit fix (M-6) — also writes `current_limit` so the chase panel
    shows the LIVE re-quoted limit price instead of the FIRST
    attempt's initial_price. Pre-fix the UI rendered initial_price
    on every chase row regardless of how many cancel-and-replaces
    had moved the broker order's limit; after 3+ iterations the
    operator saw a stale entry price.

    Chase timing fix — writes `last_attempt_at` (epoch seconds, now())
    and `next_attempt_at` (last_attempt_at + interval_seconds) on
    every cancel-and-replace so the chase panel can display a live
    countdown to the next re-quote. Without these columns the UI had
    no way to distinguish "active" from "stalled" chases mid-flight.
    `interval_seconds` is forwarded from ChaseConfig so the next-attempt
    display matches the actual configured cadence.

    2026-10 audit fix — final-status race: a postback for a PRIOR order
    under the same AlgoOrder row can land and finalize the row (e.g. to
    REJECTED) in the exact window between the chase loop deciding to
    retry and this function writing the freshly-placed order's
    broker_order_id onto that row. Writing the new id onto an already-
    final row would silently orphan the new (live, possibly later
    filled) broker order from any DB tracking — see
    `_chase_terminal_update_db`'s identical `ALGO_ORDER_FINAL_STATUSES`
    guard for the sibling fix. The SELECT uses `.with_for_update()` (same
    as `_chase_terminal_update_db`) so a concurrent postback transaction
    that has started (but not yet committed) a status flip is waited on
    rather than read-past under READ COMMITTED — a plain unlocked SELECT
    would still race even with the status check in place. Returns
    `False` (and performs NO write) when the row is already final, so
    the caller (the main chase loop) can abort instead of continuing to
    place yet more untracked orders. Returns `True` on a normal sync
    (row missing/non-final) — the common case — unchanged from before
    this fix.
    """
    if algo_order_id is None or not new_broker_order_id:
        return True
    _race_snap: dict | None = None
    try:
        async with _c._async_session() as _s:
            row = (await _s.execute(
                _c._sql_select(_c._AlgoOrder).where(_c._AlgoOrder.id == int(algo_order_id))
                .with_for_update()
            )).scalar_one_or_none()
            if row is not None:
                from backend.api.models import ALGO_ORDER_FINAL_STATUSES
                if row.status in ALGO_ORDER_FINAL_STATUSES:
                    # Snapshot what's needed for the alert and exit the
                    # session (releasing the row lock) BEFORE doing any
                    # alert I/O — never hold a DB row lock across a
                    # network call.
                    _race_snap = {
                        "status": row.status,
                        "account": str(getattr(row, "account", "") or ""),
                        "symbol": str(getattr(row, "symbol", "") or ""),
                        "exchange": str(getattr(row, "exchange", "") or ""),
                        "transaction_type": str(getattr(row, "transaction_type", "") or ""),
                        "quantity": int(getattr(row, "quantity", 0) or 0),
                        "agent_id": getattr(row, "agent_id", None),
                    }
                else:
                    if _c._ch_apply_broker_sync_fields(
                        row, new_broker_order_id, current_limit, interval_seconds,
                        attempt,
                    ):
                        await _s.commit()
    except Exception as _e:
        # Deliberately NOT `return True` here — if `_race_snap` was
        # already populated before the session raised on teardown (e.g.
        # __aexit__ failing after the status check), falling through to
        # the check below still correctly reports the detected race
        # instead of silently discarding it.
        _c.logger.debug(f"_sync_algo_order_id failed: {_e}")
    if _race_snap is not None:
        _c._ch_alert_sync_final_status_race(algo_order_id, new_broker_order_id, _race_snap)
        return False
    return True


def _ch_apply_broker_sync_fields(
    row, new_broker_order_id: str, current_limit: float | None,
    interval_seconds: int | None, attempt: int | None = None,
) -> bool:
    """Apply broker_order_id/current_limit/timing/attempts field writes
    onto a non-final AlgoOrder row (the normal cancel-and-replace sync
    path). Returns True when any field actually changed, so the caller
    knows whether a commit is needed. Extracted out of
    `_sync_algo_order_id` (2026-10) purely to keep that function's
    cyclomatic complexity within the project's radon gate — no behavior
    change.

    2026-10 fix — also writes `attempts` on every call (same pattern as
    the timing fields below), so the live attempt count the operator
    sees in ChaseCard/OrderCard tracks the chase loop in real time
    instead of only updating once at the terminal mutation."""
    _dirty = False
    if row.broker_order_id != str(new_broker_order_id):
        row.broker_order_id = str(new_broker_order_id)
        _dirty = True
    if current_limit is not None and float(current_limit) > 0:
        if row.current_limit != float(current_limit):
            row.current_limit = float(current_limit)
            _dirty = True
    if attempt is not None:
        try:
            _attempt_int = int(attempt)
        except (TypeError, ValueError):
            _attempt_int = None
        if _attempt_int is not None and row.attempts != _attempt_int:
            row.attempts = _attempt_int
            _dirty = True
    # Write timing fields so the chase panel shows a live countdown.
    # Both columns are nullable; skip on models that predate the
    # migration (hasattr guard).
    _now = _c._time.time()
    if hasattr(row, "last_attempt_at"):
        row.last_attempt_at = _now
        _dirty = True
    if hasattr(row, "next_attempt_at") and interval_seconds is not None:
        row.next_attempt_at = _now + float(interval_seconds)
        _dirty = True
    if hasattr(row, "interval_seconds") and interval_seconds is not None:
        row.interval_seconds = int(interval_seconds)
        _dirty = True
    return _dirty


def _ch_alert_sync_final_status_race(
    algo_order_id: int, new_broker_order_id: str, row_snap: dict,
) -> None:
    """Log + alert helper for `_sync_algo_order_id`'s final-status race
    guard — split out so the CRITICAL log + alert I/O never runs while
    the AlgoOrder row's DB lock is held."""
    _c.logger.critical(
        "[CHASE] AlgoOrder #%s already finalized to status %s — "
        "refusing to overwrite broker_order_id with newly-placed "
        "order %s, which is now UNTRACKED (live at the broker, "
        "nothing in the DB pointing at it). Manual reconciliation "
        "required.", algo_order_id, row_snap["status"], new_broker_order_id,
    )
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=row_snap["account"], symbol=row_snap["symbol"],
            exchange=row_snap["exchange"], side=row_snap["transaction_type"],
            qty=row_snap["quantity"], mode="live", source="chase",
            agent_id=row_snap.get("agent_id"),
            error=(
                f"Chase retry placed order {new_broker_order_id} but "
                f"AlgoOrder #{algo_order_id} already finalized to "
                f"{row_snap['status']} (likely a racing postback) — the "
                f"new order is now untracked; verify and reconcile "
                f"manually at the broker."
            ),
        )
    except Exception as _alert_exc:
        _c.logger.warning(
            "[CHASE] final-status race alert failed: %s", _alert_exc,
        )


def _ch_compute_new_filled(prior_filled: int, cumulative_filled: int,
                           total_qty: int) -> int:
    """MAX-clamp cumulative broker fill count: monotonic + bounded by total."""
    new_filled = max(prior_filled, int(cumulative_filled))
    # Defensive cap: prevent template attach from over-sizing exit GTTs.
    return min(new_filled, int(total_qty))


def _ch_partial_fill_no_change(
    new_filled: int, prior_filled: int,
    new_avg_price: "float | None", prior_fill_price: float,
) -> bool:
    """Return True when both qty and price are unchanged — skip the write."""
    price_unchanged = (
        new_avg_price is None or abs(new_avg_price - prior_fill_price) < 0.001
    )
    return new_filled == prior_filled and price_unchanged


async def _ch_write_partial_fill_row(
    algo_order_id: int, cumulative_filled: int, avg_price: float, total_qty: int,
) -> None:
    """DB write for one partial-fill update (session body extracted from _record_partial_fill)."""
    async with _c._async_session() as _s:
        row = (await _s.execute(
            _c._sql_select(_c._AlgoOrder).where(_c._AlgoOrder.id == int(algo_order_id))
            .with_for_update()
        )).scalar_one_or_none()
        if row is None:
            return
        prior_filled     = int(row.filled_quantity or 0)
        new_filled       = _c._ch_compute_new_filled(prior_filled, cumulative_filled, total_qty)
        new_avg_price    = float(avg_price) if avg_price and float(avg_price) > 0 else None
        prior_fill_price = float(row.fill_price or 0)
        if _c._ch_partial_fill_no_change(new_filled, prior_filled, new_avg_price, prior_fill_price):
            return
        row.filled_quantity = new_filled
        if new_avg_price is not None:
            row.fill_price = new_avg_price
        new_avg_display = float(row.fill_price or 0)
        from backend.api.algo.kill_intent import KILL_INTENT_MARKER, has_kill_intent
        kept = f" · {KILL_INTENT_MARKER}" if has_kill_intent(row) else ""
        head = "[MODIFY-PENDING] " if "[MODIFY-PENDING]" in str(row.detail) else ""  # #227
        row.detail = head + (
            f"PARTIAL {new_filled}/{total_qty} @ ₹{new_avg_display:,.2f} "
            f"(chasing residual {int(total_qty) - new_filled})"
        )[:220] + kept
        await _s.commit()
        # #211 — a late fill on a row a cancel already ended.
        from backend.api.routes.orders_partial_fill import ENDED_UNFILLED, book_row_fill
        if row.status in ENDED_UNFILLED and await book_row_fill(_s, row):
            await _s.commit()


async def _record_partial_fill(algo_order_id: int | None,
                                cumulative_filled: int,
                                avg_price: float,
                                total_qty: int) -> None:
    """Sprint B (#4) — persist partial-fill state on the AlgoOrder row.

    Audit fix (C-1): the `cumulative_filled` argument is the BROKER'S
    cumulative `filled_quantity` from its status poll — NOT a per-call
    delta. Kite reports cumulative (so does Dhan + Groww post-status-
    map). Pre-fix this function added the cumulative value to the
    prior DB value every call, so a chase recovered from DB after a
    restart would inflate `filled_quantity` past `total_qty` (prior
    30 + cumulative 30 = 60 even though only 30 actually traded). The
    template-attach path then sized exit GTTs against the inflated
    value, over-hedging.

    `avg_price` is the broker's running cumulative average fill price
    (most SDKs return cumulative average, not delta-weighted average).
    We store it directly — the broker's number is authoritative.

    Accumulates `filled_quantity` across partials so:
      - the order log shows live `filled/total` progress instead of
        appearing stuck at 0,
      - the UNFILLED give-up path reports the actual unfilled remainder
        instead of restating the original qty,
      - the template attach path sees the accurate `quantity` and
        sizes exit GTTs against the residual, not the original lot.

    Best-effort. Never raises — partial-fill telemetry is
    informational, the chase loop continues whether the write
    succeeds or not.
    """
    if algo_order_id is None or cumulative_filled <= 0:
        return
    try:
        await _c._ch_write_partial_fill_row(
            algo_order_id, cumulative_filled, avg_price, total_qty,
        )
    except Exception as _e:
        _c.logger.debug(f"_record_partial_fill failed: {_e}")


# ── Poll-status terminal handlers (extracted to reduce CC) ──────────────


def _ch_mcx_lots_broker(account: str) -> bool:
    """C3 — True when `account`'s broker ships MCX/NCO order-status
    `filled_quantity` in LOTS (not contracts).

    Reuses `orders.py:_MCX_LOTS_CONVENTION_BROKERS` — the SAME
    allow-list already used to gate the equivalent postback lots→
    contracts conversion — rather than duplicating the broker-id list
    here. Groww is CONFIRMED to report MCX fills in contracts already
    (`groww.py:492`, `translate_qty` no-op at `:1367`); applying the
    Kite/Dhan lots→contracts reverse-translate to a Groww fill count
    would inflate it by lot_size×.

    "zerodha_kite" (canonical `broker_accounts.broker_id`) and "kite"
    (legacy YAML alias) both mean Kite — normalised the same way
    `registry.py`'s own `_KITE_IDS` set does before the allow-list
    membership check.
    """
    try:
        from backend.api.routes.orders import _MCX_LOTS_CONVENTION_BROKERS
        from backend.brokers.registry import _broker_id_for
        bid = str(_broker_id_for(account) or "").lower()
        if bid == "zerodha_kite":
            bid = "kite"
        return bid in _MCX_LOTS_CONVENTION_BROKERS
    except Exception:
        # Conservative default on resolution failure: assume the
        # lots-convention (matches pre-fix behaviour / the majority
        # broker, Kite) rather than silently under-counting a Kite/Dhan
        # fill by skipping the reverse-translate.
        return True


def _ch_reverse_translate_mcx_filled(
    cfg: "ChaseConfig", symbol: str, account: str, raw_filled: int,
) -> int:
    """C3 — reverse-translate a broker's raw `filled_quantity` from LOTS
    to CONTRACTS for MCX/NCO, gated by broker identity (see
    `_ch_mcx_lots_broker`) rather than by exchange alone.

    Non-MCX/NCO exchanges and non-lots-convention brokers pass through
    unchanged.
    """
    if not _c.is_commodity_exchange(cfg.exchange) or raw_filled <= 0:
        return raw_filled
    if not _c._ch_mcx_lots_broker(account):
        return raw_filled
    from backend.brokers.adapters.kite import from_kite_qty
    lot = _c._lot_size_sync(cfg.exchange, symbol)
    return from_kite_qty(cfg.exchange, raw_filled, lot)


async def _ch_read_filled(
    cfg: "ChaseConfig", symbol: str, account: str, raw_filled: int,
) -> "int | None":
    """Broker fill count in contracts; None while an MCX lot size cannot be
    read, because the raw count is then in lots (#212)."""
    from backend.api.routes.orders_partial_fill import fill_in_lots

    def _in_lots() -> bool:
        return fill_in_lots(symbol, _c._lot_size_sync(cfg.exchange, symbol) <= 0, raw_filled)

    if (raw_filled > 0 and _c.is_commodity_exchange(cfg.exchange)
            and _c._ch_mcx_lots_broker(account) and _in_lots()):
        from backend.brokers.adapters.kite import ensure_lot_index
        await ensure_lot_index()
        if _in_lots():
            return None
    return _c._ch_reverse_translate_mcx_filled(cfg, symbol, account, raw_filled)


async def cold_lot_blocks_recovery(row, cfg, broker_order_id: str) -> bool:
    """True (and alerted once) when restart recovery could not count a fill on
    this order. Asked before its cancel, which would otherwise leave the order
    gone with nothing replacing it. The row joins the 30s deferred-recovery
    sweep, which tries again."""
    if await _ch_read_filled(cfg, row.symbol, row.account, 1) is not None:
        return False
    from backend.api.background_tasks.order_tasks import _HALT_DEFERRED_LIVE_CHASE_ROWS
    from backend.api.routes.orders_partial_fill import _alert_once
    _HALT_DEFERRED_LIVE_CHASE_ROWS.add(row.id)
    _alert_once(row, f"chase recovery: MCX lot size not loaded, so order {broker_order_id} was "
                     f"left resting; the restart is retried, check the broker's order book")
    return True


async def _ch_end_unread_fill(
    result: "ChaseResult", order_status: str, account: str, current_order_id: str,
    cfg: "ChaseConfig", symbol: str, transaction_type: str, quantity: int,
    attempt: int, algo_order_id: "int | None", agent_id: "int | None",
) -> None:
    """An order ended with a fill that cannot be counted: the remainder is
    unknown, so no replacement. The row is left CANCEL_FAILED, which the order
    poll settles from broker truth once the lot size is loaded."""
    message = (f"Order {current_order_id} ended {order_status} with a fill that cannot be "
               f"counted (MCX lot size not loaded). Chase stopped, nothing was re-placed. "
               f"Check the broker's order book.")
    _c.logger.error(f"Chase {symbol}: {message}")
    result.status = _c.ChaseStatus.FAILED
    result.detail = message
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=account, symbol=symbol, exchange=cfg.exchange, side=transaction_type,
            qty=quantity, mode="live", source="chase", agent_id=agent_id, error=message,
            bypass_gates=True,
        )
    except Exception as e:
        _c.logger.warning(f"Chase {symbol}: unread-fill alert failed: {e}")
    if algo_order_id is not None:
        _c._ch_mark_ambiguous_abort(algo_order_id)
        await _c._emit_chase_terminal(
            current_order_id, "chase_cancel_failed", symbol, transaction_type, quantity,
            attempts=attempt, algo_order_id=algo_order_id, error=message,
        )


async def _ch_poll_handle_complete(
    result: "ChaseResult", avg_price: float, filled_qty: int,
    quantity: int, attempt: int, remaining_qty: int,
    current_order_id: str, symbol: str, transaction_type: str,
    algo_order_id: "int | None", emit: _c.Callable,
    cumulative_filled: int = 0,
) -> "tuple[str, int]":
    """Handle COMPLETE status: update result + schedule terminal event."""
    result.status    = _c.ChaseStatus.FILLED
    result.fill_price = avg_price
    result.slippage   = abs(avg_price - result.initial_price) * (filled_qty or quantity)
    result.detail     = f"Filled at {avg_price} in {attempt} attempts"
    emit("order_filled", {
        "order_id": current_order_id, "fill_price": avg_price,
        "attempts": attempt, "slippage": result.slippage,
    })
    _c.logger.info(f"Chase {symbol}: FILLED @ {avg_price} "
                f"(attempt {attempt}, slippage ₹{result.slippage:.2f})")
    # C2 (adjacent fix) — persist the FINAL cumulative filled_quantity so
    # downstream template-attach exit GTTs size against the TRUE total
    # (prior partials + this order's own completion), not whatever the
    # last partial-fill write happened to leave in the row. Gated on
    # `cumulative_filled > 0` (prior partials existed on EARLIER orders
    # this chase cycle) so a normal single-shot fill (no prior partials)
    # doesn't get a synthetic "PARTIAL n/n" detail string written.
    # Awaited (not fire-and-forget) so the write commits BEFORE the
    # terminal-event task below snapshots the row for template attach.
    if cumulative_filled > 0:
        await _c._record_partial_fill(algo_order_id, quantity, avg_price, quantity)
    import asyncio as _asyncio
    _c.spawn_retained(_c._emit_chase_terminal(
        current_order_id, "chase_fill",
        symbol, transaction_type, quantity,
        final_price=avg_price, attempts=attempt,
        slippage=result.slippage, algo_order_id=algo_order_id,
    ))
    return "filled", remaining_qty


def _ch_poll_handle_rejected(
    result: "ChaseResult", status: dict, attempt: int, remaining_qty: int,
    account: str, symbol: str, transaction_type: str, quantity: int,
    current_order_id: str, cfg: "ChaseConfig",
    algo_order_id: "int | None", emit: _c.Callable,
    agent_id: "int | None" = None,
) -> "tuple[str, int]":
    """Handle REJECTED status: retry with a fresh price when the
    rejection looks price-related and attempts remain; otherwise abort
    (log, alert, schedule terminal event) same as before.
    """
    status_msg = status.get("status_message", "") or "rejected by broker"
    if _c._ch_rejection_is_recoverable(status_msg) and attempt < cfg.max_attempts:
        _c.logger.warning(
            f"Chase {symbol}: REJECTED (recoverable — {status_msg}) on "
            f"attempt {attempt}/{cfg.max_attempts} — repricing and retrying."
        )
        emit("chase_reprice", {
            "attempt": attempt, "reason": "rejected_recoverable",
            "status_message": status_msg,
        })
        return "rejected_continue", remaining_qty

    abort_msg  = f"Order rejected by broker: {status_msg}"
    _c.logger.error(f"Chase {symbol}: REJECTED — {status_msg}. Aborting chase.")
    from backend.api.algo.expiry_funds_rejection import escalate_funds_rejection  # #120
    escalate_funds_rejection(cfg, account, symbol, transaction_type, quantity, status_msg)
    result.status = _c.ChaseStatus.FAILED
    result.detail = abort_msg
    emit("chase_failed", {
        "attempts": attempt, "error": abort_msg,
        "reason": "broker_rejected", "status_message": status_msg,
    })
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=account, symbol=symbol, exchange=cfg.exchange,
            side=transaction_type, qty=quantity, mode="live", source="chase",
            error=abort_msg, agent_id=agent_id,
        )
    except Exception:
        pass
    import asyncio as _asyncio
    _c.spawn_retained(_c._emit_chase_terminal(
        current_order_id, "chase_failed",
        symbol, transaction_type, quantity,
        attempts=attempt, error=abort_msg, algo_order_id=algo_order_id,
    ))
    return "rejected", remaining_qty


def _ch_poll_handle_cancelled(
    result: "ChaseResult", status: dict, attempt: int, remaining_qty: int,
    current_order_id: str, symbol: str, transaction_type: str, quantity: int,
    algo_order_id: "int | None", emit: _c.Callable,
) -> "tuple[str, int]":
    """Handle CANCELLED status: distinguish operator-kill from broker auto-cancel."""
    # 2026-10-23 Kill-lifecycle fix — also check the algo-order-id-keyed
    # signal, not just the broker_order_id-keyed one: a broker-side
    # CANCELLED landing for an id the operator's Kill click never even
    # read (because chase had already cancelled-and-replaced past it)
    # must still be recognized as an operator kill, not misclassified
    # as a broker auto-cancel that triggers `cancelled_continue` (which
    # would silently re-place the order the operator just tried to stop).
    killed_by_op = _c.is_killed(current_order_id) or (
        algo_order_id is not None and _c.is_order_killed(algo_order_id)
    )
    _c.logger.warning(
        f"Chase {symbol}: order CANCELLED "
        f"(operator_kill={killed_by_op}) — "
        f"{status.get('status_message', '')}"
    )
    external = (not killed_by_op
                and BROKER_TO_ALGO_STATUS.get(str(status.get("status", "")).upper()) == "CANCELLED")
    if killed_by_op or external:
        result.status = _c.ChaseStatus.CANCELLED
        result.detail = ("Chase cancelled by operator" if killed_by_op
                         else "Order cancelled outside the platform; chase stopped (#56)")
        emit("chase_cancelled", {"attempts": attempt})
        import asyncio as _asyncio
        _c.spawn_retained(_c._emit_chase_terminal(
            current_order_id, "chase_cancelled",
            symbol, transaction_type, quantity,
            attempts=attempt, algo_order_id=algo_order_id,
        ))
        return "killed", remaining_qty
    # EXPIRED (validity lapse) is the only non-operator case that still re-places.
    return "cancelled_continue", remaining_qty


async def _chase_poll_status(
    account: str,
    current_order_id: str,
    cfg: _c.ChaseConfig,
    symbol: str,
    transaction_type: str,
    quantity: int,
    result: _c.ChaseResult,
    attempt: int,
    remaining_qty: int,
    algo_order_id: int | None,
    emit: _c.Callable,
    cumulative_filled: int = 0,
    current_order_filled: int = 0,
    agent_id: "int | None" = None,
) -> tuple[str | None, int, int, int]:
    """Check order status after the per-attempt sleep. Mutates result in-place.

    `cumulative_filled` is the chase-WIDE running total (across every
    order placed so far this chase cycle) — NOT this specific order's
    own fill count. `current_order_filled` is how much of THIS order's
    own (from-zero) fill has already been folded into
    `cumulative_filled` — it lets repeated polls of the same still-
    resting order detect only the NEW delta instead of re-adding the
    whole amount (C2 fix; see module-level notes in `chase_order`).

    Returns (signal, new_remaining_qty, new_cumulative_filled,
    new_current_order_filled) where signal is one of:
      'filled'            — order fully complete; caller should return result
      'killed'            — operator cancelled; caller should return result
      'rejected'          — broker rejected, non-recoverable; caller should return result
      'rejected_continue' — broker rejected but the reason looks price-
                            related and attempts remain; caller resets
                            current_order_id and retries with a fresh price
      'cancelled_continue'— broker/external cancel, NOT operator; caller resets
                            current_order_id and sleeps backoff before continuing
      None                — partial fill or no notable status; caller continues loop

    The consecutive_errors counter is NOT managed here — it lives in
    chase_order's outer except block so broker exceptions (raised before
    this helper is called) are still caught correctly.
    """
    # Check status
    status = await _c._run(_c._order_status, account, current_order_id)
    order_status = status.get("status", "").upper()
    if BROKER_TO_ALGO_STATUS.get(order_status) == "CANCELLED":   # "CANCELLED AMO" (#228)
        order_status = "CANCELLED"
    # Sprint D / C3 — Kite AND Dhan report `filled_quantity` in
    # WHATEVER units `place_order` was given. For MCX/NCO those two
    # brokers were placed in LOTS (translate_qty divides by lot_size),
    # so the status filled_quantity is also in lots — but our
    # `remaining_qty` / `quantity` track CONTRACTS. Groww already
    # reports MCX fills in contracts, so it must NOT go through this
    # reverse-translate (broker-gated via `_ch_mcx_lots_broker`).
    _raw_filled = int(status.get("filled_quantity", 0) or 0)
    filled_qty = await _ch_read_filled(cfg, symbol, account, _raw_filled)
    if filled_qty is None:
        if order_status in ("CANCELLED", "EXPIRED", "REJECTED"):
            await _ch_end_unread_fill(
                result, order_status, account, current_order_id, cfg, symbol,
                transaction_type, quantity, attempt, algo_order_id, agent_id)
            return "rejected", remaining_qty, cumulative_filled, current_order_filled
        # Live: counters stand. COMPLETE: the whole order, whatever the count.
        filled_qty, avg_price = 0, status.get("average_price", 0)
    else:
        avg_price = _c._ch_vwap_note(
            algo_order_id, current_order_id, filled_qty, status.get("average_price", 0))

    if order_status == "COMPLETE":
        signal, remaining_qty = await _c._ch_poll_handle_complete(
            result, avg_price, filled_qty, quantity, attempt, remaining_qty,
            current_order_id, symbol, transaction_type, algo_order_id, emit,
            cumulative_filled,
        )
        return signal, remaining_qty, quantity, filled_qty

    # C2 fix — `filled_qty` is THIS order's own from-zero cumulative
    # fill (every SDK reports cumulative-per-order, never a delta). The
    # pre-fix code subtracted `quantity - remaining_qty` (the chase-WIDE
    # total filled by PRIOR orders) from `filled_qty` as if `filled_qty`
    # were itself a chase-wide total — it isn't, so two orders each
    # filling half the quantity independently summed to double-counted
    # `remaining_qty` and a full duplicate re-order. Comparing against
    # `current_order_filled` (this order's own previously-observed fill)
    # instead correctly isolates the NEW delta regardless of how much
    # any earlier order already contributed.
    if filled_qty > current_order_filled:
        _new_delta = filled_qty - current_order_filled
        cumulative_filled += _new_delta
        current_order_filled = filled_qty
        remaining_qty = max(0, quantity - cumulative_filled)
        if cumulative_filled < quantity:
            result.status = _c.ChaseStatus.PARTIAL
            _c.logger.info(
                f"Chase {symbol}: partial fill +{_new_delta} "
                f"(total {cumulative_filled}/{quantity}, remaining {remaining_qty})"
            )
            emit("partial_fill", {"filled": cumulative_filled, "delta": _new_delta,
                                  "remaining": remaining_qty})
        await _c._record_partial_fill(algo_order_id, cumulative_filled, avg_price, quantity)

    if order_status == "REJECTED":
        signal, remaining_qty = _c._ch_poll_handle_rejected(
            result, status, attempt, remaining_qty,
            account, symbol, transaction_type, quantity,
            current_order_id, cfg, algo_order_id, emit,
            agent_id=agent_id,
        )
        return signal, remaining_qty, cumulative_filled, current_order_filled

    if order_status in ("CANCELLED", "EXPIRED"):
        signal, remaining_qty = _c._ch_poll_handle_cancelled(
            result, status, attempt, remaining_qty,
            current_order_id, symbol, transaction_type, quantity,
            algo_order_id, emit,
        )
        if signal == "cancelled_continue":  # #212: keeps its fill in the row's chain
            await _c._ch_append_superseded_id(algo_order_id, current_order_id)
        return signal, remaining_qty, cumulative_filled, current_order_filled

    # No terminal status — partial fill or benign (e.g. OPEN/TRIGGER_PENDING).
    return None, remaining_qty, cumulative_filled, current_order_filled


def _chase_default_cfg() -> "ChaseConfig":
    """Build a ChaseConfig from /admin/settings (DB → YAML fallback).

    Extracted from chase_order to keep that function's branch count low.
    Lazy-imports settings helpers to avoid circular imports at module load.
    """
    from backend.api.algo.chase_tiers import build_chase_config
    return build_chase_config("med")   # #43: the one accessor (settings-scaled 'med')
