"""order_tasks: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
from datetime import datetime, timedelta, timezone
from backend.api.database import async_session
from backend.brokers.priority import safety_priority
from backend.shared.helpers.settings import get_int
from backend.shared.helpers import settings_live
from backend.api.background_tasks._common import logger


async def _task_open_order_watchdog() -> None:
    """Reconcile stale OPEN live orders that were never chased.

    This is a safety-net backstop, not the primary fill-detection path
    (that's event-driven via postback + `_subscribe_filled_pairs`), so it
    defaults to the canonical SLOW cadence (`polling.slow_ms`, settings.py —
    60s by default, was a hardcoded 300s). `orders.open_order_watchdog_seconds`
    still overrides per-deploy if this task specifically needs a cadence
    different from the rest of SLOW.

    Cutoff: orders created more than 5 minutes ago.

    2026-10-23 (order-poll consolidation) — migrated off its own
    `_rco_reconcile_account`/`_rco_reconcile_one_row` logic (which
    unconditionally guessed UNFILLED on a missing/empty broker
    response — a real correctness hazard this migration removes) onto
    `backend/api/algo/order_poll.py:reconcile_row_and_followup`, the
    same canonical single-order-view accessor every other reconcile
    caller now shares. A row whose broker response is unavailable is
    simply left alone this cycle and retried next time — "unavailable,
    don't guess," never a guessed terminal status. FILLED rows still
    fire template-attach + ws-resubscribe (now via the shared
    wrapper's own post-processing); this path also now writes the FIFO
    ledger (via `apply_order_truth`) and fires the `order_correction`
    alert on a real correction, neither of which this watchdog did
    before.

    Known accepted consequence (reported, not newly invented): because
    the bulk broker order-book snapshot this accessor reads
    (`broker.orders()`) is day-scoped, a genuinely abandoned OPEN row
    from a PRIOR trading day that's no longer in today's snapshot will
    now sit as OPEN forever instead of eventually being flipped to
    UNFILLED — a UI/DB-noise cost, not a money-safety one:
    `recover_live_chases()` (this module) independently re-verifies
    via `chase.py`'s own per-order `_order_status` (Kite's targeted
    `order_history(order_id)`, not the day-scoped bulk list) before
    ever resuming a chase, and skips the restart outright
    ("skipping restart this cycle") whenever that targeted lookup
    can't confirm a live state — so an ancient, truly-gone order is
    never resurrected into placing a new real order.

    Failure shape: best-effort. Any single iteration error is logged at
    WARNING and retried next cycle.
    """
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.algo.order_poll import reconcile_row_and_followup
    from backend.api.routes.orders_helpers import _broker_order_snapshot
    from sqlalchemy import select as _sel

    seen = settings_live.started("bg-open-order-watchdog")
    _slow_default_s = get_int("polling.slow_ms", 60000) // 1000
    interval = max(60, get_int("orders.open_order_watchdog_seconds", _slow_default_s))
    while True:
        await settings_live.idle("bg-open-order-watchdog", interval, seen)
        try:
            cutoff = datetime.now(timezone.utc) - timedelta(minutes=5)
            async with async_session() as sess:
                result = await sess.execute(
                    _sel(AlgoOrder).where(
                        AlgoOrder.status == "OPEN",
                        AlgoOrder.mode == "live",
                        AlgoOrder.created_at < cutoff,
                    )
                )
                rows = result.scalars().all()
            if not rows:
                continue
            broker_status_by_id = await _broker_order_snapshot()
            for r in rows:
                await reconcile_row_and_followup(
                    r, broker_status_by_id, source="open-order-watchdog",
                )
        except Exception as exc:
            logger.warning("open_order_watchdog error: %s", exc)


async def _task_order_poll() -> None:
    """Thin `on_startup` wrapper — the real loop lives in
    `backend/api/algo/order_poll.py:_task_order_poll` (same lazy-import-
    the-real-work convention as `_task_market_lifecycle` above)."""
    from backend.api.algo.order_poll import _task_order_poll as _real_task_order_poll
    await _real_task_order_poll()


# Categories whose HELD rows this sweep may auto-release. 2026-11-23
# fix (Part C): widened from a hardcoded "agent_close" literal to cover
# "expiry_close" too — both fall through `order_release.get_release_
# handler()` to the same `_DEFAULT_RELEASE_HANDLER` (`release_held_
# order`), the correct shape for "close an existing position that was
# never attempted at the broker" (see `order_release.py`'s own module
# docstring for the registration contract any THIRD future category
# must follow). Plain string literals (not `HoldCategory.*.value`) —
# this file keeps its imports lazy/function-local throughout, and
# these two values are the exact, stable strings `order_hold.
# HoldCategory.AGENT_CLOSE`/`.EXPIRY_CLOSE` already serialise via
# `hold_record()`/`parse_hold_record()`.
#
# "agent_order" added (R3 audit fix, 2026-11-29): chase's own repeated-
# rejection secondary hold (`chase.py:_ch_hold_on_repeated_rejection`,
# registered to `release_repeated_rejection_hold` in `order_release.py`)
# previously had NO auto-release path at all — it sat forever until an
# operator clicked Release, even for an expiry-close chase with a real
# bounded deadline staged in its own `hold_json["auto_release_at"]`
# (`ChaseConfig.rejection_hold_policy`, set ONLY by `expiry.py`'s
# direct-chase branch and `order_release.py`'s EXPIRY_CLOSE-hold release
# path — see those sites' own comments). This does NOT retroactively
# make every `agent_order` hold auto-releasable: the existing `if not
# raw_deadline: continue` check a few lines below in this same sweep
# already refuses any row whose `hold_json` carries no
# `auto_release_at` at all — which is every `agent_order` hold OUTSIDE
# the two opt-in call sites above (manual chase, basket chase, a
# loss-agent's own chase, etc.), completely unaffected by this addition.
_AUTO_RELEASE_CATEGORIES = {"agent_close", "expiry_close", "agent_order"}


# In-process dedup for the failure alert below — keyed by AlgoOrder.id.
# One alert per row for the LIFETIME of the row (ids are never reused),
# not one per failed sweep tick, so a row stuck for hours doesn't page
# the operator every 30s. Resets on process restart — acceptable, same
# tradeoff as the pre-existing `_blocked_alert_sent` one-shot pattern
# elsewhere in this codebase.
_AUTO_RELEASE_FAILED_ALERTED: set[int] = set()


async def _agent_close_auto_release_sweep_once(now: "datetime | None" = None) -> int:
    """One iteration of the agent-close/expiry-close auto-release scan,
    extracted from `_task_agent_close_auto_release`'s infinite loop body
    so it is independently callable/testable with an injected `now`
    (same `_run_nav_compute_once` convention used
    elsewhere in this file). Returns the number of rows released.

    See `_task_agent_close_auto_release`'s own docstring for the full
    design: the snapshotted-`auto_release_at` convention, the dispatch-
    through-`get_release_handler` reuse (no new release logic, no new
    lock), and the deliberate `agent.status != 'inactive'` kill switch.
    """
    from datetime import datetime as _dt, timezone as _tz
    from sqlalchemy import select as _sel
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder, Agent
    from backend.api.algo.order_hold import parse_hold_record
    from backend.api.algo.order_release import get_release_handler

    # 2026-11-24 fix (audit finding #13): a SQL-level category
    # pre-filter alongside the existing `LIMIT 500`, and an `ORDER BY`
    # so the oldest-staged rows are processed first. Without this, a
    # flood of `AGENT_ORDER` HELD rows (chase's own repeated-rejection
    # hold, most of which carry no `auto_release_at` at all — see
    # `_AUTO_RELEASE_CATEGORIES`'s own comment) could crowd out
    # genuinely due `AGENT_CLOSE`/`EXPIRY_CLOSE` rows within the
    # 500-row window; the Python-level category AND `auto_release_at`-
    # presence checks below still run too (defense in depth — this is
    # a substring match on `hold_record()`'s own `json.dumps(...,
    # sort_keys=True)` output, not a guaranteed-exact parse). R3 audit
    # fix (2026-11-29) added the `agent_order` clause — without it, an
    # `agent_order` row that DOES carry a real `auto_release_at` (the
    # two opt-in call sites' own rows) would never even be fetched by
    # this query, making the Python-level check downstream unreachable
    # for exactly the rows it exists to release.
    async with async_session() as s:
        rows = (await s.execute(
            _sel(AlgoOrder).where(
                AlgoOrder.status == "HELD",
                (AlgoOrder.hold_json.like('%"category": "agent_close"%')
                 | AlgoOrder.hold_json.like('%"category": "expiry_close"%')
                 | AlgoOrder.hold_json.like('%"category": "agent_order"%')),
            ).order_by(AlgoOrder.created_at.asc()).limit(500)
        )).scalars().all()
    if not rows:
        return 0
    now = now or _dt.now(_tz.utc)
    released = 0
    for row in rows:
        # 2026-11-24 fix (audit finding #13): one row's exception must
        # never abort the rest of this tick — including a genuinely
        # urgent due row that happens to sort after a malformed one.
        try:
            rec = parse_hold_record(row.hold_json) or {}
            category = rec.get("category")
            if category not in _AUTO_RELEASE_CATEGORIES:
                continue
            raw_deadline = rec.get("auto_release_at")
            if not raw_deadline:
                continue
            try:
                deadline = _dt.fromisoformat(raw_deadline)
            except (TypeError, ValueError):
                continue
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=_tz.utc)
            if now < deadline:
                continue

            agent_id = getattr(row, "agent_id", None)
            if agent_id is None:
                logger.warning(
                    "[AUTO-RELEASE] HELD order %s has no agent_id — "
                    "skipping (kill switch needs a real agent to check)",
                    row.id,
                )
                continue
            async with async_session() as s2:
                agent = (await s2.execute(
                    _sel(Agent).where(Agent.id == agent_id)
                )).scalar_one_or_none()
            if agent is None:
                logger.warning(
                    "[AUTO-RELEASE] HELD order %s: agent %s not found — "
                    "skipping auto-release", row.id, agent_id,
                )
                continue
            if agent.status == "inactive":
                logger.info(
                    "[AUTO-RELEASE] HELD order %s: agent %s is inactive — "
                    "kill switch blocks auto-release", row.id, agent_id,
                )
                continue

            handler = get_release_handler(category)
            result = await handler(row.id, actor="auto-release")

            # 2026-11-23 fix (confirmed before shipping: this loop used to
            # increment `released` and log "released" on ANY result dict,
            # including `{"ok": False, ...}` — e.g. a stale position/price
            # check failure, or the row genuinely not found. The row stays
            # HELD, gets retried every poll interval with no operator
            # alert, while the log line and this function's own return
            # value both claimed success. `ok` is the one field every
            # release handler's own docstring promises to set honestly.
            if not result.get("ok"):
                status_after = result.get("status")
                if status_after not in ("HELD", "", None):
                    # Benign race: the row is no longer HELD at all — an
                    # operator (or a concurrent manual click) already acted
                    # on it between this scan's deadline check and the
                    # handler call. Not a failure; nothing to alert.
                    logger.info(
                        "[AUTO-RELEASE] HELD order %s: no longer HELD by the "
                        "time the handler ran (status=%s) — someone else "
                        "already acted on it, not counted as a release",
                        row.id, status_after,
                    )
                    continue
                logger.warning(
                    "[AUTO-RELEASE] HELD order %s: auto-release FAILED "
                    "(agent=%s, category=%s): %s — still HELD, will retry "
                    "next sweep", row.id, agent_id, category, result,
                )
                if row.id not in _AUTO_RELEASE_FAILED_ALERTED:
                    _AUTO_RELEASE_FAILED_ALERTED.add(row.id)
                    try:
                        from backend.shared.helpers.alert_utils import send_order_failure_alert
                        send_order_failure_alert(
                            account=row.account, symbol=row.symbol, exchange=row.exchange,
                            side=row.transaction_type, qty=int(row.quantity), mode="live",
                            source="auto-release",
                            error=(
                                f"auto-release could not act on HELD order {row.id} "
                                f"({category}): {result.get('reason', result)!r}. The "
                                f"position is NOT closed and remains HELD — requires "
                                f"manual review."
                            ),
                            agent_id=agent_id,
                            bypass_gates=True,
                        )
                    except Exception as alert_exc:
                        logger.warning(
                            "[AUTO-RELEASE] failure alert itself failed for order %s: %s",
                            row.id, alert_exc,
                        )
                continue

            released += 1
            logger.info(
                "[AUTO-RELEASE] HELD order %s released by auto-release "
                "(agent=%s, category=%s): %s", row.id, agent_id, category, result,
            )
        except Exception as e:
            logger.error(
                "[AUTO-RELEASE] sweep processing failed for HELD order %s: %s",
                getattr(row, "id", "?"), e,
            )
    if released:
        logger.info("[AUTO-RELEASE] sweep released=%s", released)
    return released


# In-process dedup for the stuck-OPEN recovery below, same lifetime
# convention as `_AUTO_RELEASE_FAILED_ALERTED` — one retry, then one
# alert, per row id for the process lifetime (ids are never reused).
#
# G1 amendment (audit-2, 2026-12): a row's membership in
# `_STUCK_OPEN_RETRIED` is no longer strictly monotonic for the process
# lifetime. `_stuck_open_retry_chase()` below removes a row's id again
# if the fired retry turns out to have been halt-blocked — so "one retry,
# then one alert" above describes a GENUINELY-attempted retry only; a
# halt-blocked one is treated as if it never happened, by design, so
# the row gets a real retry attempt once halt_live_trading lifts.
#
# G2 amendment (audit-2, 2026-12): `_stuck_open_retry_chase()` can also
# add a row's id directly to `_STUCK_OPEN_ALERTED` (below) — when
# `order_release._verify_stuck_open_resume()`'s fresh pre-resume position
# check refuses to resume the chase (verdict `"fail"`, already alerted
# once from inside that function). This pre-empts the generic "still
# stuck after retry" CRITICAL alert elsewhere in this sweep from firing a
# SECOND, redundant alert for the same row on a later pass — the row
# stays in `_STUCK_OPEN_RETRIED` either way, since this WAS a genuine,
# attempted retry, just one that correctly declined to act.
_STUCK_OPEN_RETRIED: set[int] = set()


_STUCK_OPEN_ALERTED: set[int] = set()


async def _stuck_open_halt_active() -> bool:
    """Fresh HALT read-through for the stuck-OPEN retry sweep (G1 fix,
    audit-2, 2026-12), read ONCE per sweep pass (not once per row) —
    same `is_prod_branch()` + `get_bool_fresh()` convention
    `order_release.py`'s own HALT checks already use. Kept as its own
    tiny function so `_recover_stuck_open_agent_close_rows()`'s own
    branching stays simple for the cyclomatic-complexity gate."""
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        return False
    from backend.shared.helpers.settings import get_bool_fresh
    return await get_bool_fresh("execution.halt_live_trading", False)


async def _stuck_open_retry_chase(
    row_id, account, symbol, exchange, side, qty, product, agent_id,
) -> None:
    """Fire-and-forget wrapper around `order_release._chase_released()`
    for the stuck-OPEN retry sweep (G1 fix, audit-2, 2026-12).

    `_recover_stuck_open_agent_close_rows()` adds `row_id` to
    `_STUCK_OPEN_RETRIED` SYNCHRONOUSLY, before this task is even
    scheduled — so a halt-blocked attempt would otherwise be marked
    "already retried once" forever, even after HALT lifts, with no
    second retry and (once HALT lifts without the row ever resolving) no
    alert either, since the alert branch only fires for a row already in
    `_STUCK_OPEN_RETRIED`. This closes that: when `_chase_released()`
    reports `"halt_blocked"` — including the narrow case where this
    sweep's own pass-level `_stuck_open_halt_active()` read HALT as off
    but `_chase_released()`'s own (later, fresher) read sees it flip on
    before the broker call — this row's id is removed from
    `_STUCK_OPEN_RETRIED`, so the NEXT sweep pass treats it as
    not-yet-retried and tries again, matching F1's own "halt is a pause,
    retry next pass" philosophy. A genuinely-attempted retry (HALT stays
    off throughout) leaves the row marked, unchanged from before this
    fix — the existing one-shot-per-row dedup for a real attempt is a
    regression-covered no-op here.

    G2 fix (audit-2, 2026-12): before ever reaching `_chase_released()`
    (and therefore before `chase_order(..., intent="close")`), this now
    calls `order_release._verify_stuck_open_resume()` — a fresh, fail-
    closed re-check of the position this row claims to still need to
    close. See that function's own docstring for the residual it closes
    (G1's own HALT fix widened this deferred path's exposure window from
    seconds to potentially hours) and its three non-"ok" outcomes:
      - `"flat"`: the row has already been auto-resolved (CANCELLED) and
        alerted inside `_verify_stuck_open_resume()` itself — this
        wrapper does nothing further.
      - `"fail"`: the position no longer supports the close for a reason
        other than being flat (or the check itself failed/was stale).
        Already alerted inside `_verify_stuck_open_resume()`. This row
        is additionally added to `_STUCK_OPEN_ALERTED` here so the
        sibling generic "still stuck after retry" CRITICAL alert in
        `_recover_stuck_open_agent_close_rows()` does not ALSO fire a
        second, redundant alert for the identical row on a later pass —
        this retry slot genuinely ran and genuinely refused to resume,
        which is a materially different (and more specific) finding than
        "a retry ran and `chase_order()` itself never got the row to a
        resolved state".
      - `"skip"`: a benign race (someone/something else already acted on
        the row). No alert, no state change here either.
    Only `"ok"` proceeds to `_chase_released()`, exactly as before this
    fix.
    """
    from backend.api.algo.order_release import _chase_released, _verify_stuck_open_resume
    from backend.api.algo.expiry_close_resume import resume_kwargs  # D3: row's own tier
    try:
        verdict = await _verify_stuck_open_resume(row_id, actor="auto-release")
    except Exception as e:
        logger.error(
            "[AUTO-RELEASE] stuck-OPEN pre-resume position check crashed "
            "for order %s: %s", row_id, e,
        )
        return
    if verdict == "fail":
        _STUCK_OPEN_ALERTED.add(row_id)
        return
    if verdict != "ok":
        # "flat" (already auto-resolved + alerted) or "skip" (benign
        # race) — neither should resume a chase, and neither needs any
        # further bookkeeping here.
        return

    try:
        result = await _chase_released(
            row_id, account, symbol, exchange, side, qty, product,
            agent_id=agent_id, **await resume_kwargs(row_id),
        )
    except Exception as e:
        logger.error(
            "[AUTO-RELEASE] stuck-OPEN retry task crashed for order %s: %s",
            row_id, e,
        )
        return
    if result == "halt_blocked":
        _STUCK_OPEN_RETRIED.discard(row_id)
        logger.info(
            "[AUTO-RELEASE] stuck-OPEN order %s retry was halt-blocked — "
            "removed from the retried-set so a later sweep pass retries "
            "it again once halt_live_trading lifts", row_id,
        )


async def _recover_stuck_open_agent_close_rows() -> int:
    """Audit finding #2 (2026-11-24): `release_held_order()` commits
    `status='OPEN'` then fire-and-forgets `_chase_released()` via a bare
    `asyncio.create_task`. If that task crashes before it ever calls
    `chase_order()`, is refused by HALT (G1 fix, audit-2, 2026-12 — see
    `_chase_released()`'s own docstring), or the process restarts in the
    gap, nothing ever resolves the row — `order-poll` skips it (no
    `broker_order_id` to query), `recover_live_chases` needs
    `next_attempt_at` (never set, since no chase ever actually ran),
    and `_exp_leg_in_flight_this_session`/the AGENT_CLOSE sibling then
    treat `OPEN` as unconditionally in-flight forever.

    FIXED (G2, audit-2, 2026-12) — this retry used to go straight to
    `_chase_released()`/`chase_order(..., intent="close")` with the
    row's own already-persisted quantity and NO fresh position check at
    all. G1's own HALT fix above widened the exposure window for that
    gap from "however long the fire-and-forget task took to crash"
    (seconds) to "the full duration HALT stays on" (potentially hours) —
    exactly the window in which an operator who halted live trading then
    manually flattened or reversed the position via the broker's own app
    would otherwise see a stale-persisted close resumed with no
    re-check once HALT lifts. `_stuck_open_retry_chase()` (below) now
    calls `order_release._verify_stuck_open_resume()` first, which
    re-verifies the claimed close against a FRESH broker position read
    — the same sign + magnitude + fail-closed-on-stale-data rule
    `release_repeated_rejection_hold()`'s own `_verify_close_still_valid`
    re-check already applies to this exact "resume a close-intent chase
    after sitting unresolved for a while" shape — before
    `_chase_released()` is ever reached. A confirmed-genuinely-flat
    position auto-resolves the row (no chase, one alert); any other
    mismatch or a failed/stale read refuses the resume outright (no
    chase, one alert, row left OPEN for manual review). See that
    function's own docstring for the full three-way outcome.

    Detector: `status='OPEN'`, `broker_order_id==''` (nothing was ever
    placed), `mode='live'`, and the row's own `detail` carries
    `release_held_order()`'s literal `"released by"` marker — scoping
    this to rows this exact mechanism produced, not any other OPEN row
    shape. `release_held_order()` clears `hold_json` on release, so the
    original category/price_policy are gone by the time this runs; the
    resumed chase falls back to the "med" tier, same as any other
    price_policy-less row (`_chase_level_from_price_policy`'s own
    fallback).

    Gated on `is_chase_active(row.id) is False` — the trap this fix
    must avoid: a chase genuinely still in progress must never be
    raced by a second placement attempt from here.

    G1 fix (audit-2, 2026-12): this sweep calls `order_release.
    _chase_released()` directly, bypassing both of `release_held_order()`/
    `release_repeated_rejection_hold()`'s own HALT checks entirely — the
    HALT gate now lives inside `_chase_released()` itself (see that
    function's own docstring), reached by every call here. HALT is read
    ONCE per sweep pass, before the per-row loop (`_stuck_open_halt_
    active()`), to decide whether a not-yet-retried row should be
    mark-and-fired at all: while halted, a not-yet-retried row is left
    untouched (never added to `_STUCK_OPEN_RETRIED`, never given a task)
    so the retry attempt genuinely happens on a LATER pass instead of a
    no-op task being scheduled and logged every single pass. The
    `_stuck_open_retry_chase()` wrapper around the fired task additionally
    un-marks a row from `_STUCK_OPEN_RETRIED` if `_chase_released()`'s own
    (later, fresher) HALT read catches a flip that happened in the gap
    between this pass-level check and the broker-facing call — so a
    halt-blocked attempt is never silently treated as "already retried
    once" with no further retry and no alert.

    Returns the number of rows for which a retry was (re-)fired this
    sweep. Never raises — a failure here must not prevent the sibling
    HELD-row sweep from running."""
    from sqlalchemy import select as _sel
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.algo.chase import is_chase_active

    async with async_session() as s:
        rows = (await s.execute(
            _sel(AlgoOrder).where(
                AlgoOrder.status == "OPEN",
                AlgoOrder.broker_order_id == "",
                AlgoOrder.mode == "live",
                AlgoOrder.detail.like("%released by%"),
            ).order_by(AlgoOrder.created_at.asc()).limit(200)
        )).scalars().all()

    halted = False
    if rows:
        try:
            halted = await _stuck_open_halt_active()
        except Exception as exc:
            # Fail closed: a transient failure reading the flag must not
            # make this whole function raise (its own "never raises"
            # contract above) — treat it as if halted, so this pass
            # skips mark-and-fire for a not-yet-retried row rather than
            # risking a stale/undetermined read deciding whether to fire
            # a real broker-facing retry.
            logger.warning(
                "[AUTO-RELEASE] stuck-OPEN halt check failed — treating "
                "this pass as halted (no new retries fired this pass): %s",
                exc,
            )
            halted = True

    retried = 0
    for row in rows:
        try:
            if is_chase_active(row.id):
                continue  # a real chase is genuinely still working this row
            if row.id not in _STUCK_OPEN_RETRIED:
                if halted:
                    # G1 fix (audit-2): never mark-and-fire a retry while
                    # halt_live_trading is on — leave the row untouched
                    # so the NEXT pass (once halt lifts) is the one that
                    # genuinely attempts it, instead of burning the
                    # one-shot dedup on a halt-blocked no-op.
                    continue
                _STUCK_OPEN_RETRIED.add(row.id)
                logger.warning(
                    "[AUTO-RELEASE] stuck-OPEN order %s (%s, acct=%s) — released "
                    "but no broker order was ever placed and no chase is active; "
                    "retrying the chase once", row.id, row.symbol, row.account,
                )
                asyncio.create_task(_stuck_open_retry_chase(
                    row.id, row.account, row.symbol, row.exchange,
                    row.transaction_type, int(row.quantity), row.product,
                    row.agent_id,
                ))
                retried += 1
                continue
            if row.id in _STUCK_OPEN_ALERTED:
                continue
            _STUCK_OPEN_ALERTED.add(row.id)
            logger.critical(
                "[AUTO-RELEASE] stuck-OPEN order %s (%s, acct=%s) — retry also "
                "never placed a broker order; needs manual review", row.id,
                row.symbol, row.account,
            )
            try:
                from backend.shared.helpers.alert_utils import send_order_failure_alert
                send_order_failure_alert(
                    account=row.account, symbol=row.symbol, exchange=row.exchange,
                    side=row.transaction_type, qty=int(row.quantity), mode="live",
                    source="auto-release-stuck-open",
                    error=(
                        f"Released order {row.id} has been OPEN with no broker "
                        f"order placed since release, and a retry did not resolve "
                        f"it either. It is left OPEN rather than forced to a "
                        f"terminal status that could misrepresent broker reality "
                        f"— needs manual review."
                    ),
                    agent_id=getattr(row, "agent_id", None),
                    bypass_gates=True,
                )
            except Exception as alert_exc:
                logger.warning(
                    "[AUTO-RELEASE] stuck-OPEN alert itself failed for order %s: %s",
                    row.id, alert_exc,
                )
        except Exception as e:
            logger.error(
                "[AUTO-RELEASE] stuck-OPEN recovery failed for order %s: %s",
                row.id, e,
            )
    return retried


async def _task_agent_close_auto_release() -> None:
    """Sprint 3 (auto-close-short-option plan), piece 6 — auto-release
    scan for `HoldCategory.AGENT_CLOSE`/`HoldCategory.EXPIRY_CLOSE`
    holds past their snapshotted `auto_release_at` deadline. Generic
    infra, reused by any future `Agent.require_release` agent. Same
    30s-loop scheduling convention as `_task_oco_pair_watcher`/
    `_task_trail_stop` above.

    2026-11-23 fix (Part C): widened to also cover `expiry_close` holds
    (`expiry-day-itm-auto-close`'s own HELD rows) — see
    `_AUTO_RELEASE_CATEGORIES`'s own comment. The per-iteration body
    now lives in `_agent_close_auto_release_sweep_once()`, so this
    function is just the sleep/dispatch loop.

    Each HELD row's `auto_release_at` was snapshotted onto `hold_json`
    at STAGE time (`order_hold.hold_record`/`order_hold_gate.record_
    held_order`) — this scan never re-reads a live `Agent.release_
    timeout_minutes`, so a later edit to that setting can never
    retroactively move an already-staged hold's deadline.

    Dispatches through `get_release_handler(category)` — the IDENTICAL
    function the manual `/api/orders/held/{id}/release` route already
    calls. No new release logic, no new row-level claim, no new lock:
    `release_held_order`'s own `.with_for_update()` lock +
    `status != "HELD"` guard already makes a concurrent manual-click-
    vs-scan race resolve safely on its own.

    KILL SWITCH — deliberate deviation from a literal `agent.status ==
    'active'` check, documented here rather than shipped silently: a
    PERSISTENT agent's status transitions to `'cooldown'` immediately
    after every fire (`_cycle_compute_post_fire_status`, agent_engine.py)
    — by the time any plausible `release_timeout_minutes` deadline
    passes, the firing agent would almost always already be in
    `'cooldown'`, not `'active'`. A literal `== 'active'` check would
    therefore make auto-release essentially never fire for a normal
    persistent agent, defeating the whole feature. The kill switch this
    scan actually implements is `agent.status != 'inactive'` — the one
    status an operator reaches by an explicit, deliberate deactivation
    (`routes/agents.py:_age_set_status`). `'cooldown'` and `'completed'`
    are both ordinary engine-driven states, not operator intervention,
    and must not block a release the agent already decided to make when
    it fired. A missing agent row (deleted, or `agent_id` somehow unset)
    also blocks release — fail closed, no agent to check means no
    release.

    F1 Part B fix (audit-1, 2026-12): this loop also hosts a THIRD scan,
    `_recover_halt_deferred_live_chases_once()` — the retry path for a
    live chase `recover_live_chases()` deferred at startup because HALT
    was on. It is hosted here (rather than a brand-new task) because
    this loop already runs multiple independent recovery scans with
    separate try/except blocks on the same cadence; see that function's
    own docstring for the full HALT rationale.
    """
    import asyncio as _asyncio
    seen = settings_live.started("bg-agent-close-auto-release")
    interval = max(30, get_int("hold.agent_close_auto_release_poll_seconds", 30))
    while True:
        await settings_live.idle("bg-agent-close-auto-release", interval, seen)
        try:
            await _agent_close_auto_release_sweep_once()
        except Exception as exc:
            logger.warning("[AUTO-RELEASE] sweep iteration failed: %s", exc)
        # 2026-11-24 fix (audit finding #2): separate try/except so a
        # failure in either scan never blocks the other.
        try:
            await _recover_stuck_open_agent_close_rows()
        except Exception as exc:
            logger.warning("[AUTO-RELEASE] stuck-OPEN recovery iteration failed: %s", exc)
        # F1 Part B fix (audit-1, 2026-12): third independent scan, same
        # separate-try/except convention — a failure here must never
        # block the other two scans above, and vice versa.
        try:
            await _recover_halt_deferred_live_chases_once()
        except Exception as exc:
            logger.warning("[CHASE-RECOVERY] halt-deferred sweep iteration failed: %s", exc)


async def _recover_query_and_cancel_resting(row, cfg, broker_order_id: str) -> "dict | None":
    """C4 helper (extracted from `_recover_chase_already_filled` to keep
    its own complexity down) — query the resting order's live status,
    cancel it if still open, then re-read status once more POST-cancel
    (a limit order's `filled_quantity` freezes once the cancel confirms,
    so re-reading after closes the read/cancel race window instead of
    merely narrowing it — mirrors `chase.py`'s own
    `_ch_capture_late_fill`). Returns None (caller must skip restarting
    this row) on any broker-call failure — never silently trusts a
    stale/unverifiable read, which could be hiding a still-resting
    orphaned order at the broker.

    2026-10-23 fix (audit O3) + #56 G3 — whatever the cancel call did (raised
    or returned normally), the order is re-read with the chase's multi-read
    confirm (`_CH_CANCEL_CONFIRM_READS`) until it is in
    `_CH_CONFIRMED_GONE_STATUSES`; otherwise fail closed (return None, alert),
    so a restart never places a duplicate on top of a still-resting original,
    mirroring chase.py's `_ch_build_cancel_unconfirmed_abort`."""
    from backend.api.algo.chase import (
        _order_status, _cancel_order, _run, _CH_CONFIRMED_GONE_STATUSES,
        _CH_CANCEL_CONFIRM_READS, _CH_CANCEL_CONFIRM_WAIT_S, _ch_append_superseded_id,
    )

    from backend.api.algo import chase_recovery_guard as guard

    try:
        status = await _run(_order_status, row.account, broker_order_id)
        order_state = str((status or {}).get("status", "") or "").upper()
        if guard.ended_outside(row, broker_order_id, order_state):
            return {"outside": order_state}
        if order_state and order_state not in _CH_CONFIRMED_GONE_STATUSES:
            try:
                await _run(_cancel_order, row.account, broker_order_id,
                           cfg.variety, cfg.exchange)
                logger.info(
                    "[CHASE-RECOVERY] cancelled orphaned resting order %s "
                    "for #%s before restart", broker_order_id, row.id,
                )
                guard.cancel_sent(broker_order_id)  # ours, even if it lands late (#212)
            except Exception as _ce:
                logger.warning(
                    "[CHASE-RECOVERY] cancel failed for orphaned resting "
                    "order %s (#%s): %s", broker_order_id, row.id, _ce,
                )
            status = await _run(_order_status, row.account, broker_order_id) or status
            order_state = str((status or {}).get("status", "") or "").upper()
            # Same multi-read confirm the chase uses (#56 G3): a cancel that
            # returned normally can still leave the order resting, so every
            # non-gone state is re-read before recovery trusts it.
            for _ in range(_CH_CANCEL_CONFIRM_READS - 1):
                if order_state in _CH_CONFIRMED_GONE_STATUSES:
                    break
                await asyncio.sleep(_CH_CANCEL_CONFIRM_WAIT_S)
                status = await _run(_order_status, row.account, broker_order_id) or status
                order_state = str((status or {}).get("status", "") or "").upper()
            if order_state not in _CH_CONFIRMED_GONE_STATUSES:
                logger.critical(
                    "[CHASE-RECOVERY] order %s (#%s) could not be confirmed "
                    "cancelled on restart — still %s at the broker. "
                    "Skipping restart this cycle to avoid placing a "
                    "duplicate order on top of the still-resting original; "
                    "manually verify %s's order book for %s.",
                    broker_order_id, row.id, order_state or "unknown",
                    row.account, row.symbol,
                )
                guard.alert_once(row, "unconfirmed-cancel", (
                    f"Chase recovery: order {broker_order_id} could not be confirmed cancelled "
                    f"after a service restart — it may still be resting live. Restart skipped "
                    f"to avoid a duplicate order; manually verify the broker's order book."))
                return None
            await _ch_append_superseded_id(row.id, broker_order_id)  # confirmed gone
        return status
    except Exception as e:
        logger.warning(
            "[CHASE-RECOVERY] order_status/cancel failed for #%s (%s) — "
            "skipping restart this cycle: %s", row.id, broker_order_id, e,
        )
        guard.alert_unreadable(row, broker_order_id)
        return None


async def _recover_chase_already_filled(row, cfg) -> "tuple[int, float] | None":
    """C4 — resolve the true already-filled quantity (and its average
    fill price) for a chase being recovered after a service restart,
    and cancel any resting order still live at the broker so
    `chase_order`'s first attempt doesn't place a full duplicate order
    alongside an orphan.

    Returns None when the row's live state can't be verified (broker
    call failed, or the response is missing `status`/`quantity`) — the
    caller MUST skip restarting this row rather than falling back to
    the DB's `filled_quantity` alone, because an unverified live read
    could hide a still-resting orphaned order at the broker. A skipped
    row is retried on the NEXT service restart (its `status` stays
    'OPEN' in the DB) — conservative by design: never risk a duplicate
    order to avoid a delayed recovery.

    Math — NOT the C2 bug: the resting order (if any) was itself sized
    as `row.quantity - <total filled by all PRIOR orders>` when it was
    placed, so its own unfilled remainder derives the chase-wide total
    directly from ONE order's own numbers:
        already_filled = row.quantity - (live_order_qty - live_filled)
    (`live_order_qty` and `live_filled` both come from the SAME
    `order_status` call — this does not treat a from-zero fill count as
    if it were already a chase-wide total, which is what C2 fixes.)

    Council architect review — the average fill price MUST be returned
    alongside the quantity. `chase_order`'s finalize-already-filled path
    (`_ch_already_filled_at_start`) feeds this price into
    `_emit_chase_terminal`'s `final_price`, which gates
    `_chase_terminal_fire_fill_hooks` (`if not final_price: return`) —
    the hook that arms auto-TP and fires template-attach. A hardcoded
    0.0 here silently skips attaching exits for a chase recovered as
    already-fully-filled, leaving a real live position with no SL/TP.
    """
    db_filled = int(getattr(row, "filled_quantity", 0) or 0)
    db_price  = float(getattr(row, "fill_price", 0) or 0)
    broker_order_id = getattr(row, "broker_order_id", None)
    if not broker_order_id:
        # No resting order recorded — nothing to reconcile or cancel;
        # the DB's own filled_quantity/fill_price is the best available
        # truth.
        return db_filled, db_price

    from backend.api.algo.chase_poll import _ch_read_filled, cold_lot_blocks_recovery
    if await cold_lot_blocks_recovery(row, cfg, broker_order_id):  # before any cancel
        return None
    from backend.api.algo import chase_recovery_guard as guard
    broker_order_id = await guard.lost_replacement(async_session, row, broker_order_id)
    if broker_order_id is None:
        return None
    status = await _recover_query_and_cancel_resting(row, cfg, broker_order_id)
    if status and status.get("outside"):
        return await guard.settle_outside_end(row, broker_order_id)
    _raw_order_qty = int((status or {}).get("quantity", 0) or 0)
    if guard.unusable(status, _raw_order_qty, row, broker_order_id):
        logger.warning(
            "[CHASE-RECOVERY] empty/unverifiable order_status for #%s (%s) — "
            "skipping restart this cycle", row.id, broker_order_id,
        )
        return None
    _raw_filled = int((status or {}).get("filled_quantity", 0) or 0)
    _live_price = float((status or {}).get("average_price", 0) or 0)

    # Both sides of the subtraction below must be in the SAME unit
    # (contracts). `status["quantity"]` and `status["filled_quantity"]`
    # come back from the broker in the SAME broker-native unit (lots,
    # for MCX/NCO on a lots-convention broker) — reverse-translating
    # only `filled_quantity` and leaving `quantity` raw would mix lots
    # and contracts in `live_unfilled_remainder` below. Convert both.
    live_order_qty = await _ch_read_filled(cfg, row.symbol, row.account, _raw_order_qty)
    live_filled = await _ch_read_filled(cfg, row.symbol, row.account, _raw_filled)
    if live_order_qty is None or live_filled is None:  # cold MCX: still in lots (#212)
        return None
    live_unfilled_remainder = max(0, live_order_qty - live_filled)
    total_qty = int(row.quantity or 0)
    derived_already_filled = total_qty - live_unfilled_remainder
    # MAX-clamp against the DB value (harmless — the DB can only be <=
    # the freshly-derived number) then clamp into [0, total_qty], the
    # same defensive-cap pattern `_ch_compute_new_filled` uses in
    # chase.py.
    already_filled = max(0, min(total_qty, max(db_filled, derived_already_filled)))
    # Prefer the freshly-read live average price; fall back to the DB's
    # last-known fill_price only when the live read didn't carry one
    # (e.g. the resting order had zero fill, so Kite reports no average).
    avg_price = _live_price if _live_price > 0 else db_price
    return already_filled, avg_price


# F1 Part B fix (audit-1, 2026-12) — a service restart during HALT must
# not resume an interrupted live chase's own re-placement cycle (see
# `recover_live_chases()`'s own docstring below for the full rationale).
# `recover_live_chases()` itself runs exactly ONCE, at startup, so a row
# it defers here has no later pass of ITS OWN to retry on — this set is
# the handoff to `_recover_halt_deferred_live_chases_once()`, which runs
# on the SAME 30s loop `_task_agent_close_auto_release` already hosts
# two other recovery scans on. In-process only (same lifetime convention
# as `_AUTO_RELEASE_FAILED_ALERTED`/`_STUCK_OPEN_RETRIED` above) — a
# second restart before HALT lifts simply re-derives the same deferred
# set fresh from the DB query below, so losing this set on a crash is
# never a correctness problem, only a one-cycle delay.
_HALT_DEFERRED_LIVE_CHASE_ROWS: set[int] = set()


async def _recover_one_live_chase_row(
    row, *, verify_close_before_resume: bool = False,
) -> str:
    """Resume a single interrupted live chase for *row* — the per-row
    body shared by `recover_live_chases()` (the boot-time sweep) and
    `_recover_halt_deferred_live_chases_once()` (the HALT-deferred retry
    sweep). Builds a `ChaseConfig` from `_chase_default_cfg()`, threads
    the row's own `intent`/`exchange`/`product`, reconciles the true
    already-filled quantity (cancelling any orphaned resting order in
    the process), and calls `chase_order(..., cfg=cfg, ...)` as a
    tracked background task.

    Returns one of:
      - `"launched"`: a `chase_order()` task was actually launched.
      - `"skipped_unverifiable"`: the row's live fill-state could not be
        verified this pass (broker read failed, or an unexpected
        exception was raised) — unchanged meaning from this function's
        pre-fix plain `False`. The caller should retry on a later pass.
      - `"refused"`: `verify_close_before_resume=True` and the fresh
        post-reconcile position re-check (`order_release.
        _verify_close_resume_after_fill_reconcile()`) declined to
        resume this close-intent chase — already alerted once inside
        that call. This is a terminal decision for this recovery
        attempt; the caller should NOT retry it.
    Never raises — a failure here must not abort the rest of either
    caller's own loop.

    `verify_close_before_resume` (P1-1 fix, iteration-3 audit, 2026-12):
    opt-in, defaulting False so `recover_live_chases()` — the boot-time
    sweep, which already discards this function's return value entirely
    — stays byte-for-byte unchanged. `_recover_halt_deferred_live_
    chases_once()` passes `True`; see that function's own docstring for
    the HALT-deferred exposure window this closes (a stale `intent=
    "close"` chase resumed with no fresh check against a position an
    operator may have flattened or reversed elsewhere while HALT was
    on — dangerous because `intent="close"` bypasses both the G2
    fat-finger/lot-cap guard and the 50-lot adapter ceiling).

    The check runs AFTER `_recover_chase_already_filled()`, which has
    cancelled any resting order and derived the true filled quantity (the
    row's own column can lag it). Only `cfg.intent == "close"` rows are
    checked; a stale-price open-intent resume is a known residual risk.
    """
    from backend.api.algo.chase import (
        chase_order, ChaseConfig, _chase_default_cfg, _ch_append_superseded_id)
    from backend.api.routes.orders_helpers import _LIVE_CHASE_TASKS
    from backend.api.algo.chase_state import hold_chase_active, release_chase_hold

    hold_chase_active(row.id)  # postbacks must not end the row under our own cancel (#212)
    launched = False
    try:
        cfg: ChaseConfig = _chase_default_cfg()
        _intent = getattr(row, "intent", None)
        if _intent is not None:
            cfg.intent = _intent
        cfg.exchange = getattr(row, "exchange", None) or cfg.exchange
        cfg.product  = getattr(row, "product",  None) or cfg.product

        # C4 — reconcile the true fill state (+ cancel any orphaned
        # resting order) BEFORE restarting the chase, so the first
        # attempt doesn't size off the full original quantity.
        _recovered = await _recover_chase_already_filled(row, cfg)
        if _recovered is None:
            logger.warning(
                "[CHASE-RECOVERY] skipping order #%s this cycle — "
                "live broker state could not be verified", row.id,
            )
            return "skipped_unverifiable"
        if _recovered == "ended":
            return "refused"
        already_filled, already_filled_price = _recovered

        # P1-1 fix (iteration-3 audit, 2026-12): fresh, fail-closed
        # position re-check for a close-intent resume ONLY — see this
        # function's own docstring above.
        if verify_close_before_resume and cfg.intent == "close":
            from backend.api.algo.order_release import (
                _verify_close_resume_after_fill_reconcile,
            )
            remaining = int(row.quantity or 0) - int(already_filled or 0)
            verdict = await _verify_close_resume_after_fill_reconcile(
                row.id, row.account, row.symbol, cfg.exchange,
                row.transaction_type, remaining,
                source="halt-deferred-chase-recovery",
            )
            if verdict != "ok":
                logger.warning(
                    "[CHASE-RECOVERY] order #%s: resume refused by the "
                    "post-reconcile position re-check (verdict=%s) — "
                    "chase_order() NOT relaunched", row.id, verdict,
                )
                return "refused"

        if already_filled < int(row.quantity or 0):  # a new order follows: keep this id (#212)
            await _ch_append_superseded_id(row.id, getattr(row, "broker_order_id", None))
        from backend.api.algo.chase_recovery_guard import overtaken
        if await overtaken(async_session, row.id):
            return "refused"
        with safety_priority():  # the resumed chase keeps level 1 (#197)
            task = asyncio.create_task(
                chase_order(
                    algo_order_id=row.id,
                    account=row.account,
                    symbol=row.symbol,
                    transaction_type=row.transaction_type,
                    quantity=row.quantity,
                    cfg=cfg,
                    already_filled=already_filled,
                    already_filled_price=already_filled_price,
                    agent_id=getattr(row, "agent_id", None),
                ),
                name=f"bg-chase-recovery-{row.id}",
            )
        _LIVE_CHASE_TASKS.add(task)
        task.add_done_callback(_LIVE_CHASE_TASKS.discard)
        task.add_done_callback(lambda _t, _i=row.id: release_chase_hold(_i))
        launched = True
        logger.info(
            "[CHASE-RECOVERY] restarting chase for order #%s %s "
            "(already_filled=%s/%s)",
            row.id, row.symbol, already_filled, row.quantity,
        )
        return "launched"
    except Exception as e:
        logger.warning(
            "[CHASE-RECOVERY] failed to restart chase for order #%s: %s",
            row.id, e,
        )
        return "skipped_unverifiable"
    finally:
        if not launched:
            release_chase_hold(row.id)


async def recover_live_chases() -> None:
    """Restart chase_order tasks for live AlgoOrder rows that were interrupted
    by a service restart.

    Criteria: status='OPEN', engine='live', next_attempt_at IS NOT NULL,
    and updated_at older than 120 seconds (grace period to avoid restarting
    chases that are still being initialised).

    F1 Part B fix (audit-1, 2026-12) — HALT (`execution.halt_live_trading`)
    is resolved ONCE for this whole call (never per row — the same
    "resolve once" discipline `actions.py:execute()` already models for
    this exact flag), via `is_prod_branch()` + `get_bool_fresh()`, the
    identical convention `order_release.py`'s two release functions now
    use for the same flag. When HALT is on, a candidate row is deferred
    — added to `_HALT_DEFERRED_LIVE_CHASE_ROWS`, no `chase_order()` call
    at all — rather than resumed: its existing resting broker order (if
    any) is left completely untouched, since HALT blocks a NEW broker
    action, never an already-placed one. The per-row resume body itself
    (build a `ChaseConfig` from `_chase_default_cfg()`, thread `intent`/
    exchange/product, and call `chase_order(..., cfg=cfg, ...)`) now
    lives in the shared helper `_recover_one_live_chase_row()` above,
    reused by the halt-deferred retry sweep below.

    This function runs exactly once, at startup (`on_startup`'s `await
    recover_live_chases()` after a 3s DB-pool-settle `asyncio.sleep`) —
    so a row deferred here has no later call of THIS function to retry
    on. `_recover_halt_deferred_live_chases_once()` is the retry path,
    hosted on the same 30s loop `_task_agent_close_auto_release` already
    runs its other two recovery scans on.
    """
    from datetime import datetime, timezone, timedelta
    from sqlalchemy import select
    from backend.api.models import AlgoOrder
    from backend.shared.helpers.utils import is_prod_branch
    from backend.shared.helpers.settings import get_bool_fresh

    cutoff = datetime.now(timezone.utc) - timedelta(seconds=120)
    try:
        async with async_session() as _s:
            rows = (await _s.execute(
                select(AlgoOrder).where(
                    AlgoOrder.status == "OPEN",
                    AlgoOrder.engine == "live",
                    AlgoOrder.next_attempt_at.is_not(None),
                    AlgoOrder.created_at < cutoff,
                )
            )).scalars().all()
    except Exception as e:
        logger.warning(f"[CHASE-RECOVERY] DB query failed: {e}")
        return

    halt = is_prod_branch() and await get_bool_fresh("execution.halt_live_trading", False)

    from backend.api.algo.kill_intent import has_kill_intent
    for row in rows:
        if has_kill_intent(row):
            logger.warning("[CHASE-RECOVERY] #%s carries a persisted kill intent — not resumed", row.id)
            continue
        if halt:
            _HALT_DEFERRED_LIVE_CHASE_ROWS.add(row.id)
            logger.info(
                "[HALT] order #%s: chase recovery deferred at startup — "
                "halt_live_trading is on; its existing resting broker "
                "order (if any) is untouched, and this row is retried "
                "once HALT is lifted", row.id,
            )
            continue
        await _recover_one_live_chase_row(row)


async def _recover_halt_deferred_live_chases_once() -> int:
    """Retry side of the F1 Part B HALT fix (audit-1): `recover_live_chases()`
    runs exactly once, at startup — a row it would otherwise have
    restarted gets deferred into `_HALT_DEFERRED_LIVE_CHASE_ROWS` instead
    of being permanently abandoned when HALT is on at that moment. This
    sweep, hosted on the same 30s loop as `_task_agent_close_auto_release`'s
    other two recovery scans, re-checks HALT and resumes any still-
    eligible deferred row once it is lifted — the chase equivalent of
    the auto-release sweep's own "not released yet, retry next pass"
    contract for a HELD row.

    A deferred row is re-verified fresh from the DB before resuming — it
    may have been reconciled to a terminal status by `_task_order_poll`
    or a manual operator action in the meantime, or (defensively, should
    never happen in practice, since nothing else in this process starts
    a chase for a row this function itself skipped) already picked up by
    a genuinely active chase. Either case drops it from the deferred set
    with no resume attempt, since resuming it would risk a duplicate
    broker action — the one outcome every recovery path in this module
    is designed to avoid. A row whose fill-state simply couldn't be
    verified this pass (the same unverifiable-broker-read case
    `recover_live_chases()` itself skips) is left in the set and retried
    next sweep instead, since no broker action was taken either way.

    P1-1 fix (iteration-3 audit, 2026-12): this sweep now runs through
    `_recover_one_live_chase_row(row, verify_close_before_resume=True)`
    — a fresh, fail-closed position re-check for a close-intent row (see
    that function's own docstring, and `order_release.
    _verify_close_resume_after_fill_reconcile()`) runs BEFORE
    `chase_order()` is ever relaunched. G1's own HALT fix (audit-1,
    2026-12, F1 Part B — the `_HALT_DEFERRED_LIVE_CHASE_ROWS` mechanism
    itself) widened this path's exposure window from "however long the
    interrupted-chase gap took" to "the full duration HALT stays on"
    (potentially hours) — exactly the window in which an operator who
    halted live trading, then manually flattened or reversed the
    position some other way, would otherwise see a stale close-intent
    chase resumed with no re-check once HALT lifted. A `"refused"`
    result (the fresh check declined to resume — already alerted once)
    is DISCARDED from the deferred set, same as a successful resume,
    never retried: the position mismatch will not self-heal by waiting
    for the next 30s pass, and the row is left OPEN for `_task_order_
    poll`'s own ordinary reconcile sweep to carry it to a terminal
    status from broker truth. This dedup-by-discard is sufficient on its
    own — no second `_STUCK_OPEN_ALERTED`-style set was needed, since
    (unlike the stuck-OPEN sweep's own one-shot-then-retry contract) a
    row dropped from `_HALT_DEFERRED_LIVE_CHASE_ROWS` is never re-added
    by anything else in this process; only `recover_live_chases()`
    populates it, and that function runs exactly once, at startup.

    Returns the number of rows actually resumed this pass.
    """
    if not _HALT_DEFERRED_LIVE_CHASE_ROWS:
        return 0

    from backend.shared.helpers.utils import is_prod_branch
    from backend.shared.helpers.settings import get_bool_fresh
    if is_prod_branch() and await get_bool_fresh("execution.halt_live_trading", False):
        return 0  # still halted — nothing to do yet, try again next sweep

    from sqlalchemy import select as _sel
    from backend.api.models import AlgoOrder
    from backend.api.algo.actions_live_chase_stop import must_not_resume

    resumed = 0
    for row_id in list(_HALT_DEFERRED_LIVE_CHASE_ROWS):
        try:
            async with async_session() as s:
                row = (await s.execute(
                    _sel(AlgoOrder).where(AlgoOrder.id == row_id)
                )).scalar_one_or_none()
            if row is None or row.status != "OPEN" or row.engine != "live":
                # Resolved by something else in the meantime (filled,
                # cancelled, manually reconciled) — no longer eligible.
                _HALT_DEFERRED_LIVE_CHASE_ROWS.discard(row_id)
                continue
            if must_not_resume(row):
                # Being chased already, or cancelled — never race or re-place it.
                _HALT_DEFERRED_LIVE_CHASE_ROWS.discard(row_id)
                continue
            result = await _recover_one_live_chase_row(
                row, verify_close_before_resume=True,
            )
            if result == "launched":
                resumed += 1
                _HALT_DEFERRED_LIVE_CHASE_ROWS.discard(row_id)
            elif result == "refused":
                # P1-1 fix (iteration-3 audit, 2026-12): the fresh
                # post-reconcile position re-check declined to resume
                # this close-intent chase — already alerted once inside
                # _recover_one_live_chase_row(). Discard rather than
                # retry: see this function's own docstring for why.
                _HALT_DEFERRED_LIVE_CHASE_ROWS.discard(row_id)
            # else "skipped_unverifiable": fill-state unverifiable this
            # pass (no chase_order() was launched, so nothing to undo) —
            # left in the set for a retry next sweep, same "never give
            # up without a reason" shape as the rest of this fix.
        except Exception as e:
            logger.warning(
                "[CHASE-RECOVERY] halt-deferred retry failed for order #%s: %s",
                row_id, e,
            )
            # Leave it in the set — retried again next sweep.
    if resumed:
        logger.info(
            "[CHASE-RECOVERY] resumed %s halt-deferred chase(s) after HALT lifted",
            resumed,
        )
    return resumed
