"""
Chase helpers: cancel-and-capture, kill checks, stuck/ambiguous aborts and loop guards.

Moved verbatim from chase.py. Every reference to a chase-module global is
resolved through the chase module (`_c`) at call time so tests that patch
`backend.api.algo.chase.<name>` keep working. Re-exported from chase.py.
"""

import backend.api.algo.chase as _c


async def _ch_capture_late_fill(
    account: str, order_id: str, cfg: "ChaseConfig", symbol: str,
    quantity: int, cumulative_filled: int, current_order_filled: int,
    algo_order_id: "int | None",
) -> "tuple[int, int, int, float, bool]":
    """C2 — poll the just-cancelled order's FINAL status and fold any
    fill that happened between the LAST regular poll and the cancel
    into `cumulative_filled`, before the next attempt sizes its
    replacement order off a stale `remaining_qty`.

    Deliberately called AFTER `_ch_cancel_previous` (not immediately
    before it, as literally specified) — a limit order's
    `filled_quantity` freezes the instant a cancel is confirmed (no
    further quantity can trade against a cancelled order), so reading
    status post-cancel closes the read/cancel race window entirely
    instead of merely narrowing it. This achieves the spec's stated
    goal ("a fill racing the cancel isn't lost") more robustly than a
    pre-cancel read would.

    2026-09 council audit fix (risk lens) — this same post-cancel status
    read is now ALSO used to verify the cancel actually landed, closing
    a real duplicate-order gap: `_ch_cancel_previous` swallows any
    `broker.cancel_order` exception with only a warning log, with no
    signal of whether the order is genuinely gone. Without this check,
    the caller would proceed to place a FRESH replacement order for the
    full `remaining_qty` regardless — if the old order was in fact still
    resting live at the broker (a silently-failed cancel), that produces
    TWO live orders for the same leg, each capable of filling
    independently, with the old one never polled or reconciled again
    once `current_order_id` moves to the new order. `cancel_confirmed`
    (the new 5th return value) is True only when the post-cancel status
    is genuinely terminal (`_CH_CONFIRMED_GONE_STATUSES`); False for any
    other status OR when the status read itself fails — fail-SAFE
    (assume it might still be resting) rather than fail-open, since a
    false "confirmed" here is exactly the duplicate-order risk being
    closed.

    Best-effort on the fill-capture side — never raises for that part; a
    failed poll just means the fill (if any) is picked up by whatever
    reconciliation already exists downstream (next `_task_performance`
    sweep). The confirmation signal degrades safely to False on the
    same failure rather than being silently skipped.

    Returns (cumulative_filled, current_order_filled, remaining_qty,
    avg_price, cancel_confirmed).
    """
    avg_price = 0.0
    cancel_confirmed = False
    try:
        status = await _c._run(_c._order_status, account, order_id)
        _raw = int((status or {}).get("filled_quantity", 0) or 0)
        from backend.api.algo.chase_poll import _ch_read_filled
        filled_qty = await _ch_read_filled(cfg, symbol, account, _raw)
        if filled_qty is None:  # unknown remainder: unconfirmed, so nothing is re-placed
            raise RuntimeError("MCX lot size not loaded, the fill cannot be counted")
        avg_price = _c._ch_vwap_note(
            algo_order_id, order_id, filled_qty,
            float((status or {}).get("average_price", 0) or 0))
        order_status_str = str((status or {}).get("status", "")).upper()
        cancel_confirmed = order_status_str in _c._CH_CONFIRMED_GONE_STATUSES
        if not cancel_confirmed:
            # 2026-10-28 operator-reported noise: this is routine, expected-
            # to-recur telemetry — it fires on EVERY cancel-and-replace
            # attempt while the broker's own cancel confirmation merely
            # lags a poll cycle or two (e.g. 'CANCEL PENDING'), not a real
            # problem on its own. A bare logger.warning(...) with no
            # explicit tags falls through tags_for()'s logger-name
            # fallback to `record.name.rsplit(".", 1)[-1]` == "chase" —
            # which happens to ALSO be a real, catalogued alert tag (this
            # module's own deliberate CRITICAL alerts legitimately use
            # it), so this routine WARNING was accidentally classified as
            # alert-shaped by `_looks_alert_shaped()`, matched no real
            # agent, and paged every real channel via the no-cooldown
            # UNROUTED_ALERT_AGENT catch-all on every single occurrence.
            # `chase_internal` is a deliberately UNCATALOGUED tag (same
            # precedent as routes/auth.py's `_AUTH_INTERNAL_TAGS`) — it
            # replaces, not adds to, the fallback tag, so this record no
            # longer matches the known-alert-tag vocabulary and stays a
            # log-only WARNING. The genuinely alert-worthy version of
            # this condition — chase actually GIVING UP with the cancel
            # still unconfirmed — is a separate, already-alerting path
            # (`_ch_cancel_and_capture`'s CRITICAL + urgent ntfy, and
            # `_ch_exhaust_max_attempts`/`_ch_abort_stuck`'s own alerts).
            _c.logger.warning(
                "Chase %s: cancel NOT confirmed for order %s — broker "
                "status is %r (not one of %s). Order may still be "
                "resting live.",
                symbol, order_id, order_status_str or "<unreadable>",
                sorted(_c._CH_CONFIRMED_GONE_STATUSES),
                extra={"tags": ["chase_internal"]},
            )
        if filled_qty > current_order_filled:
            delta = filled_qty - current_order_filled
            cumulative_filled += delta
            current_order_filled = filled_qty
            _c.logger.info(
                f"Chase {symbol}: captured late fill +{delta} on order {order_id} "
                f"after cancel-and-replace (cumulative {cumulative_filled}/{quantity})"
            )
            await _c._record_partial_fill(algo_order_id, cumulative_filled, avg_price, quantity)
    except Exception as e:
        _c.logger.warning(
            "Chase %s: late-fill/cancel-confirmation capture failed for "
            "order %s: %s — treating cancel as UNCONFIRMED (fail-safe)",
            symbol, order_id, e,
        )
        cancel_confirmed = False
    remaining_qty = max(0, quantity - cumulative_filled)
    return cumulative_filled, current_order_filled, remaining_qty, avg_price, cancel_confirmed


async def _ch_final_cancel_and_confirm(
    account: str, order_id: "str | None", cfg: "ChaseConfig", symbol: str,
    quantity: int, cumulative_filled: int, current_order_filled: int,
    algo_order_id: "int | None",
) -> "tuple[bool, int, int, float]":
    """Best-effort cancel + multi-read confirm for an ABORT context
    OUTSIDE the normal per-attempt cancel-and-replace flow (exhaustion,
    consecutive-errors, stuck — fix #1/#2/#3/#4). Reuses the exact same
    cancel-previous + multi-read confirm loop the normal mid-chase path
    already runs (`_ch_cancel_previous` + `_ch_capture_late_fill`, the
    same constants `_CH_CANCEL_CONFIRM_READS` / `_CH_CANCEL_CONFIRM_WAIT_S`)
    instead of a bare fire-and-forget `_cancel_order` call that swallows
    its own exception and never tells the caller whether anything is
    still resting live.

    No-op (vacuously "confirmed" — nothing was resting, so there's
    nothing ambiguous) when `order_id` is falsy.

    Returns (cancel_confirmed, cumulative_filled, current_order_filled,
    avg_price).
    """
    if not order_id:
        return True, cumulative_filled, current_order_filled, 0.0
    _noop_emit: _c.Callable = lambda *_a, **_k: None
    await _c._ch_cancel_previous(account, order_id, cfg, symbol, 0, _noop_emit)
    avg_price = 0.0
    cancel_confirmed = False
    for _confirm_try in range(_c._CH_CANCEL_CONFIRM_READS):
        cumulative_filled, current_order_filled, _remaining, avg_price, cancel_confirmed = (
            await _c._ch_capture_late_fill(
                account, order_id, cfg, symbol, quantity,
                cumulative_filled, current_order_filled, algo_order_id,
            )
        )
        if cancel_confirmed:
            break
        if _confirm_try + 1 < _c._CH_CANCEL_CONFIRM_READS:
            await _c.asyncio.sleep(_c._CH_CANCEL_CONFIRM_WAIT_S)
    return cancel_confirmed, cumulative_filled, current_order_filled, avg_price


def _ch_already_filled_at_start(
    quantity: int, cumulative_filled: int, remaining_qty: int,
    result: "ChaseResult", symbol: str, transaction_type: str,
    algo_order_id: "int | None", emit: _c.Callable,
    avg_price: float = 0.0,
) -> "ChaseResult | None":
    """C4 — pre-loop guard: True when recovery already started fully
    filled (nothing left to chase). Returns a finalized FILLED
    ChaseResult when so, else None (caller proceeds into the loop).

    `avg_price` must be the REAL recovered fill price (from
    `chase_order`'s `already_filled_price` param), not a placeholder —
    it gates whether `_emit_chase_terminal` fires the auto-TP/
    template-attach hooks (see `_ch_zero_remaining_fill`'s docstring)."""
    if remaining_qty > 0 or quantity <= 0:
        return None
    _c.logger.info(
        f"Chase {symbol}: already fully filled ({cumulative_filled}/{quantity}) "
        f"at start — skipping chase."
    )
    return _c._ch_zero_remaining_fill(
        result, symbol, transaction_type, quantity,
        0, None, algo_order_id, emit, avg_price,
    )


async def _ch_build_cancel_unconfirmed_abort(
    result: "ChaseResult", symbol: str, account: str, transaction_type: str,
    quantity: int, remaining_qty: int, attempt: int,
    current_order_id: "str | None", algo_order_id: "int | None", emit: _c.Callable,
    agent_id: "int | None" = None,
) -> "ChaseResult":
    """2026-09 council audit fix (risk lens) — abort path for a cancel
    that could not be confirmed. Fail-SAFE: never place a replacement
    order in this state, since the old order may still be live at the
    broker and a replacement would risk two simultaneous live orders for
    the same leg (up to 2x the intended position, silently). Fires a
    CRITICAL ntfy alert — this is exactly the scenario that needs a
    human to manually check the broker's order book, and prior to this
    fix neither this path nor its sibling (_chase_abort_on_consecutive_
    errors, _ch_exhaust_max_attempts) fired any operator-visible alert
    for a cancel failure.

    2026-10-23 chase robustness: (1) now `async` — the terminal write
    below is `await`ed (not fire-and-forget) so the CANCEL_FAILED status
    is guaranteed committed before `chase_order()`'s wrapper runs its
    item-8b backstop reconcile; a late fire-and-forget write landing
    AFTER that backstop could otherwise stomp a correctly-reconciled
    CANCELLED/FILLED status back to CANCEL_FAILED (CANCEL_FAILED is
    deliberately not in ALGO_ORDER_FINAL_STATUSES, so nothing else would
    block that overwrite). (2) outcome is the new `chase_cancel_failed`
    (-> AlgoOrder.status = CANCEL_FAILED), not `chase_failed` (->
    REJECTED) — the broker-side fate here is genuinely UNKNOWN, so
    REJECTED (which permanently blocks a later real fill from ever being
    recorded) is wrong. (3) marks this algo_order_id for the one-shot
    backstop reconcile.
    """
    # 2026-10 notification-masking audit — `result.detail` reaches
    # `actions_live.py`'s re-raised RuntimeError and the CRITICAL log
    # line below verbatim; mask the account here at the source, same
    # pattern as `_ch_abort_ambiguous_place_timeout`'s `_masked_acct`.
    from backend.shared.helpers.utils import mask_account
    _masked_acct = mask_account(account)
    result.status = _c.ChaseStatus.FAILED
    result.order_id = current_order_id or ""
    result.detail = (
        f"Chase ABORTED — cancel not confirmed for order {current_order_id} "
        f"after attempt {attempt}. It may still be resting live at the "
        f"broker; no replacement order was placed to avoid a possible "
        f"duplicate. Manually check {_masked_acct}'s order book for {symbol}."
    )
    _c.logger.critical(
        "Chase %s: %s", symbol, result.detail,
        extra={
            "tags": ["chase", "alert"], "alert_event": "cancel_unconfirmed",
            # 2026-10-23 fix #4 originally set `action_required: True`
            # here. `chase-cancel-alert`'s own static override
            # (alert_routing.py) already carries urgent ntfy
            # unconditionally, so that flag's only REAL effect at this
            # call site was the forced-email append
            # (event_agents.py:_apply_action_required_email_gate) — the
            # ntfy gate had nothing left to do (priority was already
            # "urgent" in the static config). 2026-11-04 channel-routing
            # audit (operator: "Email market info and summary[,]
            # telegram all the alerts") — email is reserved for
            # market-info/summary alerts; this is neither. The key is
            # omitted entirely (NOT set to `False`) — `False` would
            # strip ntfy outright (see
            # `_apply_action_required_ntfy_gate`'s own docstring: "False
            # -> returns None for an ntfy channel"), which is the
            # opposite of what's wanted here. Omitted/absent passes both
            # gates through unchanged, so telegram and the already-static
            # urgent ntfy are untouched; only the forced-email append no
            # longer fires.
            "transaction_type": transaction_type, "symbol": symbol, "account": account,
            "order_id": current_order_id, "attempt": attempt,
            "quantity": quantity, "remaining_qty": remaining_qty,
            "agent_id": agent_id,
            # 2026-11-06 (operator SSOT instruction) — "Source: chase
            # triggered manually/by {agent}" replaces the plain
            # "Agent: {origin}" label (`event_agents.py:_render_chase_
            # cancel`). Set here, not only passed to the renderer
            # locally, so the trailing `#chase` tag (built from THIS
            # SAME extra dict) agrees with the header.
            "source_type": "process", "source_name": "chase",
        },
    )
    emit("chase_cancel_unconfirmed", {
        "order_id": current_order_id, "attempt": attempt,
        "remaining_qty": remaining_qty,
    })
    if algo_order_id is not None:
        _c._ch_mark_ambiguous_abort(algo_order_id)
        try:
            await _c._emit_chase_terminal(
                current_order_id or "", "chase_cancel_failed",
                symbol, transaction_type, quantity,
                attempts=attempt, algo_order_id=algo_order_id,
                error="cancel_unconfirmed — possible resting duplicate order",
            )
        except Exception:
            pass
    return result


async def _ch_cancel_and_capture(
    account: str, current_order_id: "str | None", cfg: "ChaseConfig",
    symbol: str, attempt: int, emit: _c.Callable,
    quantity: int, remaining_qty: int,
    cumulative_filled: int, current_order_filled: int,
    algo_order_id: "int | None", result: "ChaseResult", transaction_type: str,
    agent_id: "int | None" = None,
) -> "tuple[int, int, int, ChaseResult | None]":
    """Cancel the previous resting order (if any) and capture any fill
    that landed in the race window before the cancel confirmed (C2).

    Returns (cumulative_filled, current_order_filled, remaining_qty,
    early_result). `early_result` is non-None when the caller must
    immediately `return early_result` — either because the late-fill
    capture revealed `cumulative_filled` already reached `quantity` (so
    there's nothing left to place a replacement order for), or (2026-09
    council audit fix) because the cancel itself could not be confirmed
    and the chase has been safely aborted rather than risk placing a
    duplicate live order.
    """
    await _c._ch_cancel_previous(account, current_order_id, cfg, symbol, attempt, emit)
    if not current_order_id:
        return cumulative_filled, current_order_filled, remaining_qty, None
    # A cancel can land at the broker a moment after the cancel call returns,
    # so a single status read may not show the final state yet. Re-read a few
    # times before treating the cancel as unconfirmed. Re-reading is safe: the
    # late-fill capture only adds fills it has not already counted.
    for _confirm_try in range(_c._CH_CANCEL_CONFIRM_READS):
        cumulative_filled, current_order_filled, remaining_qty, late_avg_price, cancel_confirmed = (
            await _c._ch_capture_late_fill(
                account, current_order_id, cfg, symbol, quantity,
                cumulative_filled, current_order_filled, algo_order_id,
            )
        )
        if cancel_confirmed or remaining_qty <= 0:
            break
        if _confirm_try + 1 < _c._CH_CANCEL_CONFIRM_READS:
            await _c.asyncio.sleep(_c._CH_CANCEL_CONFIRM_WAIT_S)
    if remaining_qty > 0 and not cancel_confirmed:
        early = await _c._ch_build_cancel_unconfirmed_abort(
            result, symbol, account, transaction_type, quantity,
            remaining_qty, attempt, current_order_id, algo_order_id, emit,
            agent_id=agent_id,
        )
        return cumulative_filled, current_order_filled, remaining_qty, early
    if remaining_qty <= 0:
        early = _c._ch_zero_remaining_fill(
            result, symbol, transaction_type, quantity, attempt,
            current_order_id, algo_order_id, emit, late_avg_price,
        )
        return cumulative_filled, current_order_filled, remaining_qty, early
    # Reaching here means current_order_id was set AND cancel_confirmed
    # was True (both abort branches above already returned otherwise) —
    # i.e. the cancel genuinely landed and the caller is about to place
    # the replacement order.
    #
    # 2026-10-23 chase robustness (fix #6) — flag the just-superseded id
    # BEFORE the caller places the replacement order (the exact point
    # that closes the original duplicate-open-order-card race: by the
    # time the new order is visible broker-side, the old id is already
    # recorded here).
    await _c._ch_append_superseded_id(algo_order_id, current_order_id)
    await _c._ch_write_cancel_confirmed_event(
        algo_order_id, current_order_id, attempt, remaining_qty,
    )
    return cumulative_filled, current_order_filled, remaining_qty, None


def _ch_zero_remaining_fill(
    result: "ChaseResult", symbol: str, transaction_type: str, quantity: int,
    attempt: int, current_order_id: "str | None", algo_order_id: "int | None",
    emit: _c.Callable, avg_price: float,
) -> "ChaseResult":
    """C2/C4 — finalize the chase as FILLED when `cumulative_filled` has
    reached `quantity` OUTSIDE the normal broker COMPLETE-status path:
    either the post-cancel late-fill capture revealed the previous
    order actually finished in the race window before the cancel
    landed, or (C4) a service-restart recovery started already fully
    filled (no order needs to be — or safely CAN be — placed for a
    zero/negative remaining quantity).

    Mirrors `_ch_poll_handle_complete` so the AlgoOrder row + terminal
    event + downstream Auto-TP / template-attach hooks fire identically
    regardless of which code path detected the fill.
    """
    result.status = _c.ChaseStatus.FILLED
    result.fill_price = avg_price
    result.slippage = abs(avg_price - result.initial_price) * quantity
    result.detail = f"Filled at {avg_price} in {attempt} attempts"
    emit("order_filled", {
        "order_id": current_order_id, "fill_price": avg_price,
        "attempts": attempt, "slippage": result.slippage,
    })
    _c.logger.info(
        f"Chase {symbol}: FILLED @ {avg_price} (attempt {attempt}, "
        f"detected via post-cancel/recovery reconciliation — no new order placed)"
    )
    _c.spawn_retained(_c._emit_chase_terminal(
        current_order_id or "", "chase_fill",
        symbol, transaction_type, quantity,
        final_price=avg_price, attempts=attempt,
        slippage=result.slippage, algo_order_id=algo_order_id,
    ))
    return result


async def _ch_post_replace_kill_check(
    account: str, current_order_id: "str | None",
    cfg: "ChaseConfig", result: "ChaseResult",
    symbol: str, transaction_type: str, quantity: int,
    attempt: int, algo_order_id: "int | None", emit: _c.Callable,
) -> bool:
    """Check and handle an operator-kill race, both immediately after a
    cancel-and-replace (called right after `place_order`, `current_order_id`
    always set) AND at the top of every loop iteration via `_ch_loop_guards`
    (`current_order_id` may be `None`/empty on attempt 1, before anything
    has been placed yet).

    2026-10-23 Kill-lifecycle fix — checks BOTH the broker_order_id-keyed
    signal (`is_killed`, the pre-existing one-shot check) and the new
    algo-order-id-keyed signal (`is_order_killed`). The broker_order_id
    check alone misses the case where the operator's Kill click read a
    STALE broker_order_id (chase had already replaced it, concurrently,
    by the time the broker cancel call landed) — `is_order_killed` is set
    by `kill_chase` regardless of which broker_order_id it read, so it
    still fires here even when the id-keyed check can't match.

    Returns True when the kill was detected and the caller should
    `return result`. Returns False (normal path) when no kill is pending.
    """
    if not (
        _c.is_killed(current_order_id or "")
        or (algo_order_id is not None and _c.is_order_killed(algo_order_id))
    ):
        return False
    _c.logger.info(
        f"Chase {symbol}: operator-kill detected for "
        f"broker_order_id={current_order_id or '(none placed yet)'}. "
        f"Cancelling + terminating."
    )
    _cancel_confirmed = True
    if current_order_id:
        try:
            await _c._run(_c._cancel_order, account, current_order_id, cfg.variety, cfg.exchange)
        except Exception as _ke:
            _c.logger.warning(f"Chase {symbol}: post-replace kill cancel failed: {_ke}")
            _cancel_confirmed = False
    if not _cancel_confirmed:
        # 2026-10-23 Kill-lifecycle fix — a failed cancel here is the
        # SAME ambiguity class as every other unconfirmed-cancel abort
        # in this file (see `_ch_cancel_and_capture`'s identical
        # pattern): the order may still be resting live at the broker.
        # Reporting CANCELLED unconditionally would recreate, inside
        # the chase loop itself, the exact false-success bug this fix
        # closed at the `kill_chase` HTTP response layer. Write
        # CANCEL_FAILED (non-final — a late fill still applies) and
        # mark for the item-8b backstop reconcile instead.
        # 2026-10 notification-masking audit — same source-side mask as
        # `_ch_build_cancel_unconfirmed_abort` above; `result.detail` can
        # reach a plain RuntimeError re-raise unmasked otherwise.
        from backend.shared.helpers.utils import mask_account
        _masked_acct = mask_account(account)
        result.status = _c.ChaseStatus.FAILED
        result.detail = (
            f"Kill requested but broker cancel for {current_order_id} could "
            f"not be confirmed — it may still be resting live. Manually "
            f"check {_masked_acct}'s order book for {symbol}."
        )
        emit("chase_cancel_unconfirmed", {
            "order_id": current_order_id, "attempt": attempt,
            "reason": "operator-kill-cancel-failed",
        })
        if algo_order_id is not None:
            _c._ch_mark_ambiguous_abort(algo_order_id)
            try:
                await _c._emit_chase_terminal(
                    current_order_id or "", "chase_cancel_failed",
                    symbol, transaction_type, quantity,
                    attempts=attempt, algo_order_id=algo_order_id,
                    error="Killed by operator — cancel unconfirmed",
                )
            except Exception:
                pass
        return True
    result.status = _c.ChaseStatus.CANCELLED
    result.detail = "Killed by operator (post-replace race)"
    emit("order_cancelled", {
        "order_id": current_order_id, "attempt": attempt,
        "reason": "operator-kill-post-replace",
    })
    import asyncio as _asyncio
    _c.spawn_retained(_c._emit_chase_terminal(
        current_order_id or "", "chase_cancelled",
        symbol, transaction_type, quantity,
        attempts=attempt, algo_order_id=algo_order_id,
        error="Killed by operator",
    ))
    return True


# ── 2026-10-23 chase robustness: stuck/timeout detection (fix #3) + ─────
# external-final-status drift check (fix #8a). Kept as small, standalone
# `_ch_*` helpers composed through ONE combined call site
# (`_ch_loop_guards`) so `_chase_order_impl`'s own branch count grows by
# exactly one `if` for both checks together (CC gate).


def _ch_stuck_ceiling_seconds(cfg: "ChaseConfig") -> float:
    """Wall-clock ceiling for the stuck-detector, derived from `cfg` (not
    a fixed constant) so it is always strictly LESS than the full
    `max_attempts x interval_seconds` budget `_ch_exhaust_max_attempts`
    would eventually hit on its own — this fires FIRST, as an earlier,
    more specific "stuck" signal for a chase making no real progress,
    instead of silently grinding through recoverable-rejection retries /
    cancelled_continue / price<=0-continue loops for the chase's entire
    attempt budget before anyone is told anything. Floor of 60s so a
    fast/aggressive HIGH-tier config (e.g. interval=10s) doesn't trip
    this on perfectly normal early-chase latency.
    """
    return max(60.0, cfg.max_attempts * cfg.interval_seconds * 0.5)


async def _ch_check_external_final_status(algo_order_id: "int | None") -> "str | None":
    """Fix #8a — cheap, read-only, UNLOCKED single-column re-read of the
    AlgoOrder row's OWN status, run at the top of every attempt
    iteration. Catches drift an external writer (a postback that landed
    ahead of this chase's own next poll, or an admin reconcile) may have
    introduced since the chase loop's local state was last synced —
    closing the gap where the chase would otherwise place a FRESH
    cancel-and-replace order AFTER the row was already finalized
    elsewhere, instead of only detecting that race post-hoc at the next
    `_sync_algo_order_id` call (`_ch_abort_on_sync_race`).

    Returns the row's current status string when it's ALREADY in
    `ALGO_ORDER_FINAL_STATUSES`; `None` otherwise (the common case —
    nothing to react to). Fails open (returns `None`) on any DB error —
    a check that can't run must never itself abort a healthy chase.
    """
    if algo_order_id is None:
        return None
    try:
        from backend.api.models import ALGO_ORDER_FINAL_STATUSES
        async with _c._async_session() as _s:
            st = (await _s.execute(
                _c._sql_select(_c._AlgoOrder.status).where(_c._AlgoOrder.id == int(algo_order_id))
            )).scalar_one_or_none()
        return st if st in ALGO_ORDER_FINAL_STATUSES else None
    except Exception as _e:
        _c.logger.debug("[CHASE] external-final-status check failed: %s", _e)
        return None


async def _ch_periodic_broker_truth_check(
    account: str, current_order_id: "str | None", algo_order_id: "int | None",
    attempt: int, symbol: str, cfg: "ChaseConfig", agent_id: "int | None" = None,
) -> "str | None":
    """Fix #8a, "during an active chase" trigger — every
    `_CH_RECONCILE_EVERY_N_ATTEMPTS` attempts, re-verify the CURRENTLY-
    tracked resting order against real broker truth via the canonical
    single-order-view accessor (`orders_helpers.py:get_broker_order_truth`
    / `apply_order_truth` — 2026-10-23 coordinator redirect: the SAME
    accessor the item-8b backstop below uses, not a second divergent
    implementation), beyond the normal per-attempt single-order poll
    (`_chase_poll_status`'s own `_order_status` call). Catches drift a
    missed postback or an external admin action introduced that the
    plain DB-status check (`_ch_check_external_final_status`) wouldn't
    see if nothing has written a new status yet.

    2026-10-23 audit fix (O5) — now routes through the shared
    `order_poll.py:reconcile_row_and_followup` wrapper (via its
    `owning_chase=True` kwarg — this check runs WHILE the chase is
    marked active for this very row via `_ch_mark_chase_active`, which
    spans the whole `chase_order()` retry loop, so the wrapper's normal
    `is_chase_active` no-op gate would otherwise ALWAYS short-circuit
    it; `owning_chase=True` skips that gate for exactly this one
    caller), instead of calling `apply_order_truth` directly, so a fill
    this check catches gets the same template-attach / ws-resubscribe
    treatment the watchdog and order-poll sweep already get.
    `fire_alert=False` is deliberate: an `order_correction` alert here
    would be a false alarm for what is actually a completely normal,
    self-resolving chase fill — chase's own `_emit_chase_terminal`/
    alert path (for the normal in-loop fill) is the correct
    notification channel for this outcome, not the generic corrector
    alert.

    Returns the resolved `AlgoOrder.status` string when
    `apply_order_truth` actually wrote one this call; `None` otherwise
    (not this attempt's turn to check, nothing resolved yet, or the
    check itself failed — fails open, same as its sibling).
    """
    if algo_order_id is None or not current_order_id:
        return None
    if attempt % _c._CH_RECONCILE_EVERY_N_ATTEMPTS != 0:
        return None
    try:
        from types import SimpleNamespace
        from backend.api.algo.order_poll import reconcile_row_and_followup
        _row = SimpleNamespace(
            id=algo_order_id, broker_order_id=current_order_id,
            status="OPEN", account=account, symbol=symbol,
            exchange=cfg.exchange, agent_id=agent_id,
        )
        truth = await reconcile_row_and_followup(
            _row, source="chase-periodic", fire_alert=False, owning_chase=True,
        )
        return truth.algo_status if truth is not None else None
    except Exception as _e:
        _c.logger.debug("[CHASE] periodic broker-truth check failed: %s", _e)
        return None


async def _ch_external_final_status_result(
    ext_status: str, algo_order_id: int, symbol: str, transaction_type: str,
    quantity: int, attempt: int, result: "ChaseResult", emit: _c.Callable,
) -> "ChaseResult":
    """Build a `ChaseResult` reflecting a row ALREADY finalized — either
    by some OTHER writer entirely (fix #8a's plain DB-status check: a
    postback or admin reconcile raced ahead of this chase's own poll —
    no write happens here, that writer already wrote it including its
    own ledger pipeline), or by THIS chase's own periodic broker-truth
    check (`_ch_periodic_broker_truth_check`, which just wrote the
    status itself via `apply_order_truth`). Either way, no NEW write or
    alert happens in this function — it only builds the in-memory
    result so the loop can stop cleanly before placing another order
    against an already-decided row.
    """
    if ext_status == "FILLED":
        fill_price = 0.0
        try:
            async with _c._async_session() as _s:
                row = (await _s.execute(
                    _c._sql_select(_c._AlgoOrder).where(_c._AlgoOrder.id == int(algo_order_id))
                )).scalar_one_or_none()
                if row is not None:
                    fill_price = float(row.fill_price or 0)
        except Exception:
            pass
        result.status = _c.ChaseStatus.FILLED
        result.fill_price = fill_price
        result.detail = (
            "Chase stopped — AlgoOrder row already FILLED by another "
            "writer (postback or admin reconcile raced ahead of this "
            "chase's own poll)."
        )
        emit("order_filled", {"fill_price": fill_price, "attempts": attempt,
                              "reason": "external_final_status"})
        _c.logger.info(
            "[CHASE] %s: stopping — AlgoOrder #%s already FILLED by "
            "another writer.", symbol, algo_order_id,
        )
        return result
    result.status = _c.ChaseStatus.FAILED
    result.detail = f"Chase stopped — AlgoOrder row already {ext_status} by another writer"
    emit("chase_failed", {"attempts": attempt, "reason": "external_final_status",
                          "external_status": ext_status})
    _c.logger.warning(
        "[CHASE] %s: stopping — AlgoOrder #%s already %s by another writer.",
        symbol, algo_order_id, ext_status,
    )
    return result


async def _ch_abort_stuck(
    result: "ChaseResult", account: str, current_order_id: "str | None",
    cfg: "ChaseConfig", symbol: str, transaction_type: str, quantity: int,
    cumulative_filled: int, current_order_filled: int,
    algo_order_id: "int | None", emit: _c.Callable, attempt: int,
    elapsed: float, ceiling: float, agent_id: "int | None" = None,
) -> "ChaseResult":
    """Fix #3B — abort when the chase has made NO real progress (no
    fill, no confirmed cancel-and-replace cycle) for longer than
    `_ch_stuck_ceiling_seconds(cfg)`. Reuses `_ch_final_cancel_and_confirm`
    so a resting PREVIOUS order (e.g. a run of `price<=0: continue`
    iterations never even reaches the normal cancel-and-replace step) is
    actually cancelled and verified, not just silently abandoned.

    Outcome: `CANCEL_FAILED` (ambiguous, marked for the item-8b backstop)
    when a resting order couldn't be confirmed gone; `UNFILLED` (not
    ambiguous — confirmed-gone, matches the exhaustion path's own
    convention) otherwise.
    """
    cancel_confirmed, cumulative_filled, current_order_filled, _avg = (
        await _c._ch_final_cancel_and_confirm(
            account, current_order_id, cfg, symbol, quantity,
            cumulative_filled, current_order_filled, algo_order_id,
        )
    )
    # 2026-10-23 fix (audit O2) — same late-full-fill check as
    # `_ch_exhaust_max_attempts` (see its comment for the full rationale):
    # the final cancel-confirm read above can reveal the order actually
    # reached full fill before the stuck-abort fired.
    if quantity > 0 and cumulative_filled >= quantity:
        _c.logger.info(
            f"Chase {symbol}: late full fill ({cumulative_filled}/{quantity}) "
            f"detected at stuck-abort — recording FILLED, not UNFILLED."
        )
        return _c._ch_zero_remaining_fill(
            result, symbol, transaction_type, quantity, attempt,
            current_order_id, algo_order_id, emit, _avg,
        )
    abort_msg = (
        f"Chase stuck — no fill/confirmed-cancel progress for "
        f"{elapsed:.0f}s (ceiling {ceiling:.0f}s) across {attempt} "
        f"attempts so far ({cumulative_filled}/{quantity} filled)."
    )
    _ambiguous = bool(current_order_id) and not cancel_confirmed
    if _ambiguous:
        abort_msg += (
            f" Cancel of order {current_order_id} could NOT be "
            f"confirmed; it may still be resting live at the broker."
        )
    _c.logger.error(f"Chase {symbol}: {abort_msg}")
    result.status = _c.ChaseStatus.FAILED
    result.detail = abort_msg
    emit("chase_stuck", {"attempts": attempt, "elapsed_s": elapsed, "ceiling_s": ceiling,
                        "cancel_confirmed": cancel_confirmed})
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=account, symbol=symbol, exchange=cfg.exchange,
            side=transaction_type, qty=quantity, mode="live", source="chase",
            agent_id=agent_id, error=abort_msg,
            # Fix #7 — stuck is an abandonment-class alert; never let it
            # be swallowed by dedup/market-hours suppression.
            bypass_gates=True,
        )
    except Exception:
        pass
    _outcome = "chase_cancel_failed" if _ambiguous else "chase_unfilled"
    if current_order_id or algo_order_id is not None:
        if _ambiguous and algo_order_id is not None:
            _c._ch_mark_ambiguous_abort(algo_order_id)
        try:
            await _c._emit_chase_terminal(
                current_order_id or "", _outcome,
                symbol, transaction_type, quantity,
                attempts=attempt, error=abort_msg, algo_order_id=algo_order_id,
            )
        except Exception:
            pass
    return result


async def _ch_abort_ambiguous_place_timeout(
    result: "ChaseResult", account: str, symbol: str, transaction_type: str,
    quantity: int, cfg: "ChaseConfig", algo_order_id: "int | None",
    emit: _c.Callable, attempt: int, agent_id: "int | None" = None,
) -> "ChaseResult":
    """Fix #3A-2 — a `_place_order` call that timed out (see `_run`'s
    wrap) is NOT a generic recoverable error: the underlying worker
    thread may still be running and the order may actually land, with
    its real `order_id` discarded by the timeout. Retrying via the
    normal recoverable-error path would risk a SECOND live order on top
    of a possibly-already-landed first one. Hard stop — no retry,
    always `CANCEL_FAILED` (genuinely unknowable), always marked for the
    item-8b backstop (which itself no-ops safely here since there is no
    broker_order_id to check against).
    """
    # 2026-10-23 audit fix (O11) — this message flows unmasked into
    # `send_order_failure_alert(error=abort_msg, ...)` below, which
    # (via `order_failure_messages`'s `error_short`) reaches the
    # operator-facing telegram/ntfy/email alert text verbatim —
    # `alert_utils.py` never passes `error` through
    # `mask_account_in_text`, unlike `_render_chase_cancel`'s own body,
    # which does. Mask here at the source.
    from backend.shared.helpers.utils import mask_account
    _masked_acct = mask_account(account)
    abort_msg = (
        f"Chase ABORTED — placing order (attempt {attempt}) timed out "
        f"after {_c._CH_BROKER_CALL_TIMEOUT_S}s. The broker call MAY have "
        f"landed with an order_id we never received. No retry was "
        f"attempted, to avoid risking a second live order. Manually "
        f"check {_masked_acct}'s order book for {symbol} for an untracked "
        f"fresh order."
    )
    _c.logger.critical("Chase %s: %s", symbol, abort_msg)
    result.status = _c.ChaseStatus.FAILED
    result.detail = abort_msg
    emit("chase_failed", {"attempts": attempt, "reason": "place_timeout"})
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=account, symbol=symbol, exchange=cfg.exchange,
            side=transaction_type, qty=quantity, mode="live", source="chase",
            agent_id=agent_id, error=abort_msg, bypass_gates=True,
        )
    except Exception:
        pass
    if algo_order_id is not None:
        _c._ch_mark_ambiguous_abort(algo_order_id)
        await _c._ch_clear_row_broker_id(algo_order_id)
        try:
            await _c._emit_chase_terminal(
                "", "chase_cancel_failed",
                symbol, transaction_type, quantity,
                attempts=attempt, error=abort_msg, algo_order_id=algo_order_id,
            )
        except Exception:
            pass
    return result
