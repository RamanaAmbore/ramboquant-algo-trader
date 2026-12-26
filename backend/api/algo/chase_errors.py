"""
Chase helpers: error/rejection handling, exhaustion and order-event writers.

Moved verbatim from chase.py. Every reference to a chase-module global is
resolved through the chase module (`_c`) at call time so tests that patch
`backend.api.algo.chase.<name>` keep working. Re-exported from chase.py.
"""

import backend.api.algo.chase as _c


async def _chase_abort_on_consecutive_errors(
    consecutive_errors: int,
    attempt: int,
    last_error: Exception,
    account: str,
    symbol: str,
    transaction_type: str,
    quantity: int,
    current_order_id: str | None,
    cfg: "ChaseConfig",
    result: "ChaseResult",
    emit: _c.Callable,
    algo_order_id: int | None,
    agent_id: "int | None" = None,
    cumulative_filled: int = 0,
    current_order_filled: int = 0,
) -> "ChaseResult":
    """Handle consecutive-error abort in the chase loop.

    Fires an alert, cancels the live order (best-effort, with full
    confirm-read retries), writes the terminal status, and returns the
    mutated result ready for `return`. Only called when
    `consecutive_errors >= _MAX_CHASE_ERRORS`.

    2026-10-23 chase robustness: the client-side errors that triggered
    this abort may themselves have corrupted our view of what actually
    happened broker-side on recent attempts — repeated network/SDK
    errors mean we can't fully trust even a clean-looking cancel read.
    So this ALWAYS writes `CANCEL_FAILED` (not `REJECTED`), regardless of
    whether `_ch_final_cancel_and_confirm` reports the cancel as
    confirmed or not — "consecutive client-side errors" is itself the
    ambiguity, not just whether the final cancel landed. Terminal write
    is now `await`ed (not fire-and-forget) and the row is marked for the
    item-8b one-shot backstop reconcile. The "write some marker" gap is
    also fixed here: the terminal write now fires whenever EITHER
    `current_order_id` OR `algo_order_id` is available (previously it
    required `current_order_id` truthy, silently leaving the row at
    OPEN with no trace whenever all 3 consecutive errors happened before
    any order was ever successfully placed this chase cycle).
    """
    cancel_confirmed, cumulative_filled, current_order_filled, _avg = (
        await _c._ch_final_cancel_and_confirm(
            account, current_order_id, cfg, symbol, quantity,
            cumulative_filled, current_order_filled, algo_order_id,
        )
    )
    abort_msg = (
        f"Chase abandoned after {consecutive_errors} consecutive errors "
        f"({attempt} total attempts, {cumulative_filled}/{quantity} filled) "
        f"— last error: {last_error}"
    )
    if current_order_id and not cancel_confirmed:
        abort_msg += (
            f" — cancel of order {current_order_id} could NOT be confirmed; "
            f"it may still be resting live at the broker."
        )
    _c.logger.error(f"Chase {symbol}: {abort_msg}")
    result.status = _c.ChaseStatus.FAILED
    result.detail = abort_msg
    emit("chase_failed", {"attempts": attempt, "error": str(last_error),
                          "reason": "consecutive_errors",
                          "cancel_confirmed": cancel_confirmed})
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=account, symbol=symbol,
            exchange=cfg.exchange, side=transaction_type,
            qty=quantity, mode="live", source="chase",
            agent_id=agent_id,
            error=abort_msg,
            # 2026-10-23 fix #7 — an abandonment alert must never be
            # swallowed by the 10-minute dedup window or the
            # market-closed suppression; reconciliation matters
            # regardless of market hours, and a second genuinely-new
            # abandonment must not be swallowed by the first one's dedup.
            bypass_gates=True,
        )
    except Exception:
        pass
    if current_order_id or algo_order_id is not None:
        if algo_order_id is not None:
            _c._ch_mark_ambiguous_abort(algo_order_id)
        try:
            await _c._emit_chase_terminal(
                current_order_id or "", "chase_cancel_failed",
                symbol, transaction_type, quantity,
                attempts=attempt, error=abort_msg,
                algo_order_id=algo_order_id,
            )
        except Exception:
            pass
    return result


# ── chase_order inner-loop helpers (extracted to reduce CC) ─────────────


async def _ch_hold_on_repeated_rejection(
    result: "ChaseResult",
    account: str, symbol: str, transaction_type: str, quantity: int,
    current_order_id: "str | None",
    cfg: "ChaseConfig",
    algo_order_id: "int | None",
    emit: _c.Callable,
    agent_id: "int | None" = None,
) -> "ChaseResult":
    """Operator instruction (2026-10): a SECOND consecutive price-shaped
    REJECTED outcome for the SAME chase must stop auto-retrying and hand
    the row to the operator instead of placing a third attempt.

    Reuses the EXISTING held-order mechanism verbatim — `AlgoOrder.status
    == "HELD"` + `hold_json` (`order_hold.py`), the same fields
    `order_hold_gate.py:record_held_order` already writes for expiry-
    close holds, surfaced today by `GET /api/orders/held` and released
    via `POST /api/orders/held/{id}/release` — no new status, column, or
    UI surface. Category `AGENT_ORDER` (defined in `order_hold.py`,
    unused until now) tags the reason without touching the
    `EXPIRY_CLOSE`/`TEMPLATE_EXIT` release-path semantics.

    Fires the same `send_order_failure_alert` convention every other
    chase abort path in this module uses, writes a `held` timeline
    event, and pops `_CH_PRE_FILL_NET_QTY` so this chase's pre-fill
    snapshot never leaks (mirrors every other terminal path).

    P1 fix (2026-10): stamps the ORIGINAL chase's aggressiveness level
    (`cfg.level`, set by `orders_helpers._live_chase_config`) into
    `hold_json["price_policy"]` as `f"CHASE_{level.upper()}"` — the same
    field `record_held_order` already uses for expiry-close holds
    (default `"CHASE_MED"`). Without this, `order_release.py` had no way
    to know the row was originally chased at HIGH/LOW and silently
    resumed every release at a hardcoded MED tuple.

    2026-10-23 chase robustness (item 5, deviation from the literal plan
    text) — the alert text below is conditional on `algo_order_id`: when
    `None`, it does NOT promise an `/orders/held` entry that will never
    exist.

    2026-11-29 correction (audit finding D2): the paragraph this replaces
    claimed `expiry.py`'s direct (non-held) expiry-close chase call site
    had NO AlgoOrder row to pass as `algo_order_id`, and that pre-
    persisting one just for this "would make `recover_live_chases()`
    start resuming expiry-close chases on restart — a materially bigger
    change ... and not requested." That was true at the time, but was
    also the exact bug D2 fixes: without a row, `_exp_leg_in_flight_
    this_session()` (expiry.py's own double-close guard) could never see
    an in-progress direct-chase, letting a re-fire ~30 minutes later
    place a second close. `expiry.py:_prepare_direct_chase()` now
    persists a real row before every direct-chase `chase_order()` call,
    mirroring `actions_live._chase_build_tasks`'s own pattern — so this
    chase now DOES resume on restart via `recover_live_chases()`, the
    SAME way every other live chase already does. The `algo_order_id is
    None` branch below is kept as a defensive fallback for any future
    caller that omits it, not because expiry-close chases still do.
    """
    from backend.api.algo.order_hold import HoldCategory, hold_record

    _level = getattr(cfg, "level", None)
    price_policy = (
        f"CHASE_{_level.upper()}" if _level in ("low", "med", "high") else "CHASE_MED"
    )

    reason = (
        "repeated price rejection — two consecutive price-shaped REJECTED "
        "outcomes while chasing; held for operator review"
    )
    result.status = _c.ChaseStatus.HELD
    result.order_id = current_order_id or ""
    result.detail = reason
    emit("chase_held", {"reason": reason, "order_id": current_order_id})
    _c.logger.warning(
        "Chase %s: held after two consecutive price-shaped REJECTED "
        "outcomes — awaiting operator review (no further auto-retry).",
        symbol,
    )

    if algo_order_id is not None:
        _c._CH_PRE_FILL_NET_QTY.pop(algo_order_id, None)
        try:
            from backend.api.models import ALGO_ORDER_FINAL_STATUSES
            async with _c._async_session() as _s:
                row = (await _s.execute(
                    _c._sql_select(_c._AlgoOrder).where(_c._AlgoOrder.id == int(algo_order_id))
                    .with_for_update()
                )).scalar_one_or_none()
                if row is not None and row.status not in ALGO_ORDER_FINAL_STATUSES:
                    held_at = _c.datetime.now(_c.timezone.utc)
                    # R3 audit fix (2026-11-29): resolve a bounded
                    # auto_release_at for this secondary hold ONLY when
                    # the caller explicitly opted in via `cfg.rejection_
                    # hold_policy`/`cfg.rejection_hold_close_time_utc`
                    # (expiry.py's direct-chase branch, or order_release.
                    # py's EXPIRY_CLOSE-hold resumed chase). Every other
                    # chase leaves both `None`, so `_resolve_hold_auto_
                    # release_at` short-circuits on `if not policy` and
                    # this resolves to `None` — the exact prior
                    # behaviour (waits for a human indefinitely).
                    auto_release_at = None
                    _rej_policy = getattr(cfg, "rejection_hold_policy", None)
                    if _rej_policy:
                        from backend.api.algo.order_hold import _resolve_hold_auto_release_at
                        auto_release_at = _resolve_hold_auto_release_at(
                            _rej_policy, held_at,
                            getattr(cfg, "rejection_hold_close_time_utc", None),
                            held_at, default_chase_tier="high",
                        )
                    row.status = "HELD"
                    row.hold_json = hold_record(
                        HoldCategory.AGENT_ORDER, reason, price_policy, None, held_at,
                        auto_release_at=auto_release_at,
                    )
                    row.detail = (row.detail or "")[:200] + f" · {reason}"
                    await _s.commit()
        except Exception as _e:
            _c.logger.warning(f"[CHASE] hold-on-repeated-rejection DB write failed: {_e}")
        try:
            await _c._ch_write_order_event(
                algo_order_id, "held", reason, {"order_id": current_order_id},
            )
        except Exception:
            pass

    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        if algo_order_id is not None:
            _hold_msg = (
                f"{reason}. No further auto-retry will be attempted — "
                f"review and release via /orders/held."
            )
        else:
            # No AlgoOrder row exists for this chase (e.g. expiry-close)
            # — don't promise an operator-review row that will never
            # appear there.
            _hold_msg = (
                f"{reason}. No further auto-retry will be attempted. "
                f"No order row exists for this symbol/account to release "
                f"via /orders/held — manually re-trigger the expiry-close "
                f"scan (or equivalent) if this position still needs closing."
            )
        send_order_failure_alert(
            account=account, symbol=symbol, exchange=cfg.exchange,
            side=transaction_type, qty=quantity, mode="live", source="chase",
            agent_id=agent_id,
            error=_hold_msg,
            # HELD is action-required by definition (fix #7).
            bypass_gates=True,
        )
    except Exception:
        pass
    return result


async def _ch_handle_poll_signal(
    signal: "str | None",
    current_order_id: "str | None",
    cfg: "ChaseConfig",
    symbol: str,
    *,
    consecutive_price_rejections: int = 0,
    account: str = "",
    transaction_type: str = "",
    quantity: int = 0,
    algo_order_id: "int | None" = None,
    result: "ChaseResult | None" = None,
    emit: "Callable | None" = None,
    agent_id: "int | None" = None,
) -> "tuple[bool, str | None, int]":
    """Interpret the poll signal, apply the cancelled/rejected-continue
    backoff, and track consecutive price-shaped rejections.

    Operator instruction (2026-10): a repeated price-shaped REJECTED
    (signal == 'rejected_continue' while `consecutive_price_rejections`
    is already >= 1 — i.e. this is the SECOND one in a row) stops
    auto-retry and transitions the row to HELD instead of placing a
    third attempt (see `_ch_hold_on_repeated_rejection`). A broker/
    external cancel (`cancelled_continue`) or any other non-reject
    signal resets the counter — only BACK-TO-BACK price rejections
    count as "consecutive".

    Returns (done, new_current_order_id, new_consecutive_price_rejections).
    done=True means the caller should immediately return `result`
    (terminal outcome — `result` has already been mutated by this call
    when the hold path fired).
    """
    if signal in ("filled", "killed", "rejected"):
        return True, current_order_id, 0
    if signal == "rejected_continue":
        if consecutive_price_rejections >= 1 and result is not None:
            await _c._ch_hold_on_repeated_rejection(
                result, account, symbol, transaction_type, quantity,
                current_order_id, cfg, algo_order_id, emit or (lambda *a, **k: None),
                agent_id=agent_id,
            )
            return True, current_order_id, 0
        backoff = cfg.rejection_backoff_seconds or cfg.interval_seconds
        _c.logger.info(f"Chase {symbol}: backing off {backoff}s before next place_order")
        await _c.asyncio.sleep(backoff)
        return False, None, consecutive_price_rejections + 1
    if signal == "cancelled_continue":
        backoff = cfg.rejection_backoff_seconds or cfg.interval_seconds
        _c.logger.info(f"Chase {symbol}: backing off {backoff}s before next place_order")
        await _c.asyncio.sleep(backoff)
        return False, None, 0   # reset current_order_id; not a rejection chain
    return False, current_order_id, 0


async def _ch_handle_attempt_error(
    exc: Exception,
    consecutive_errors: int,
    attempt: int,
    symbol: str,
    account: str,
    transaction_type: str,
    quantity: int,
    current_order_id: "str | None",
    cfg: "ChaseConfig",
    result: "ChaseResult",
    emit: _c.Callable,
    algo_order_id: "int | None",
    agent_id: "int | None" = None,
    cumulative_filled: int = 0,
    current_order_filled: int = 0,
) -> "tuple[ChaseResult | None, int]":
    """Handle a broker exception in the chase loop.

    Classifies `exc` as recoverable or not (see `_ch_is_recoverable_error`)
    before deciding whether to retry. Non-recoverable errors (bad input,
    unsupported capability, invalid session) terminate the chase
    immediately — retrying them would just resend the same doomed
    request. Recoverable errors (network blips, rate limits, anything
    untyped) count toward `_MAX_CHASE_ERRORS` and retry with a fresh
    depth-derived price on the next loop iteration.

    Returns (abort_result, new_consecutive_errors).
    abort_result is non-None when the caller should immediately return it.
    """
    if not _c._ch_is_recoverable_error(exc):
        _reason = (
            "auth_invalid" if isinstance(exc, _c._BrokerAuthError) else
            "capability_unsupported" if isinstance(exc, _c._BrokerCapabilityError) else
            "input_rejected"
        )
        # 2026-10-23 fix #4b — broker fate here IS known (the broker
        # explicitly refused the request, or the session/capability is
        # invalid — nothing was ever accepted), so this stays
        # "chase_failed" -> REJECTED. But a still-live PREVIOUS order
        # (already cancel-confirmed earlier this iteration in the
        # common case) may be the one this exception is actually about
        # in a rarer case — attempt a best-effort cancel of it before
        # alerting, so the alert can state accurately whether anything
        # was left resting.
        _cancel_attempted = False
        _cancel_failed = False
        if current_order_id:
            _cancel_attempted = True
            try:
                await _c._run(_c._cancel_order, account, current_order_id, cfg.variety, cfg.exchange)
            except Exception:
                _cancel_failed = True
        abort_msg = f"Order rejected by broker ({_reason}): {exc}"
        if _cancel_attempted:
            abort_msg += (
                f" — cancel of order {current_order_id} "
                + ("FAILED; it may still be resting live." if _cancel_failed
                   else "succeeded.")
            )
        _c.logger.error(
            f"Chase {symbol}: non-recoverable {type(exc).__name__} — "
            f"terminating immediately. {exc}"
        )
        from backend.api.algo.expiry_funds_rejection import escalate_funds_rejection  # #120
        escalate_funds_rejection(cfg, account, symbol, transaction_type, quantity, str(exc))
        result.status = _c.ChaseStatus.FAILED
        result.detail = abort_msg
        emit("chase_failed", {"attempts": attempt, "error": str(exc), "reason": _reason})
        try:
            from backend.shared.helpers.alert_utils import send_order_failure_alert
            send_order_failure_alert(
                account=account, symbol=symbol, exchange=cfg.exchange,
                side=transaction_type, qty=quantity, mode="live", source="chase",
                agent_id=agent_id,
                error=abort_msg,
            )
        except Exception:
            pass
        # 2026-10-23 fix #2 — "write some marker" gap: fire the terminal
        # write whenever EITHER current_order_id OR algo_order_id is
        # available, not only when current_order_id is truthy. A
        # non-recoverable exception on attempt 1 (before any order was
        # ever placed) used to leave the row at OPEN with no trace.
        if current_order_id or algo_order_id is not None:
            # A failed cancel leaves broker fate unknown (#56 G2): never a
            # final REJECTED then, CANCEL_FAILED plus the backstop marker.
            _outcome = "chase_cancel_failed" if _cancel_failed else "chase_failed"
            if _cancel_failed:
                _c._ch_mark_ambiguous_abort(algo_order_id)
            try:
                await _c._emit_chase_terminal(
                    current_order_id or "", _outcome,
                    symbol, transaction_type, quantity,
                    attempts=attempt, error=abort_msg, algo_order_id=algo_order_id,
                )
            except Exception:
                pass
        return result, consecutive_errors

    consecutive_errors += 1
    # 2026-10-23 audit fix (O9) — this is a routine, auto-retried
    # recoverable error (network blip, rate limit, etc.), not a real
    # failure: the loop reprices and retries on the very next
    # iteration, and nothing here fires an operator alert of its own.
    # Logging it at ERROR made EVERY such retry match ERROR_AGENT's
    # blanket catch-all condition (`tag="error"` is auto-assigned to
    # any ERROR-or-above record by log_store.py, regardless of logger
    # name), firing a full telegram+ntfy alert for completely normal
    # repricing — a single low-tier chase could generate dozens of
    # these. Only genuine escalation (`_chase_abort_on_consecutive_errors`,
    # once `_MAX_CHASE_ERRORS` is reached) is actually action-required
    # and alerts explicitly. Downgraded to WARNING so it stays visible
    # in logs without false urgency.
    _c.logger.warning(
        f"Chase {symbol}: attempt {attempt} recoverable error "
        f"({consecutive_errors}/{_c._MAX_CHASE_ERRORS} consecutive): {exc}"
    )
    emit("error", {"attempt": attempt, "error": str(exc)})
    if consecutive_errors >= _c._MAX_CHASE_ERRORS:
        abort = await _c._chase_abort_on_consecutive_errors(
            consecutive_errors, attempt, exc,
            account, symbol, transaction_type, quantity,
            current_order_id, cfg, result, emit, algo_order_id,
            agent_id=agent_id,
            cumulative_filled=cumulative_filled,
            current_order_filled=current_order_filled,
        )
        return abort, consecutive_errors
    # Rate-limit responses get a longer cool-off than a normal re-quote
    # interval so a burst of retries doesn't just re-trip the same
    # broker-side cooldown (mirrors registry.py's connection-layer
    # convention for the same situation).
    _backoff = max(cfg.interval_seconds, _c._CH_RATE_LIMIT_BACKOFF_SECONDS) \
        if isinstance(exc, _c._BrokerRateLimitError) else cfg.interval_seconds
    await _c.asyncio.sleep(_backoff)
    return None, consecutive_errors


async def _ch_exhaust_max_attempts(
    result: "ChaseResult",
    current_order_id: "str | None",
    cfg: "ChaseConfig",
    account: str, symbol: str, transaction_type: str,
    quantity: int, algo_order_id: "int | None", emit: _c.Callable,
    agent_id: "int | None" = None,
    cumulative_filled: int = 0,
    current_order_filled: int = 0,
) -> "ChaseResult":
    """Handle max-attempts exhaustion: cancel live order, set FAILED/UNFILLED, schedule terminal.

    2026-09 council audit fix (risk lens) — this path previously fired
    NO operator-visible alert at all (only a log line + an internal
    panel `emit`), unlike its sibling `_chase_abort_on_consecutive_errors`
    which does call `send_order_failure_alert`. A chase exhausting its
    max attempts is exactly as actionable as a consecutive-error abort —
    the operator needs to know a chase gave up AND whether the final
    cancel attempt (also best-effort/swallowed here) may have left an
    order resting live with nothing watching it anymore.

    2026-10-23 chase robustness (fix #4) — the bare best-effort cancel is
    replaced with `_ch_final_cancel_and_confirm` (the same multi-read
    confirm loop the normal per-attempt cancel-and-replace uses), so the
    exhaustion alert can report the REAL cumulative filled quantity
    instead of always claiming "(no fill)", and so the final
    `AlgoOrder.filled_quantity`-adjacent bookkeeping reflects reality.
    """
    cancel_confirmed, cumulative_filled, current_order_filled, _avg = (
        await _c._ch_final_cancel_and_confirm(
            account, current_order_id, cfg, symbol, quantity,
            cumulative_filled, current_order_filled, algo_order_id,
        )
    )
    # 2026-10-23 fix (audit O2) — the final cancel-confirm read above can
    # reveal the order actually reached full fill in the race window
    # before exhaustion fired. The in-loop path
    # (`_ch_cancel_and_capture` -> `_ch_zero_remaining_fill`) already
    # applies this exact check; apply it here too so a late full fill is
    # recorded as FILLED (firing template-attach/auto-TP), not
    # UNFILLED — critical for Dhan/Groww, which lack reliable postback
    # self-healing.
    if quantity > 0 and cumulative_filled >= quantity:
        _c.logger.info(
            f"Chase {symbol}: late full fill ({cumulative_filled}/{quantity}) "
            f"detected at max-attempts exhaustion — recording FILLED, not UNFILLED."
        )
        return _c._ch_zero_remaining_fill(
            result, symbol, transaction_type, quantity, cfg.max_attempts,
            current_order_id, algo_order_id, emit, _avg,
        )
    _cancel_failed = bool(current_order_id) and not cancel_confirmed
    if _cancel_failed:
        _c.logger.warning(
            "Chase %s: final cancel of order %s could not be confirmed at "
            "max-attempts exhaustion — order may still be resting live.",
            symbol, current_order_id,
        )
    result.status = _c.ChaseStatus.FAILED
    result.detail = f"Failed after {cfg.max_attempts} attempts ({cumulative_filled}/{quantity} filled)"
    if _cancel_failed:
        result.detail += (
            f" — final cancel of order {current_order_id} may have failed; "
            f"it could still be resting live."
        )
    emit("chase_failed", {"attempts": cfg.max_attempts, "cancel_failed": _cancel_failed,
                          "cumulative_filled": cumulative_filled})
    # 2026-10-23 audit fix (O9) — `send_order_failure_alert` below already
    # fires this abort's own operator alert. Without `self_alerted=True`,
    # this ERROR-level log line ALSO matches ERROR_AGENT's blanket
    # catch-all condition (any ERROR-or-above record, regardless of
    # logger/tag — see log_store.py:tags_for), double-alerting the same
    # exhaustion event. See event_agents.py:_error_agent_self_alerted.
    _c.logger.error(
        f"Chase {symbol}: FAILED after {cfg.max_attempts} attempts "
        f"({cumulative_filled}/{quantity} filled)",
        extra={"self_alerted": True},
    )
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        _msg = (
            f"Chase failed after {cfg.max_attempts} attempts "
            f"({cumulative_filled}/{quantity} filled)"
        )
        if _cancel_failed:
            _msg += (
                f" — final cancel of order {current_order_id} may ALSO have "
                f"failed; manually verify the broker's order book."
            )
        send_order_failure_alert(
            account=account, symbol=symbol,
            exchange=cfg.exchange, side=transaction_type,
            qty=quantity, mode="live", source="chase",
            agent_id=agent_id,
            error=_msg,
            # 2026-10-23 fix #7 — exhaustion is an abandonment-class
            # alert; never let it be swallowed by dedup/market-hours gate.
            bypass_gates=True,
        )
    except Exception as _alert_exc:
        _c.logger.warning(f"Chase {symbol}: max-attempts alert failed: {_alert_exc}")
    # Sprint 1b-i — chase_exhausted timeline event. Independent of the
    # `result.order_id` gate below (which only governs the terminal
    # chase_unfilled AlgoOrder-status transition) — exhaustion itself is
    # always worth recording on the row when one exists.
    await _c._ch_write_order_event(
        algo_order_id, "chase_exhausted",
        f"Chase exhausted after {cfg.max_attempts} attempts "
        f"(cancel_failed={_cancel_failed})",
        {"max_attempts": cfg.max_attempts, "cancel_failed": _cancel_failed},
    )
    # 2026-10-23 fix #2 — "write some marker" gap: fire even when
    # `result.order_id` was never set (e.g. every attempt hit the
    # `price <= 0: continue` branch without ever successfully placing an
    # order) as long as there's an AlgoOrder row to mark. Previously this
    # left such a row at OPEN forever, silently resurrectable by
    # `recover_live_chases()` on the next service restart.
    if result.order_id or algo_order_id is not None:
        # An unconfirmed final cancel is not UNFILLED (#56 G2): the order may
        # still be resting or filling, so CANCEL_FAILED plus the backstop.
        _outcome = "chase_cancel_failed" if _cancel_failed else "chase_unfilled"
        if _cancel_failed:
            _c._ch_mark_ambiguous_abort(algo_order_id)
        try:
            await _c._emit_chase_terminal(
                result.order_id or "", _outcome,
                symbol, transaction_type, quantity,
                attempts=cfg.max_attempts, algo_order_id=algo_order_id,
            )
        except Exception:
            pass
    return result


async def _ch_abort_on_sync_race(
    result: "ChaseResult",
    account: str,
    current_order_id: "str | None",
    cfg: "ChaseConfig",
    algo_order_id: "int | None",
    symbol: str,
    transaction_type: str,
    quantity: int,
    emit: _c.Callable,
) -> "ChaseResult":
    """Abort path for `_sync_algo_order_id`'s final-status race (2026-10
    audit fix). Mirrors `_ch_exhaust_max_attempts`'s cancel-then-FAILED
    shape: the order just placed can no longer be tracked by its
    AlgoOrder row (already finalized by a racing postback), so attempt a
    best-effort cancel of it before reporting FAILED — leaving it
    resting live would let it still fill with nothing watching it.
    `_sync_algo_order_id` has already logged CRITICAL and fired the
    operator alert naming the untracked order; this only adds the
    cancel attempt and the chase-loop-level result/emit/terminal.

    Also schedules the SAME `_ch_write_order_event` + `_emit_chase_terminal`
    fire-and-forget pair every other abort path in this module fires
    (`_ch_exhaust_max_attempts`, `_chase_abort_on_consecutive_errors`).
    Without this, `_CH_PRE_FILL_NET_QTY[algo_order_id]` (seeded at
    `chase_order()` entry) is never popped — a leaked entry — and
    `record_chase_terminal` never sees this chase end. The terminal
    write itself will hit `_chase_terminal_update_db`'s own final-status
    guard (the row is already REJECTED/FILLED) and correctly no-op the
    status mutation while still running the pre-fill-qty pop + agent
    bookkeeping that don't depend on the status write succeeding.
    """
    _cancel_failed = False
    if current_order_id:
        try:
            await _c._run(_c._cancel_order, account, current_order_id, cfg.variety, cfg.exchange)
        except Exception as _cancel_exc:
            _cancel_failed = True
            _c.logger.warning(
                "Chase %s: best-effort cancel of untracked order %s failed "
                "after final-status race: %s — order may still be resting live.",
                symbol, current_order_id, _cancel_exc,
            )
    result.status = _c.ChaseStatus.FAILED
    result.detail = (
        f"AlgoOrder #{algo_order_id} finalized mid-chase (racing postback) — "
        f"order {current_order_id} is untracked; aborting without further retries."
    )
    if _cancel_failed:
        result.detail += (
            f" Best-effort cancel of {current_order_id} may have ALSO failed; "
            f"manually verify the broker's order book."
        )
    emit("chase_failed", {
        "reason": "final_status_race",
        "order_id": current_order_id,
        "cancel_failed": _cancel_failed,
    })
    await _c._ch_write_order_event(
        algo_order_id, "error", result.detail,
        {"reason": "final_status_race", "order_id": current_order_id,
         "cancel_failed": _cancel_failed},
    )
    if current_order_id:
        import asyncio as _asyncio
        _c.spawn_retained(_c._emit_chase_terminal(
            current_order_id, "chase_failed",
            symbol, transaction_type, quantity,
            attempts=result.attempts, error=result.detail,
            algo_order_id=algo_order_id,
        ))
    return result


def _ch_make_emit(
    on_event: "Callable | None",
    account: str, symbol: str, transaction_type: str, quantity: int,
) -> _c.Callable:
    """Return a fire-and-forget event emitter bound to the current chase context."""
    def emit(event_type: str, detail: dict = None) -> None:
        if on_event:
            try:
                on_event(event_type, {
                    "account": account, "symbol": symbol,
                    "transaction_type": transaction_type,
                    "quantity": quantity, **(detail or {}),
                })
            except Exception:
                pass
    return emit


# ── Sprint 1b-i: per-order timeline events (algo_order_events) ─────────
#
# `algo_order_id` is Optional throughout chase.py (legacy callers and
# some recovery paths never set it) — every write here is guarded so a
# None id never reaches `write_event` (which would otherwise become
# exactly the kind of poison row the event_queue per-row fallback exists
# to handle). Mirrors paper.py's `_paper_write_terminal_event` pattern.


async def _ch_write_order_event(
    algo_order_id: "int | None", kind: str, message: str,
    payload: dict | None = None,
) -> None:
    """Write one algo_order_events row for a chase lifecycle event.

    No-op when there's no AlgoOrder row to attach the event to.
    """
    if algo_order_id is None:
        return
    from backend.api.algo.order_events import write_event
    await write_event(algo_order_id, kind, message, payload)


async def _ch_write_chase_modify_event(
    algo_order_id: "int | None", attempt: int, transaction_type: str,
    remaining_qty: int, price: float, current_order_id: "str | None",
) -> None:
    """Write a chase_modify event for a cancel-and-replace attempt.

    Attempt 1 is the initial placement, not a replace of a prior resting
    order, so it's skipped — only attempt 2+ represents an actual
    cancel-and-replace.
    """
    if attempt <= 1:
        return
    await _c._ch_write_order_event(
        algo_order_id, "chase_modify",
        f"Chase attempt {attempt}: {transaction_type} {remaining_qty} @ {price}",
        {"order_id": current_order_id, "price": price, "attempt": attempt,
         "remaining_qty": remaining_qty},
    )


async def _ch_write_cancel_confirmed_event(
    algo_order_id: "int | None", current_order_id: "str | None",
    attempt: int, remaining_qty: int,
) -> None:
    """Write chase_cancel_confirmed once a cancel-and-replace's cancel is
    confirmed gone at the broker, just before the caller places the
    replacement order.
    """
    await _c._ch_write_order_event(
        algo_order_id, "chase_cancel_confirmed",
        f"Cancel confirmed for order {current_order_id} before replace "
        f"(attempt {attempt})",
        {"order_id": current_order_id, "attempt": attempt,
         "remaining_qty": remaining_qty},
    )


async def _ch_cancel_previous(
    account: str, current_order_id: "str | None",
    cfg: "ChaseConfig", symbol: str, attempt: int, emit: _c.Callable,
) -> None:
    """Cancel the previous broker order (best-effort, never raises)."""
    if not current_order_id:
        return
    try:
        await _c._run(_c._cancel_order, account, current_order_id, cfg.variety, cfg.exchange)
        emit("order_cancelled", {"order_id": current_order_id, "attempt": attempt})
    except Exception as e:
        _c.logger.warning(f"Chase {symbol}: cancel failed: {e}")
