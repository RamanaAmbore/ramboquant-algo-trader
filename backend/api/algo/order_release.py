"""Release a held automated order: re-check the position and price, then send and chase.

Adding hold-support for a NEW agent category (a fourth `HoldCategory`, and
beyond) is a registration, not a change to the dispatcher in
`orders_held.py`. To wire one up end to end:

  1. Add a member to `HoldCategory` in `order_hold.py` (e.g. `MY_AGENT`).
  2. Wherever your agent decides to hold instead of fire, call
     `order_hold_gate.record_held_order(category=HoldCategory.MY_AGENT, ...)`.
  3. Write a release function with the shape
     `async def release_my_agent_hold(order_id: int, actor: str) -> dict`,
     returning `{"ok": bool, "reason": str, "status": str}`. Reuse whichever
     existing release function's SHAPE matches what your hold represents:
       - `release_held_order`'s pattern (re-check the live position + a
         fresh quote before placing a NEW close order) if your category
         means "place something new on release".
       - `release_repeated_rejection_hold`'s pattern (resume `chase_order`
         with the row's own already-persisted fields; no position/price
         pre-check for plain OPEN orders, but a close-intent row DOES get
         re-verified against the current position before resuming — see
         that function's own docstring, P1 fix 2026-10) if your category
         means "resume something already in flight".
  4. Register it in `_RELEASE_HANDLERS` below, keyed by
     `HoldCategory.MY_AGENT.value`. No route code to touch — the
     `/api/orders/held/{id}/release` route (`orders_held.py`) dispatches
     purely through `get_release_handler()`.

  IMPORTANT: a category you forget to register in `_RELEASE_HANDLERS`
  silently falls through to `_DEFAULT_RELEASE_HANDLER`
  (`release_held_order`) on release — which applies CLOSE semantics (the
  `position_matches` check, and `intent="close"` on the resumed order).
  That is correct only for `EXPIRY_CLOSE`-shaped holds. If your new
  category's hold does not represent "close an existing position", it
  MUST be registered, or release will silently misbehave.

  IMPORTANT: `order_hold_gate.record_held_order` hardcodes
  `engine="live"` / `mode="live"` on the row it writes. A category whose agent can run in
  paper/sim/replay/shadow mode must NOT use `record_held_order` as-is for
  its hold — doing so creates a live-mode row, and releasing it later
  places a REAL broker order. The mode-gate invariant that guarded this
  (originally in `_fire_template_attach_on_fill`, now removed with the
  Bracket/Template/GTT subsystem, 2026-11, see docs/reference/orders-chase.md) still applies to
  any future live-placing hook. Such a category needs its
  own hold-recording path that threads the agent's real mode through.
"""
from backend.shared.helpers.tasks import spawn_retained
from datetime import datetime, timezone
from typing import Callable

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.order_pool import run_order
from backend.api.algo.order_hold import HoldCategory, parse_hold_record, release_price
from backend.api.algo.order_release_gate import closed_exchange_reason

logger = get_logger(__name__)


def position_matches(side: str, expected_qty: int, net_qty: int) -> tuple[bool, str]:
    """A SELL close needs the account still net LONG by AT LEAST
    expected_qty; a BUY close needs it still net SHORT by at least
    expected_qty — sign + magnitude, not exact equality.

    2026-11-23 fix (Part C's own Done-when criterion exposed this):
    `release_held_order()` is the generic release path for EVERY
    category that falls through to it, including `HoldCategory.
    EXPIRY_CLOSE` — and an MCX expiry-close hold's `expected_qty` (the
    row's own `quantity`) is the NETTING RESIDUAL
    (`ExpiryEngine.close_positions()` stages `qty=abs(pos.residual_
    qty)`, not the gross symbol quantity). A leg long 2 contracts that
    nets 1 away against another leg still shows net=2 at the broker;
    the OLD exact-equality check (`net_qty == want`) refused this
    legitimate release every time, for ANY partially-netted leg —
    auto-release (this fix) and a manual operator click alike. This
    mirrors the sign+magnitude rule `_verify_close_still_valid` (this
    module) already implements for the OTHER release path
    (`release_repeated_rejection_hold`) — same rule, same reasoning:
    an operator adding to the position (net grows larger, same sign)
    must not refuse a legitimate close either.
    """
    if side.upper() == "SELL":
        if net_qty > 0 and net_qty >= expected_qty:
            return True, "ok"
        want_desc = f">= {expected_qty} (long)"
    else:
        if net_qty < 0 and abs(net_qty) >= expected_qty:
            return True, "ok"
        want_desc = f"<= {-expected_qty} (short)"
    return False, f"position changed: net {net_qty}, expected {want_desc}"


def _find_net_qty(positions: dict, symbol: str, exchange: str) -> int | None:
    rows = (positions or {}).get("net") or []
    for r in rows:
        if str(r.get("tradingsymbol", "")).upper() == symbol.upper() \
                and str(r.get("exchange", "")).upper() == exchange.upper():
            return int(r.get("quantity") or 0)
    return 0


def _positions_net_rows_from_dfs(dfs) -> list[dict]:
    """Convert `broker_apis.fetch_positions()`'s `list[DataFrame]` result —
    already normalised to CONTRACTS via `_annotate_lot_size` (Kite ships
    MCX/NCO intraday `quantity` in LOTS; NFO/equity in contracts already) —
    into the same `{"net": [...]}` row-dict shape `_find_net_qty` expects
    from a raw `broker.positions()` call.

    This is the C1/MCX fix: `release_held_order` used to compare
    `row.quantity` (already contracts, since it was recorded via
    `ExpiryEngine._fetch_option_positions` → `broker_apis.fetch_positions()`)
    against a RAW `broker.positions()` call, where Kite reports MCX
    quantity in LOTS. Routing through the same normalised fetch here puts
    both sides of `position_matches` in the SAME unit (contracts) — see
    docs/reference/orders-chase.md's "Option qty vs lot_size" guard.
    """
    rows: list[dict] = []
    for df in (dfs or []):
        if df is None or getattr(df, "empty", True):
            continue
        for rec in df.to_dict("records"):
            rows.append({
                "tradingsymbol": rec.get("tradingsymbol", ""),
                "exchange": rec.get("exchange", ""),
                "quantity": rec.get("quantity", 0),
            })
    return rows


def _positions_data_unreliable(dfs) -> bool:
    """True when any per-account frame returned by
    `broker_apis.fetch_positions()` is a degraded/stale substitute
    (circuit-breaker open, Dhan interval-skip throttle, or a genuine
    fetch failure) rather than a fresh broker read.

    Release must fail closed on a degraded read — comparing a held
    order's quantity against a last-known-good (possibly minutes-old)
    substitute frame instead of the live broker position would defeat
    the whole point of the position-match check.
    """
    if dfs is None:
        return True
    for df in dfs:
        if df is None:
            continue
        attrs = getattr(df, "attrs", {}) or {}
        if attrs.get("stale") or attrs.get("fetch_failed") \
                or attrs.get("circuit_open") or attrs.get("interval_skipped"):
            return True
    return False


def _chase_level_from_price_policy(price_policy: str | None) -> str:
    """Map a held row's `hold_json["price_policy"]` tag (e.g. `"CHASE_HIGH"`,
    the record_held_order/`_ch_hold_on_repeated_rejection` default
    `"CHASE_MED"`, or legacy `"n/a"`) back to the L/M/H level string
    `orders_helpers._live_chase_config` expects.

    P1 fix (2026-10): this is the read side of persisting the ORIGINAL
    chase's aggressiveness across a hold/release cycle — see
    `ChaseConfig.level`'s docstring (chase.py) and
    `_live_chase_config`'s `cfg.level = a` line (orders_helpers.py) for
    the write side. Unknown, missing, or legacy (`"n/a"`) tags fall back
    to `"med"` — the exact tuple every release path hardcoded before this
    fix — so a row held before this change, or one whose hold was never
    told a level (e.g. expiry-close's own fixed engine cfg), keeps
    today's resumed-chase behaviour unchanged.
    """
    if not price_policy:
        return "med"
    tag = price_policy.strip().upper()
    if tag.startswith("CHASE_"):
        tag = tag[len("CHASE_"):]
    tag = tag.lower()
    return tag if tag in ("low", "med", "high") else "med"


async def _resolve_resumed_chase_agent_id(row_agent_id: "int | None") -> "int | None":
    """Collapse the "manual" sentinel agent id to `None` before threading
    `agent_id` into a resumed `chase_order()` call.

    P1 fix (2026-10): a manually-placed order's `AlgoOrder.agent_id` is
    NOT None — it's the real id of the synthetic "manual" Agent row
    (`MANUAL_AGENT`, resolved via `get_agent_id_by_slug("manual")`).
    `alert_utils._classify_order_origin_label()` treats
    `agent_id is not None` as "this is an agent-fired order", so passing
    the row's own `agent_id` straight through (what both release
    functions below used to do) mislabeled a held-then-released-then-
    failed MANUAL order as `[Agent]` in its failure alert. The
    ticket-chase spawn point (`orders_helpers.py`) never has this bug
    because it simply never passes `agent_id=` at all for a manual
    order. This helper restores that same "manual -> None" semantic for
    the two RESUME paths, which — unlike fresh placement — only have the
    row's already-persisted `agent_id` to go on.
    """
    if row_agent_id is None:
        return None
    try:
        from backend.api.algo.agent_engine import get_agent_id_by_slug
        manual_aid = await get_agent_id_by_slug("manual")
    except Exception as e:
        logger.warning(f"[RELEASE] manual-agent-id lookup failed: {e}")
        return row_agent_id
    return None if (manual_aid is not None and row_agent_id == manual_aid) else row_agent_id


async def _verify_close_still_valid_with_net(
    account: str, symbol: str, exchange: str, side: str, remaining_qty: int,
) -> tuple[bool, str, "int | None"]:
    """Shared position lookup backing `_verify_close_still_valid()`, plus
    the observed NET quantity so a caller can tell "the position is
    genuinely flat" apart from "the position no longer supports this
    close for some other reason (wrong sign, stale/unreliable data)".

    G2 fix (audit-2, 2026-12): added so
    `_verify_stuck_open_resume()` (below) can distinguish a flat position
    (auto-resolve) from any other mismatch (refuse and alert) without a
    second, independent broker round-trip or a second copy of this sign
    + magnitude rule. `_verify_close_still_valid()` is now a thin wrapper
    around this function and its own (bool, str) contract — including its
    exact reason strings — is unchanged; see that function's docstring
    for the full rationale this helper implements.

    @returns (ok, reason, net). `net` is `None` whenever no fresh net
    quantity was actually observed — the vacuous `remaining_qty <= 0`
    short-circuit (nothing was fetched) and the two fail-closed branches
    (fetch exception, stale/unreliable data) all return `None` here, so a
    caller can never read a provisional/fabricated net value off a
    degraded read. Only a confirmed-fresh read ever sets a real `net`
    value, matching the fail-closed comment on `_release_verify_position`
    above ("a genuinely-stale '0' can never masquerade as settled").
    """
    if remaining_qty <= 0:
        return True, "nothing remaining to close", None
    try:
        from backend.api.algo.account_positions import fetch_account_positions
        pos_dfs = await run_order(fetch_account_positions, account)
    except Exception as e:
        return False, f"position check failed: {e}", None
    if _positions_data_unreliable(pos_dfs):
        return False, "position check failed: positions data stale or unavailable", None
    positions = {"net": _positions_net_rows_from_dfs(pos_dfs)}
    net = _find_net_qty(positions, symbol, exchange)
    side_upper = (side or "").upper()
    if side_upper == "SELL" and net > 0 and remaining_qty <= net:
        return True, "ok", net
    if side_upper == "BUY" and net < 0 and remaining_qty <= abs(net):
        return True, "ok", net
    return False, (
        f"position no longer supports close: net={net}, "
        f"remaining={remaining_qty}, side={side_upper}"
    ), net


async def _verify_close_still_valid(
    account: str, symbol: str, exchange: str, side: str, remaining_qty: int,
) -> tuple[bool, str]:
    """Re-verify a HELD row's claimed `intent="close"` against the broker's
    CURRENT position immediately before resuming its chase on release.

    P1 fix (2026-10): `release_repeated_rejection_hold` used to resume a
    close-intent chase purely from the row's own already-persisted fields
    with no fresh check at all. A repeated-rejection hold can sit for
    hours awaiting operator review; a plausible operator response during
    that window is to flatten the position some other way. Resuming on
    release without re-checking would then place a FRESH opening order
    (wrong direction) with NO size cap, since `intent="close"` also
    bypasses the 50-lot adapter ceiling.

    Deliberately reuses THIS module's own `_positions_data_unreliable` /
    `_positions_net_rows_from_dfs` / `_find_net_qty` helpers — the same
    normalised-contracts, fail-closed-on-stale-data pipeline
    `release_held_order` already runs for its own position check — rather
    than `orders_place.py`'s `_verify_close_intent`, which has no
    staleness guard against a last-known-good substitute frame (exactly
    the gap this fix needs to close) and would silently verify "ok"
    against stale data.

    Sign + magnitude only (not exact equality): a SELL-close is valid
    while the account is still net LONG by at least `remaining_qty`; a
    BUY-close is valid while still net SHORT by at least `remaining_qty`.
    An operator adding to the position (making it net larger, same sign)
    must not refuse a legitimate resume.

    @returns (ok, reason). `remaining_qty <= 0` (fully filled already,
    nothing left to resume) is vacuously True.

    G2 fix (audit-2, 2026-12): now a thin wrapper around
    `_verify_close_still_valid_with_net()` — this function's own (bool,
    str) contract, including every reason string, is byte-for-byte
    unchanged; only the implementation moved so the stuck-OPEN deferred
    retry below can also read the observed net quantity.
    """
    ok, reason, _net = await _verify_close_still_valid_with_net(
        account, symbol, exchange, side, remaining_qty,
    )
    return ok, reason


async def _release_settle_flat(s, row, order_id: int, actor: str) -> dict:
    """Auto-resolve a HELD row whose position is confirmed genuinely flat.

    2026-11-24 fix (audit finding #12): `position_matches` returns the
    identical "not ok" shape whether the account is genuinely flat
    (net==0 — settled/closed by some other path) or merely
    mismatched-but-nonzero (ambiguous — keep retrying). This distinguishes
    "nothing left to close, done" from "still unclear" so a settled-flat
    row stops being retried forever, with one alert only.

    Known, accepted interaction: marking the row CANCELLED makes it match
    `_al_agent_close_recently_cancelled_this_session`'s discriminator
    (status=='CANCELLED' AND broker_order_id==''), the same shape an
    explicit operator cancel leaves. A leg that settles flat then
    genuinely re-opens a position later the SAME session would have a
    fresh restage suppressed as if the operator had cancelled it — rare,
    and strictly better than retrying a confirmed-dead row forever.
    """
    row.status = "CANCELLED"
    row.hold_json = None
    row.detail = (
        f"{row.detail or ''} · auto-resolved by auto-release at "
        f"{datetime.now(timezone.utc).isoformat()}: position "
        f"already flat/settled — nothing to close"
    )
    await s.commit()
    from backend.api.algo.order_events import write_event
    await write_event(
        order_id, "released",
        f"Auto-resolved: {row.symbol} position already flat/"
        f"settled — hold closed, nothing to close",
        {"actor": actor, "reason": "settled_flat"},
    )
    logger.info(
        f"[RELEASE] order {order_id} ({row.symbol}, {row.account}) "
        f"auto-resolved — position already flat/settled"
    )
    return {
        "ok": False, "status": "CANCELLED",
        "reason": "position already flat/settled — hold resolved",
    }


async def _stuck_open_pre_resume_alert(
    row_id: int, account: str, symbol: str, exchange: str, side: str,
    remaining: int, error: str, *, source: str = "auto-release-stuck-open",
) -> None:
    """Fire one `send_order_failure_alert` for a pre-resume position-check
    outcome (flat auto-resolve or a refused resume) on a close-intent
    chase being resumed after sitting unresolved for a while.
    Factored out of `_verify_stuck_open_resume()` to keep that function's
    own branching simple for the CC gate. Swallows its own failure — an
    alerting hiccup must never be mistaken for the underlying check's own
    outcome, which has already been decided and (for the flat case)
    already committed by the time this runs.

    P1-1 fix (iteration-3 audit, 2026-12): added the `source` kwarg —
    default unchanged, so the stuck-OPEN sweep's own existing alert
    `source` value is byte-for-byte identical to before this fix — so
    `_verify_close_resume_after_fill_reconcile()` (the HALT-deferred
    restart-recovery sibling check, below) can reuse this exact alert
    helper under its own distinct source tag instead of duplicating it.
    """
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=account, symbol=symbol, exchange=exchange,
            side=side, qty=remaining, mode="live",
            source=source,
            error=error, bypass_gates=True,
        )
    except Exception as alert_exc:
        logger.warning(
            "[RELEASE] order %s (%s): pre-resume-check alert itself "
            "failed: %s", row_id, source, alert_exc,
        )


async def _verify_stuck_open_resume(row_id: int, actor: str) -> str:
    """Re-verify a stuck-OPEN row's claimed close-intent against the
    broker's CURRENT position immediately before the deferred stuck-OPEN
    retry sweep resumes its chase (G2 fix, audit-2, 2026-12).

    The residual this closes: `_chase_released()` (via
    `background.py:_stuck_open_retry_chase()`) used to go straight to
    `chase_order(..., intent="close")` with the row's own already-
    persisted quantity and NO fresh position check at all — a
    PRE-EXISTING gap also present in `release_held_order()`'s own
    IMMEDIATE path, but one G1's own HALT fix widened materially for
    THIS deferred path: a stuck-OPEN row can now sit unresolved for the
    full duration of a HALT episode (potentially hours), a process
    restart, or simply several sweep passes, before this retry ever
    fires — during which the live position can genuinely change
    underneath it (e.g. an operator halts live trading, then flattens or
    reverses the position directly in the broker's own app, then lifts
    HALT). `release_held_order()`'s own immediate fire-and-forget call
    is NOT widened the same way — it fires within seconds of a position
    check `_release_verify_position()` already ran moments earlier — so
    it is deliberately left untouched; see that call site for the
    narrower, already-covered exposure.

    Reuses `_verify_close_still_valid_with_net()` — the SAME sign +
    magnitude + fail-closed-on-stale-data rule `release_repeated_
    rejection_hold()` already applies to this exact "resume a close-
    intent chase after sitting held/stuck for a while" shape — rather
    than reimplementing it. The one addition over `_verify_close_still_
    valid()`'s own (bool, str) contract: this function also reads the
    observed NET quantity, so a position confirmed genuinely flat
    (net == 0, from a FRESH read — never a stale/unreliable one) can be
    auto-resolved via `_release_settle_flat()` — the identical
    auto-resolve `release_held_order()`'s own `_release_verify_position()`
    already uses for the identical "nothing left to close" shape —
    instead of being refused forever as an unexplained mismatch.

    Returns one of:
      - `"ok"`: the close is still valid. The caller should proceed to
        `_chase_released()` exactly as before this fix.
      - `"flat"`: the position was confirmed genuinely flat on a fresh
        read. The row has already been auto-resolved to CANCELLED (via
        `_release_settle_flat()`, committed) and ONE alert has already
        been sent. The caller must NOT call `_chase_released()`.
      - `"fail"`: the position check itself failed (stale/unreliable
        data, a fetch exception), or a fresh read shows the position no
        longer supports this close for a reason OTHER than being flat
        (wrong sign, insufficient remaining magnitude). ONE alert has
        already been sent; the row is left exactly as found (still
        OPEN, unresolved) for manual review. The caller must NOT call
        `_chase_released()`.
      - `"skip"`: a benign race — the row is no longer `status == "OPEN"`
        with an empty `broker_order_id`, or a real chase is already
        active for it, by the time this ran (someone/something else
        already acted on it between the sweep's own SELECT and this
        re-check). No alert, no mutation. The caller must NOT call
        `_chase_released()`.

    Re-selects the row with `.with_for_update()` — the same lock-then-
    re-check convention every other release function in this module
    uses — so a concurrent chase or reconcile that just picked the row
    up cannot be raced into a CANCEL by the flat-auto-resolve branch.
    """
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from sqlalchemy import select
    from backend.api.algo.kill_intent import must_not_resume

    async with async_session() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == row_id)
                               .with_for_update())).scalar_one_or_none()
        if row is None or row.status != "OPEN" or bool(row.broker_order_id) \
                or must_not_resume(row):
            logger.info(
                "[RELEASE] stuck-OPEN order %s: no longer eligible for the "
                "deferred-retry pre-resume check (status=%s) — someone "
                "else already acted on it; skipping this retry",
                row_id, getattr(row, "status", "<missing>"),
            )
            return "skip"

        account, symbol, exchange = row.account, row.symbol, row.exchange
        side = row.transaction_type
        remaining = int(row.quantity) - int(row.filled_quantity or 0)
        ok, reason, net = await _verify_close_still_valid_with_net(
            account, symbol, exchange, side, remaining,
        )
        if ok:
            return "ok"

        if net == 0:
            await _release_settle_flat(s, row, row_id, actor)
            verdict = "flat"
            error = (
                f"stuck-OPEN order {row_id} auto-resolved on deferred "
                f"retry: position was already flat/settled before the "
                f"close could be resumed — nothing to close"
            )
        else:
            logger.warning(
                "[RELEASE] stuck-OPEN order %s: refusing deferred-retry "
                "resume — %s", row_id, reason,
            )
            verdict = "fail"
            error = (
                f"stuck-OPEN order {row_id}: refused to resume close-"
                f"intent chase on deferred retry — {reason}"
            )

    await _stuck_open_pre_resume_alert(
        row_id, account, symbol, exchange, side, remaining, error,
    )
    return verdict


async def _verify_close_resume_after_fill_reconcile(
    row_id: int, account: str, symbol: str, exchange: str, side: str,
    remaining_qty: int, *, source: str,
) -> str:
    """P1-1 fix (iteration-3 audit, 2026-12) — the restart-recovery
    sibling of `_verify_stuck_open_resume()` above, for a HALT-deferred
    live chase row being resumed by `background.
    _recover_halt_deferred_live_chases_once()` (via
    `_recover_one_live_chase_row(..., verify_close_before_resume=True)`).

    The residual this closes: that resume path used to go straight from
    `_recover_chase_already_filled()` (which reconciles the row's true
    fill state and cancels any still-resting broker order) to
    `chase_order(..., intent=row.intent)` with NO fresh position check
    at all. A HALT-deferred row can sit unresolved for the full duration
    of a HALT episode (potentially hours), a process restart, or several
    sweep passes, before this retry ever fires — during which the live
    position can genuinely change underneath it (an operator halts live
    trading, then flattens or reverses the position directly in the
    broker's own app, then lifts HALT). Resuming a stale `intent="close"`
    chase unconditionally would then place a FRESH, uncapped order in
    the wrong direction, since `intent="close"` bypasses both the G2
    fat-finger/lot-cap guard and the 50-lot adapter ceiling.

    `_verify_stuck_open_resume()` (above) cannot be reused directly at
    this call site: its own eligibility gate treats ANY row with a
    non-empty `broker_order_id` as a benign "skip" — correct for the
    stuck-OPEN sweep, whose own detector (`detail LIKE '%released by
    %'`, `broker_order_id==""`) guarantees no broker order was ever
    placed for that row. A HALT-deferred row is selected on
    `next_attempt_at IS NOT NULL`, and `chase.py`'s own `_ch_apply_
    broker_sync_fields()` writes `next_attempt_at` with `broker_order_id`
    on every placement (a chased row is also marked before its first) — so
    always HAS a (now-reconciled/cancelled) resting broker order, and
    `_verify_stuck_open_resume()` would silently "skip" — never actually
    re-verify — nearly every one of them.

    Caller contract: `remaining_qty` MUST already reflect `_recover_
    chase_already_filled()`'s own post-reconcile already-filled figure
    (`row.quantity - already_filled`) — never the DB's raw
    `filled_quantity` column directly, which can lag a resting order's
    real fill state across a HALT/restart window. This is why the check
    is placed AFTER that reconcile call, not before it — see
    `_recover_one_live_chase_row()`'s own call site.

    Reuses `_verify_close_still_valid_with_net()` — the identical sign +
    magnitude + fail-closed-on-stale-data rule every other close-resume
    path in this module already applies — and `_stuck_open_pre_resume_
    alert()` for the one alert on a non-"ok" outcome.

    Returns one of:
      - `"ok"`: the close is still valid (or nothing remains to close —
        `remaining_qty <= 0`). The caller should proceed to relaunch
        `chase_order()`, exactly as before this fix.
      - `"flat"`: a FRESH read shows the position genuinely flat
        (net == 0). ONE alert has already been sent. Unlike
        `_verify_stuck_open_resume()`'s own "flat" branch, this does
        NOT mark the row CANCELLED: by the time this runs, `_recover_
        chase_already_filled()` has already cancelled/reconciled any
        resting broker order for THIS row, so there is nothing left to
        orphan by leaving the row as-is — it is simply left OPEN, for
        `_task_order_poll`'s ordinary reconcile sweep to carry it to a
        terminal status from broker truth, same as any other left-OPEN
        row. The caller must NOT relaunch `chase_order()`.
      - `"fail"`: the position check itself failed (stale/unreliable
        data, a fetch exception), or a fresh read shows the position no
        longer supports this close for a reason OTHER than being flat
        (wrong sign, insufficient remaining magnitude). ONE alert has
        already been sent; the row is left exactly as found (OPEN) for
        manual review. The caller must NOT relaunch `chase_order()`.

    Never returns `"skip"` — eligibility (row still OPEN/live, not
    already chase-active, not resolved by something else in the
    meantime) is the CALLER's own responsibility, already re-checked by
    `_recover_halt_deferred_live_chases_once()`'s loop before
    `_recover_one_live_chase_row()` is ever reached. Only applies to a
    close-intent row — an open-intent resume has no equivalent "is this
    still a valid close" question (same convention `release_repeated_
    rejection_hold()` already uses for this same intent gate); gating on
    `row.intent == "close"` is the CALLER's responsibility too, not this
    function's.
    """
    if remaining_qty <= 0:
        return "ok"
    ok, reason, net = await _verify_close_still_valid_with_net(
        account, symbol, exchange, side, remaining_qty,
    )
    if ok:
        return "ok"

    verdict = "flat" if net == 0 else "fail"
    logger.warning(
        "[CHASE-RECOVERY] order %s (%s): refusing post-HALT resume — %s",
        row_id, source, reason,
    )
    error = (
        f"order {row_id} ({source}): refused to resume close-intent "
        f"chase after a HALT-deferred restart recovery — {reason}"
    )
    await _stuck_open_pre_resume_alert(
        row_id, account, symbol, exchange, side, remaining_qty, error,
        source=source,
    )
    return verdict


async def _release_verify_position(s, row, order_id: int, actor: str) -> "dict | None":
    """Re-check the live position for a HELD close-intent row.

    Returns an early-return result dict when release must stop here
    (data unreliable, position mismatched, or settled-flat auto-resolve).
    Returns None when the position check passed and release should proceed.
    """
    # Normalised fetch (contracts, not raw Kite lots for MCX/NCO) — see
    # `_positions_net_rows_from_dfs`'s docstring for why a raw
    # `broker.positions()` call must never feed this comparison.
    from backend.api.algo.account_positions import fetch_account_positions
    pos_dfs = await run_order(fetch_account_positions, row.account)
    if _positions_data_unreliable(pos_dfs):
        return {
            "ok": False,
            "reason": "position check failed: positions data stale or unavailable",
            "status": "HELD",
        }
    positions = {"net": _positions_net_rows_from_dfs(pos_dfs)}
    net = _find_net_qty(positions, row.symbol, row.exchange)
    ok, why = position_matches(row.transaction_type, int(row.quantity), net or 0)
    if ok:
        return None
    # `_positions_data_unreliable` already returned above on a degraded/stale
    # fetch: this runs on a CONFIRMED-fresh read, so a stale "0" never reads as settled.
    if (net or 0) == 0:
        return await _release_settle_flat(s, row, order_id, actor)
    from backend.api.algo.expiry_stale_hold import shrink_or_refuse  # D5
    return await shrink_or_refuse(row, net, why)


async def _release_verify_price(broker, row) -> "tuple[bool, float | None, str]":
    """Fetch a fresh quote and run it through the release-price check."""
    from backend.api.routes.orders_helpers import _ensure_tick_index, _TICK_INDEX

    key = f"{row.exchange}:{row.symbol}"
    from backend.api.algo.chase_quote_source import market_quote  # D2
    quote = await run_order(market_quote, [key], broker)
    q = quote.get(key) or {}
    depth = q.get("depth") or {}
    bid = (depth.get("buy") or [{}])[0].get("price")
    ask = (depth.get("sell") or [{}])[0].get("price")
    await _ensure_tick_index()
    from backend.api.algo.chase_intrinsic_bound import release_on_intrinsic, release_tick  # #111, #119
    tick = release_tick(row, _TICK_INDEX.get((row.exchange.upper(), row.symbol.upper()), 0.0))
    res = release_price(
        bid, ask, q.get("last_price"), tick,
        float(q.get("lower_circuit_limit") or 0),
        float(q.get("upper_circuit_limit") or 0) or 1e12,
    )
    return await run_order(release_on_intrinsic, row, broker, tick, res)


async def release_held_order(order_id: int, actor: str) -> dict:
    """Return {'ok': bool, 'reason': str, 'status': str}. Sends and chases only when all checks pass.

    F1 fix (audit-1, 2026-12): HALT (`execution.halt_live_trading`) is
    checked FIRST, before any broker-facing work (even before the row
    is fetched) — same `is_prod_branch()` + `get_bool_fresh()`
    read-through convention `actions.py:execute()` and the ticket/basket
    gates already use, reused here, not reinvented. HALT is a PAUSE, not
    an abort: the row stays HELD (never cancelled), and the caller
    (`_agent_close_auto_release_sweep_once()` for the auto-release sweep,
    the manual `/api/orders/held/{id}/release` route for an operator
    click) sees `{"ok": False, "status": "HELD", ...}` — the exact same
    shape either caller already treats as "not released yet, try again
    later", so a halt-blocked release is retried at the next sweep pass
    (or by the operator clicking again) rather than being treated as a
    terminal failure.
    """
    from backend.shared.helpers.utils import is_prod_branch
    if is_prod_branch():
        from backend.shared.helpers.settings import get_bool_fresh
        if await get_bool_fresh("execution.halt_live_trading", False):
            logger.info(
                f"[HALT] order {order_id}: release refused — "
                f"halt_live_trading is on (row stays HELD)"
            )
            return {
                "ok": False, "reason": "halt_live_trading is on",
                "status": "HELD",
            }

    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from sqlalchemy import select
    from backend.brokers import get_broker

    async with async_session() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == order_id)
                               .with_for_update())).scalar_one_or_none()
        if row is None:
            return {"ok": False, "reason": "order not found", "status": ""}
        if row.status != "HELD":
            return {"ok": False, "reason": f"order is {row.status}, not HELD", "status": row.status}
        _closed = await closed_exchange_reason(row.exchange, row.symbol)  # GAP-15
        if _closed:
            return {"ok": False, "reason": _closed, "status": "HELD"}
        rec = parse_hold_record(row.hold_json) or {}
        # R3 audit fix (2026-11-29): only EXPIRY_CLOSE holds get a bounded
        # auto-release deadline; AGENT_CLOSE has its own timeout semantics.
        is_expiry_close_release = rec.get("category") == HoldCategory.EXPIRY_CLOSE.value

        try:
            broker = get_broker(row.account)
            pos_result = await _release_verify_position(s, row, order_id, actor)
            if pos_result is not None:
                return pos_result
            from backend.api.algo.profit_hold import release_block  # #223: resting order
            if why := await release_block(row, rec):
                return {"ok": False, "reason": why, "status": "HELD"}

            ok, price, why = await _release_verify_price(broker, row)
            if not ok:
                return {"ok": False, "reason": f"price check failed: {why}", "status": "HELD"}
        except Exception as e:
            logger.error(f"[RELEASE] check failed for order {order_id}: {e}")
            return {"ok": False, "reason": f"broker check failed: {e}", "status": "HELD"}

        # 2026-11-29 fix (audit finding R4): mark chase-active BEFORE
        # committing status="OPEN" — the exact same race
        # `release_repeated_rejection_hold` already guards against (see
        # that function's own comment, a few lines below in this file):
        # without this, the row sits OPEN with its old (already-cleared)
        # broker_order_id, visible to the ~3s `/chases/active` reconcile
        # sweep, for the window between THIS commit and `_chase_released`'s
        # own `chase_order()` call actually starting (which is what
        # normally marks it active). If that sweep runs in the gap it can
        # flip the row back to a final REJECTED, and the resumed chase's
        # own `_sync_algo_order_id` then aborts with a false CRITICAL this
        # mechanism exists to prevent.
        from backend.api.algo.chase import _ch_mark_chase_active
        _ch_mark_chase_active(row.id)

        row.status = "OPEN"
        # Clear hold_json alongside the status change, matching the sibling
        # release path (release_repeated_rejection_hold) — release_template_exit
        # was removed, T3.1, 2026-11.
        # orders_held.py's list_held query matches `status == "HELD" OR
        # hold_json IS NOT NULL` — leaving hold_json populated here left a
        # released expiry-close row stuck in HeldOrdersCard forever, and both
        # Release and Cancel on it then 409'd ("not HELD").
        row.hold_json = None
        row.detail = f"{row.detail or ''} · released by {actor} at {datetime.now(timezone.utc).isoformat()}"
        await s.commit()
        account, symbol, exchange = row.account, row.symbol, row.exchange
        side, qty, product, row_id = row.transaction_type, int(row.quantity), row.product, row.id
        row_agent_id = getattr(row, "agent_id", None)
        # P1 fix (2026-10): resume at the chase tier the row was originally
        # held/placed with (see `_chase_level_from_price_policy`'s docstring)
        # instead of a hardcoded MED tuple.
        chase_level = _chase_level_from_price_policy(rec.get("price_policy"))

    # P1 fix (2026-10): collapse the "manual" sentinel agent id to None
    # before resuming the chase, so a released MANUAL order's eventual
    # failure alert says [Manual], not [Agent] — see
    # `_resolve_resumed_chase_agent_id`'s docstring.
    agent_id = await _resolve_resumed_chase_agent_id(row_agent_id)

    from backend.api.algo.order_events import write_event
    await write_event(row_id, "released", f"Released by {actor}: {side} {qty} {symbol}", {"actor": actor})

    spawn_retained(_chase_released(
        row_id, account, symbol, exchange, side, qty, product, chase_level,
        agent_id=agent_id, rejection_hold_eligible=is_expiry_close_release,
    ))
    logger.info(f"[RELEASE] order {row_id} released by {actor}")
    return {"ok": True, "reason": "released; chasing", "status": "OPEN"}


async def _release_chase_halt_blocks(row_id: int) -> bool:
    """Fresh HALT read-through for `_chase_released()`'s own broker-facing
    call, same `is_prod_branch()` + `get_bool_fresh()` convention
    `release_held_order()`/`release_repeated_rejection_hold()` already use
    above. Factored into its own function (kept tiny on purpose, for the
    cyclomatic-complexity gate) so `_chase_released()`'s own branching
    stays easy to read.

    G1 fix (audit-2, 2026-12): `_recover_stuck_open_agent_close_rows()`
    (`backend/api/background.py`) calls `_chase_released()` DIRECTLY — it
    never goes through either of the two higher-level functions above, so
    their own HALT checks never ran for that sibling retry path. Gating
    HERE, inside the one function BOTH live callers of `_chase_released()`
    converge on (`release_held_order()` via its
    `asyncio.create_task(_chase_released(...))`, and the stuck-OPEN sweep
    directly), closes the gap for both of those paths and is future-proof
    against any later caller of `_chase_released()` too.

    (`release_repeated_rejection_hold()` spawns the sibling
    `_resume_chase_after_hold()` instead — a DIFFERENT function — and
    already has its own HALT check at its own entry point with no known
    direct-call bypass, so it is out of this fix's scope; see
    `_resume_chase_after_hold()`'s OWN docstring for that function's
    explicit scope note.)

    Returns True (and logs once) when HALT is on, prod branch only; False
    otherwise, including on a non-prod branch (which never even reads the
    flag, matching every other HALT check in this module).
    """
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        return False
    from backend.shared.helpers.settings import get_bool_fresh
    if not await get_bool_fresh("execution.halt_live_trading", False):
        return False
    logger.info(
        f"[HALT] order {row_id}: release-chase refused — halt_live_trading "
        f"is on (row left exactly as the caller found it; the stuck-OPEN "
        f"sweep retries it again once halt lifts)"
    )
    return True


async def _chase_released(row_id, account, symbol, exchange, side, qty, product,
                          level: str = "med", agent_id: "int | None" = None,
                          rejection_hold_eligible: bool = False) -> "str | None":
    """Resume/place the chase for a released close-intent row.

    Returns `"halt_blocked"` when HALT refused the broker-facing call
    (G1 fix, audit-2, 2026-12) so a caller that cares — currently only
    `background.py:_recover_stuck_open_agent_close_rows()`'s own wrapper —
    can tell "refused by halt, retry me again later" apart from "genuinely
    attempted" (including a swallowed `chase_order()` exception, which
    still returns `None` — unchanged prior behaviour: this function never
    raises out to its caller either way). `release_held_order()` fires this
    as a bare fire-and-forget task and does not read the return value,
    which is unaffected by this change.
    """
    from backend.api.algo.chase import chase_order, _ch_mark_chase_inactive
    from backend.api.routes.orders_helpers import _live_chase_config
    # P1 fix (2026-10): was a hardcoded MED tuple regardless of `level` —
    # now goes through the SAME single source of truth every other
    # chase-starting path uses (`orders_helpers._live_chase_config`),
    # collapsing a third independent copy of the L/M/H tier table.
    cfg = _live_chase_config(level, intent="close", product=product)
    cfg.exchange = exchange
    # R3 audit fix (2026-11-29): bound the SECONDARY repeated-rejection
    # hold this resumed chase may fall into
    # (`chase.py:_ch_hold_on_repeated_rejection`) with a real auto-release
    # deadline — ONLY for the EXPIRY_CLOSE release path (`rejection_hold_
    # eligible`, set by `release_held_order` from the row's own
    # `hold_json["category"]`). A resolver failure degrades to no
    # deadline (the exact prior behaviour) and never blocks the resumed
    # chase itself.
    if rejection_hold_eligible:
        try:
            from backend.api.algo.expiry import _resolve_exchange_close_utc
            from backend.api.algo.order_hold import EXPIRY_REJECTION_HOLD_RELEASE_POLICY
            cfg.rejection_hold_policy = EXPIRY_REJECTION_HOLD_RELEASE_POLICY
            cfg.rejection_hold_close_time_utc = _resolve_exchange_close_utc(exchange)
        except Exception as e:
            logger.warning(
                f"[RELEASE] rejection-hold close-time resolution failed "
                f"for resumed order {row_id} — secondary repeated-"
                f"rejection hold will have no auto-release deadline if "
                f"it occurs: {e}"
            )
    try:
        # G1 fix (audit-2, 2026-12): the fresh HALT check sits INSIDE this
        # try, right before the broker-facing chase_order() call, so the
        # `finally` below still releases `release_held_order()`'s
        # pre-emptive active-chase mark on the halt-blocked path exactly
        # as it would on a normal or failed attempt — see
        # `_release_chase_halt_blocks()`'s own docstring for why this must
        # never sit above the try/finally.
        if await _release_chase_halt_blocks(row_id):
            return "halt_blocked"
        await chase_order(account=account, symbol=symbol, transaction_type=side,
                          quantity=qty, cfg=cfg, algo_order_id=row_id,
                          agent_id=agent_id)
    except Exception as e:
        logger.error(f"[RELEASE] chase failed for order {row_id}: {e}")
    finally:
        # 2026-11-29 fix (audit finding R4): releases the pre-emptive mark
        # `release_held_order` takes BEFORE this task starts (see that
        # function's own comment) — mirrors `_resume_chase_after_hold`'s
        # identical `finally` below. `chase_order()` itself also marks/
        # unmarks active around its own body (refcounted, so the two marks
        # stack correctly and this one's release here is independent of
        # that). Without this, the pre-emptive mark above would leak
        # forever: `is_chase_active(row_id)` would stay True after this
        # task ends, permanently hiding the row from
        # `_recover_stuck_open_agent_close_rows`'s stuck-OPEN sweep and
        # suppressing its CANCEL_FAILED-stale alert. Safe for the OTHER
        # caller of this function (`background.py:_recover_stuck_open_
        # agent_close_rows`, which does not pre-mark) — `_ch_mark_chase_
        # inactive` on a key with no prior mark is a documented no-op.
        # This release must run on the halt-blocked early return too —
        # which is exactly why that check sits inside this try, not above
        # it (see the G1 comment above).
        _ch_mark_chase_inactive(row_id)
    return None


async def release_repeated_rejection_hold(order_id: int, actor: str) -> dict:
    """Release a chase row held after two consecutive price-shaped
    REJECTED outcomes (`_ch_hold_on_repeated_rejection`, chase.py).

    Unlike `release_held_order` (the expiry-close release path), this
    does NOT assume the held order is a position close: that path's
    `position_matches` check and hardcoded `intent="close"` are correct
    ONLY for expiry-close holds. A repeated-rejection hold can originate
    from a plain OPEN order just as easily as a close, so this reads the
    row's OWN already-persisted `transaction_type` / `quantity` /
    `exchange` / `product` / `intent` (set at original order placement,
    untouched by the hold) and resumes `chase_order()` with those exact
    values — no position/price pre-check for a plain OPEN order, since the
    only reason THAT row was held is "the broker kept rejecting the
    price", not "the position changed underneath it".

    P1 fix (2026-10): a row whose persisted `intent == "close"` IS now
    re-verified against the CURRENT broker position (`_verify_close_still_
    valid`) immediately before resuming, because this hold can sit for
    hours awaiting operator review, and the operator may have flattened
    the position some other way in that window. Resuming unconditionally
    would then place a FRESH opening order (wrong direction) with no size
    cap, since `intent="close"` also bypasses the 50-lot adapter ceiling.
    On a failed re-verification the release is refused (row stays HELD,
    `hold_json` untouched, no chase resumed, operator alerted) instead of
    silently misfiring.

    F1 fix (audit-1, 2026-12): HALT (`execution.halt_live_trading`) is
    checked FIRST, before any broker-facing work — see
    `release_held_order()`'s own docstring immediately above for the
    full rationale (same convention, same "pause, not abort" contract,
    same `{"ok": False, "status": "HELD", ...}` shape the auto-release
    sweep and the manual release route both already treat as "retry
    later").
    """
    from backend.shared.helpers.utils import is_prod_branch
    if is_prod_branch():
        from backend.shared.helpers.settings import get_bool_fresh
        if await get_bool_fresh("execution.halt_live_trading", False):
            logger.info(
                f"[HALT] order {order_id}: release refused — "
                f"halt_live_trading is on (row stays HELD)"
            )
            return {
                "ok": False, "reason": "halt_live_trading is on",
                "status": "HELD",
            }

    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from sqlalchemy import select

    async with async_session() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == order_id)
                               .with_for_update())).scalar_one_or_none()
        if row is None:
            return {"ok": False, "reason": "order not found", "status": ""}
        if row.status != "HELD":
            return {"ok": False, "reason": f"order is {row.status}, not HELD", "status": row.status}
        rec = parse_hold_record(row.hold_json) or {}
        if rec.get("category") != "agent_order":
            return {"ok": False, "reason": "not a repeated-rejection hold", "status": row.status}

        if row.intent == "close":
            remaining = int(row.quantity) - int(row.filled_quantity or 0)
            ok, why = await _verify_close_still_valid(
                row.account, row.symbol, row.exchange, row.transaction_type, remaining,
            )
            if not ok:  # #112 (a): a partly reduced expiry close is cut to the net, not refused
                from backend.api.algo.expiry_stale_hold import shrink_rejection_hold
                ok = await shrink_rejection_hold(row, remaining, _verify_close_still_valid_with_net)
            if not ok:
                logger.warning("[RELEASE] refusing to resume close-intent chase for order %s: %s", order_id, why)
                try:
                    from backend.shared.helpers.alert_utils import send_order_failure_alert
                    send_order_failure_alert(
                        account=row.account, symbol=row.symbol, exchange=row.exchange,
                        side=row.transaction_type, qty=remaining, mode="live", source="release",
                        error=f"refused to resume close-intent chase on release: {why}",
                    )
                except Exception:
                    pass
                return {"ok": False, "reason": f"position check failed: {why}", "status": "HELD"}

        # Mark chase-active BEFORE committing status="OPEN" — otherwise
        # the row sits OPEN with its old rejected broker_order_id, visible
        # to the ~3s /chases/active reconcile sweep, for the window between
        # this commit and _resume_chase_after_hold's chase_order() actually
        # starting (which is what normally marks it active). If that sweep
        # runs in the gap it can flip the row back to a final REJECTED,
        # and the resumed chase's own _sync_algo_order_id then aborts with
        # the exact false-CRITICAL this whole mechanism exists to prevent.
        from backend.api.algo.chase import _ch_mark_chase_active
        _ch_mark_chase_active(row.id)

        row.status = "OPEN"
        row.hold_json = None
        row.detail = (
            f"{row.detail or ''} · released by {actor} at "
            f"{datetime.now(timezone.utc).isoformat()} (resuming chase)"
        )
        await s.commit()
        account, symbol, exchange = row.account, row.symbol, row.exchange
        side, qty, product, row_id = row.transaction_type, int(row.quantity), row.product, row.id
        intent = row.intent or None
        already_filled = int(row.filled_quantity or 0)
        row_agent_id = getattr(row, "agent_id", None)
        # P1 fix (2026-10): resume at the original chase tier (see
        # `_chase_level_from_price_policy`'s docstring), not a hardcoded
        # MED tuple.
        chase_level = _chase_level_from_price_policy(rec.get("price_policy"))

    # P1 fix (2026-10): collapse the "manual" sentinel agent id to None
    # before resuming the chase — see `_resolve_resumed_chase_agent_id`'s
    # docstring.
    agent_id = await _resolve_resumed_chase_agent_id(row_agent_id)

    from backend.api.algo.order_events import write_event
    await write_event(
        row_id, "released",
        f"Released by {actor}: {side} {qty} {symbol} (resuming chase)",
        {"actor": actor},
    )

    spawn_retained(_resume_chase_after_hold(
        row_id, account, symbol, exchange, side, qty, product, intent, already_filled,
        chase_level, agent_id=agent_id,
    ))
    logger.info(f"[RELEASE] repeated-rejection hold {row_id} released by {actor} — resuming chase")
    return {"ok": True, "reason": "released; chasing resumed", "status": "OPEN"}


async def _resume_chase_after_hold(
    row_id, account, symbol, exchange, side, qty, product, intent, already_filled,
    level: str = "med", agent_id: "int | None" = None,
) -> None:
    """G1 scope note (audit-2, 2026-12): unlike `_chase_released()` above,
    this function has no fresh HALT check of its own — it relies entirely
    on `release_repeated_rejection_hold()`'s own HALT check at ITS entry
    point (before this task is ever created), since there is no confirmed
    sibling path that calls `_resume_chase_after_hold()` directly the way
    `background.py:_recover_stuck_open_agent_close_rows()` calls
    `_chase_released()` directly. G1 is scoped to that one confirmed bug.
    If a future caller ever invokes this function directly (bypassing
    `release_repeated_rejection_hold()`), it would need its own HALT gate
    too — not covered here.
    """
    from backend.api.algo.chase import chase_order, _ch_mark_chase_inactive
    from backend.api.routes.orders_helpers import _live_chase_config
    # P1 fix (2026-10): tier from `_live_chase_config` (one L/M/H table), not a MED tuple.
    # D3: an expiry close keeps its close intent and rejection-hold fields through this hold.
    from backend.api.algo.expiry_close_resume import restore_after_hold
    cfg = _live_chase_config(level, intent=intent, product=product)
    cfg.exchange = exchange
    await restore_after_hold(cfg, row_id, exchange)
    try:
        await chase_order(account=account, symbol=symbol, transaction_type=side,
                          quantity=qty, cfg=cfg, algo_order_id=row_id,
                          already_filled=already_filled, agent_id=agent_id)
    except Exception as e:
        logger.error(f"[RELEASE] resume-chase failed for order {row_id}: {e}")
    finally:
        # Releases the pre-emptive mark taken in release_repeated_rejection_hold
        # before this task started. chase_order() itself also marks/unmarks
        # active around its own body (refcounted, so the two marks stack
        # correctly and this one's release here is independent of that).
        _ch_mark_chase_inactive(row_id)


# `release_template_exit` removed (Bracket/Template-GTT removal, T3.1,
# 2026-11) — it called `_fire_template_attach_on_fill`, deleted along
# with `backend/api/algo/template_attach.py`. Confirmed zero live rows
# carry `hold_json.category == "template_exit"` on prod or dev (direct
# DB check), so this release path had no production row to handle at
# removal time.


# ── Release dispatch registry ───────────────────────────────────────────
#
# Keyed by `HoldCategory.value` (the string stored in `hold_json["category"]`
# — see `order_hold.py:hold_record`). The route (`orders_held.py`) looks up
# the handler for a held row's category here instead of an if/elif chain.
#
# The dict below is built once at import time and holds references to the
# functions as they exist THEN. Tests patch handlers by module attribute
# name (e.g. `patch("backend.api.algo.order_release.release_held_order",
# ...)`) — that mutates this module's `__dict__`, not the dict's stored
# reference. `get_release_handler()` re-resolves each handler's CURRENT
# value by name every call, so a patched/mocked handler is always what
# actually runs.
_RELEASE_HANDLERS: dict[str | None, Callable] = {
    HoldCategory.AGENT_ORDER.value: release_repeated_rejection_hold,
}
# expiry_close + agent_close (Sprint 3, auto-close-short-option plan) +
# anything else unregistered. `agent_close` is a DELIBERATE, permanent
# fall-through — its hold represents "close an existing position that
# was never attempted at the broker", the exact shape `release_held_order`
# already handles (re-verify the live position, re-quote, place a new
# close order). Do not "fix" this by registering a dedicated handler
# for `agent_close` without a real behavioural reason to diverge from
# the default.
_DEFAULT_RELEASE_HANDLER: Callable = release_held_order


def get_release_handler(category: str | None) -> Callable:
    """Return the release function registered for `category`, re-resolved
    by name against this module's current globals so test monkeypatching
    of a handler by module attribute always takes effect (see the registry
    comment above)."""
    fn = _RELEASE_HANDLERS.get(category, _DEFAULT_RELEASE_HANDLER)
    return globals().get(fn.__name__, fn)


async def cancel_held_order(order_id: int, actor: str) -> dict:
    """Abandon a held order instead of releasing it. Pure DB state transition —
    no held order (any category) has a live resting broker order, so no
    broker-side cancel call is needed (see `order_hold.py`'s own docstring and
    the structure of the three `release_*` functions above: each one PLACES
    something new on release, none of them resume/cancel an already-resting
    broker order).

    Generic across every remaining hold category (`EXPIRY_CLOSE`,
    `AGENT_ORDER`, `AGENT_CLOSE`) — all three set `row.status = "HELD"` at
    hold-time, so a single `status == "HELD"` check covers all of them.

    A `TEMPLATE_EXIT`-category branch (which did NOT touch `row.status` —
    `order_hold_gate.py:hold_template_exit` marked a FILLED parent's pending
    exit-attach with `hold_json` only) used to sit here as a second,
    status-agnostic path. Removed 2026-11 (Track 3 cleanup) — the category
    was permanently unreachable the moment T3.1 deleted `hold_template_exit()`
    and `HoldCategory.TEMPLATE_EXIT` itself; nothing has created such a row
    since, and nothing ever will again.
    """
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from sqlalchemy import select

    async with async_session() as s:
        row = (await s.execute(select(AlgoOrder).where(AlgoOrder.id == order_id)
                               .with_for_update())).scalar_one_or_none()
        if row is None:
            return {"ok": False, "reason": "order not found", "status": ""}

        now = datetime.now(timezone.utc).isoformat()

        if row.status == "HELD":
            row.status = "CANCELLED"
            row.hold_json = None
            row.detail = f"{row.detail or ''} · cancelled by {actor} at {now}"
            await s.commit()
            account, symbol, exchange = row.account, row.symbol, row.exchange
            side, qty, row_id = row.transaction_type, int(row.quantity), row.id
            new_status = "CANCELLED"
            msg = f"Cancelled by {actor}: {side} {qty} {symbol}"
        else:
            return {"ok": False, "reason": f"order is {row.status}, not HELD", "status": row.status}

    from backend.api.algo.order_events import write_event
    await write_event(row_id, "cancelled", msg, {"actor": actor})
    logger.info(f"[CANCEL] order {row_id} cancelled by {actor}")
    return {"ok": True, "reason": "cancelled", "status": new_status}
