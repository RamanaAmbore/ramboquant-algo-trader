"""
Adaptive limit-order chase engine.

Market orders are not allowed for most options. This module places LIMIT orders
and progressively adjusts the price using market depth until filled.

Reusable: called by expiry engine, interpreter buy/sell, or any future strategy.

Usage:
    result = await chase_order(account, symbol, 'SELL', 50, exchange='NFO')
    # result: ChaseResult(order_id, fill_price, attempts, slippage, status)
"""

import asyncio
from backend.shared.helpers.tasks import spawn_retained
from backend.shared.helpers.wait_stats import TimedExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Callable

from sqlalchemy import select as _sql_select

from backend.shared.exchanges import FO_EXCHANGES, is_commodity_exchange
from backend.api.cache import _store as _cache_store
from backend.api.database import async_session as _async_session
from backend.api.models import AlgoOrder as _AlgoOrder
from backend.brokers.errors import (
    BrokerAuthError as _BrokerAuthError,
    BrokerCapabilityError as _BrokerCapabilityError,
    BrokerInputError as _BrokerInputError,
    BrokerRateLimitError as _BrokerRateLimitError,
)
from backend.brokers.registry import get_broker as _get_broker_registry
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


_OUTCOME_TO_STATUS: dict[str, str] = {
    "chase_fill":      "FILLED",
    "chase_unfilled":  "UNFILLED",
    "chase_cancelled": "CANCELLED",
    "chase_failed":    "REJECTED",
    # 2026-10-23 chase robustness (fix #1) — a cancel-unconfirmed abort or
    # a consecutive-client-side-errors abort means the broker-side fate of
    # the order is genuinely UNKNOWN (it may still be resting live). Both
    # used to route through "chase_failed" -> REJECTED, a status in
    # ALGO_ORDER_FINAL_STATUSES that permanently blocks any later real
    # fill from ever being recorded. CANCEL_FAILED already exists for
    # exactly this "might still be live" case (see
    # models.ALGO_ORDER_FINAL_STATUSES's own docstring) and is
    # deliberately excluded from that frozenset. Verified safe to
    # introduce as a brand-new outcome: grepped frontend/src for
    # chase_failed/chase_unfilled/chase_cancelled (zero matches — the
    # frontend only reads AlgoOrder.status, never the raw outcome
    # string), and LogPanel.svelte's `_agentLevel` humanizer classifies
    # any `*_failed`-shaped event_type as 'error' generically.
    "chase_cancel_failed": "CANCEL_FAILED",
}


# 2026-09-30 audit fix (Bug 1) — offsetting-position check staleness.
# `_ch_check_and_fire_template_attach` decides whether a fill "offsets"
# (closes/reduces) an existing position by re-reading the broker position
# AFTER the fill has already landed. For a FULL close this always reads
# flat/zero — indistinguishable from "no prior position at all" — so the
# post-fill read misclassifies a plain close as a brand-new open and
# incorrectly arms exit orders on it, regardless of whether the 30s
# positions cache happens to be stale or freshly refreshed at that moment
# (a fresh post-fill read is just as wrong as a stale one here — freshness
# does not fix this, it can only change WHICH wrong answer you get).
#
# Fix: capture the signed net position ONCE in `chase_order()` before the
# FIRST order of this chase is placed — a genuine pre-fill snapshot, not a
# cache-timing gamble — and thread it through to the terminal-fill
# snapshot via this module-level dict (keyed by algo_order_id, the same
# key `_emit_chase_terminal` already receives explicitly). Popped (not
# just read) in `_emit_chase_terminal` on every terminal outcome so an
# entry never lingers past the chase that created it.
_CH_PRE_FILL_NET_QTY: dict[int, float | None] = {}


_SENTINEL_NO_CAPTURE = object()


_executor = TimedExecutor(max_workers=8, thread_name_prefix="chase",
                          resource="chase-pool", level="L1")

# Maximum consecutive broker errors before a chase loop is aborted and an
# alert is fired.  Distinct from `max_attempts` (the unfilled cap): this
# counts Kite SDK exceptions, not quote-crossing retries.
# 3 consecutive broker errors abort the chase before Kite's rate-limit
# cool-off (30s per _RATE_LIMIT_COOLOFF_SECONDS in registry.py) would
# extend the retry window indefinitely against a broken session.
_MAX_CHASE_ERRORS = 3

# 2026-10 fix — "if any order fails, identify it as recoverable or not;
# if recoverable, retry (with a changed price)". Typed `BrokerError`
# subclasses (backend/brokers/errors.py) are the real signal: bad input,
# an unsupported capability, or an invalid session fail IDENTICALLY on
# every retry, so retrying just burns attempts and risks tripping the
# broker's own rate limit. Network blips and rate-limit responses ARE
# worth retrying — the chase loop re-reads depth and computes a fresh
# price every iteration, so a retry after one of these is never a blind
# resend of the same price/order.
#
# Type alone is not sufficient, though — `_ch_is_recoverable_error` also
# checks the exception's own message against `_CH_NON_RECOVERABLE_REJECTION_HINTS`
# (margin/rms/risk/permission/blocked) BEFORE this type check, so even an
# untyped exception (or a typed-but-not-listed-here one, e.g. a
# BrokerOrderError whose message says "margin shortfall") is refused a
# retry — matching the same operator instruction `_ch_rejection_is_recoverable`
# already enforces for broker status-poll REJECTED messages.
_CH_NON_RECOVERABLE_ERRORS = (_BrokerInputError, _BrokerCapabilityError, _BrokerAuthError)

# Extra backoff when the broker itself says "slow down" — longer than a
# normal re-quote interval so a burst of rate-limited attempts doesn't
# just re-trip the same cooldown (mirrors registry.py's own
# _RATE_LIMIT_COOLOFF_SECONDS convention for the connection layer).
_CH_RATE_LIMIT_BACKOFF_SECONDS = 30

# REJECTED broker statuses whose message text names a PRICE-shaped cause
# (out of circuit/price band, stale quote, tick violation) — exactly the
# class of failure chase exists to fix by re-pricing on the next
# attempt.
_CH_RECOVERABLE_REJECTION_HINTS = ("price", "circuit", "tick", "range", "stale", "band")

# Explicit non-recoverable override, checked BEFORE the hint list above —
# operator instruction (2026-10): "margin errors are not recoverable".
# A margin/RMS/risk-control rejection means the SAME retry (or any
# repriced variant of it) would fail identically — the account's
# available margin doesn't change because the limit price moves — so it
# must never match a recoverable hint even if its message also happens
# to mention "price" or "range" (e.g. "margin shortfall for this price
# range"). Checked first so it always wins over the recoverable list.
# "insufficient fund": some brokers say only "Insufficient funds" (#168).
_CH_NON_RECOVERABLE_REJECTION_HINTS = ("margin", "rms", "risk", "permission", "blocked", "insufficient fund")


def _ch_is_recoverable_error(exc: Exception) -> bool:
    """Classify a chase-loop exception as recoverable (worth a fresh,
    repriced retry) or not.

    Checked in two stages:
    1. Message-hint override — operator instruction (2026-10): "margin
       errors are not recoverable". If `str(exc)` matches any of
       `_CH_NON_RECOVERABLE_REJECTION_HINTS` (margin/rms/risk/permission/
       blocked/insufficient fund), the exception is non-recoverable regardless of its type —
       even a plain untyped `Exception("margin shortfall")` must be
       refused, mirroring `_ch_rejection_is_recoverable`'s handling of the
       same wording on a broker status-poll rejection.
    2. Typed classification — otherwise, `isinstance(exc, _CH_NON_RECOVERABLE_ERRORS)`
       decides. Untyped exceptions (a plain Exception, or an SDK error we
       haven't wrapped in the typed hierarchy yet) whose message doesn't
       match stage 1 default to recoverable — the same conservative
       fail-safe default used elsewhere in this module (see
       `_ch_mcx_lots_broker`'s docstring): treating an unknown error as
       non-recoverable would silently abandon chases on errors we simply
       haven't classified, which is worse than a bounded retry (capped by
       `_MAX_CHASE_ERRORS` regardless of classification either way).
    """
    msg = str(exc).lower()
    if any(h in msg for h in _CH_NON_RECOVERABLE_REJECTION_HINTS):
        return False
    return not isinstance(exc, _CH_NON_RECOVERABLE_ERRORS)


def _ch_rejection_is_recoverable(status_message: str) -> bool:
    """True when a broker REJECTED status looks price-related — worth
    one more repriced attempt rather than aborting the whole chase.

    Margin/RMS/risk-control/permission rejections are NEVER recoverable
    (operator instruction, 2026-10) regardless of what else the message
    says — checked before the price-hint list.
    """
    msg = (status_message or "").lower()
    if any(h in msg for h in _CH_NON_RECOVERABLE_REJECTION_HINTS):
        return False
    return any(h in msg for h in _CH_RECOVERABLE_REJECTION_HINTS)


# ── Operator kill signal ─────────────────────────────────────────────
# When the operator clicks Kill in the chase panel, the kill_chase
# route cancels the live broker order AND adds its broker_order_id
# here. The chase loop checks this set before placing each new
# attempt — if the *previous* attempt's broker_order_id is killed,
# the loop terminates instead of re-placing. Without this signal the
# loop's CANCELLED-status handler treated the operator kill the same
# way it treats a broker auto-cancel (circuit/session-end) and
# silently placed a new order — operator saw the row "reappear" on
# the next poll.
#
# Sprint B (audit #10): switched from `set[str]` to `dict[str, float]`
# (broker_order_id → expire_epoch) so stale entries self-prune. A
# previously-killed order ages out 60 minutes after the kill, which
# is well past the longest realistic chase lifecycle (max_attempts ×
# interval_seconds for the slowest config = 30 × 30s = 15 min). The
# lazy sweep happens inside `is_killed()` — every read drops every
# entry past its expiry — so the dict stays bounded without a
# dedicated background task.
import time as _time
# 1 h — operator session length cap; a killed order that "comes back"
# after 60 min was almost certainly a fresh placement on a new session,
# not a resurrection of the killed one. Prevents stale kill flags from
# surviving across trading days.
_KILLED_TTL_SECONDS = 3600
_KILLED_ORDER_IDS: dict[str, float] = {}
_KILLED_LOCK = __import__("threading").Lock()


# 2026-10-23 Kill-lifecycle fix — `_KILLED_ORDER_IDS` above is keyed by
# broker_order_id, which chase's own cancel-and-replace cycle REPLACES
# every attempt. If the operator's Kill click reads the AlgoOrder row's
# broker_order_id at t0 and chase swaps in a brand-new broker_order_id
# at t0+ε (a replacement already in flight), `mark_killed(old_id)` never
# matches the new id — chase keeps chasing, completely unaware an
# operator tried to stop it, and the operator sees a confusing
# "KILL FAILED" (the broker genuinely can't cancel an id that's already
# been cancelled-and-replaced) while live orders keep being placed
# underneath. This second, ALGO-ORDER-id-keyed registry survives a
# broker_order_id swap: the chase loop checks `is_order_killed(row.id)`
# (not just `is_killed(current_order_id)`) at the top of every attempt
# iteration (`_ch_loop_guards`) AND immediately after every replacement
# (`_ch_post_replace_kill_check`), so the operator's kill intent is
# honored no matter which broker_order_id is currently in flight. Same
# TTL/lazy-sweep shape as `_KILLED_ORDER_IDS` above — see that registry's
# own docstring for the full reasoning.
_KILLED_ALGO_ORDER_IDS: dict[int, float] = {}


# ── In-process "is this row currently being chased" signal ─────────────
# 2026-10 fix — AlgoOrder.status conflates two different questions: (a)
# what is the live status of the CURRENTLY-resting broker order (which a
# postback correctly and immediately reflects), and (b) has the overall
# chase INTENT given up (which only the chase loop itself can decide,
# since only it knows whether it plans to retry). A postback has no way
# to predict chase's future retry decision — and shouldn't have to.
#
# Confirmed operator timing fact: Kite's rejection postback for an order
# arrives within a few seconds of the rejection — reliably, not a rare
# race. `_ch_poll_handle_rejected`'s own price-shaped-rejection retry
# ("rejected_continue") almost always loses that race against the
# postback, so a postback handler must withhold REJECTED/CANCELLED/
# UNFILLED status writes for a row it can see is still under an active
# chase retry loop — only chase's own terminal handler
# (`_chase_terminal_update_db`) may finalize such a row. A genuine
# FILLED/COMPLETE is never withheld — a fill is never ambiguous.
#
# Keyed by `dict[int, int]` (refcount), not a `set`, mirroring the
# reasoning but NOT the shape of `_KILLED_ORDER_IDS` above: a manual
# `/held/{id}/release` re-chase and a service-restart recovery chase can
# both legitimately target the SAME algo_order_id in overlapping windows
# (rare, but possible), and a plain set would let the first one to exit
# clear the marker out from under the other still-running one.
_ACTIVE_CHASE_REFCOUNT: dict[int, int] = {}
_ACTIVE_CHASE_LOCK = __import__("threading").Lock()


# ── Item 8b: immediate backstop reconcile after an ambiguous abort ──────
# 2026-10-23 chase robustness. An "ambiguous" abort (cancel-unconfirmed,
# consecutive-errors, stuck, place-timeout — every path that writes
# CANCEL_FAILED because the broker-side fate of the order genuinely
# couldn't be confirmed) gets ONE immediate follow-up reconcile attempt
# right after `chase_order()`'s wrapper clears the active-chase marker,
# instead of relying solely on a later periodic sweep or a manual operator
# reconcile trigger. Mirrors `_ACTIVE_CHASE_REFCOUNT`'s plain dict/lock
# pattern (not a set — same reasoning doesn't strictly apply here since an
# algo_order_id can't be ambiguously-aborted twice concurrently in
# practice, but a plain set is simplest and sufficient).
_CH_AMBIGUOUS_ABORT_IDS: set[int] = set()
_CH_AMBIGUOUS_ABORT_LOCK = __import__("threading").Lock()


class ChaseStatus(str, Enum):
    PENDING   = "pending"
    CHASING   = "chasing"
    FILLED    = "filled"
    PARTIAL   = "partial"
    FAILED    = "failed"
    CANCELLED = "cancelled"
    HELD      = "held"


@dataclass
class ChaseResult:
    order_id: str = ""
    account: str = ""
    symbol: str = ""
    transaction_type: str = ""
    quantity: int = 0
    initial_price: float = 0.0
    fill_price: float = 0.0
    attempts: int = 0
    slippage: float = 0.0
    status: ChaseStatus = ChaseStatus.PENDING
    detail: str = ""


@dataclass
class ChaseConfig:
    interval_seconds: int = 20       # time between price adjustments
    aggression_step: float = 0.10    # spread fraction increase per attempt
    max_attempts: int = 20           # before giving up
    exchange: str = "NFO"
    product: str = "NRML"
    variety: str = "regular"
    validity: str = "DAY"
    rejection_backoff_seconds: int = 0
    # extra pause when an attempt comes back REJECTED / CANCELLED. 0 →
    # use cfg.interval_seconds (keeps spacing identical to a normal
    # re-quote cycle). A structural rejection (margin shortfall, tick
    # violation, permission gap) won't fix itself in milliseconds, so
    # waiting before the next place_order avoids hammering Kite's
    # 1-order/sec rate limit and gives the operator time to react.
    intent: str | None = None
    # forwarded to broker.place_order (intent="close" bypasses the 50-lot cap).
    tag: str | None = None  # `rq-<AlgoOrder id>`, forwarded to place_order (#56 G2)
    level: str | None = None
    # P1 fix (2026-10): the operator-facing L/M/H aggressiveness tag this
    # cfg was built from (set by `orders_helpers._live_chase_config`). Pure
    # metadata — nothing in the chase loop itself reads this to change
    # behaviour. Its only consumer today is `_ch_hold_on_repeated_rejection`,
    # which stamps it into the held row's `hold_json["price_policy"]`
    # (as `f"CHASE_{level.upper()}"`) so `order_release.py` can resume the
    # chase at the SAME tier the order was originally placed with instead
    # of a hardcoded MED tuple. None on any cfg built without going through
    # `_live_chase_config` (e.g. expiry-close's own fixed engine cfg) —
    # `order_release.py` treats a missing/unrecognised tag as MED.
    # R3 audit fix (2026-11-29) — optional, DSL-expressible auto-release
    # policy for the SECONDARY repeated-rejection hold
    # (`HoldCategory.AGENT_ORDER`) this chase may fall into
    # (`_ch_hold_on_repeated_rejection`, below). Both default to `None`,
    # which preserves the EXACT prior behaviour (no `auto_release_at` is
    # ever resolved for this hold — it waits for a human indefinitely).
    # Set ONLY by `expiry.py`'s direct-chase branch
    # (`_prepare_direct_chase`) and `order_release.py`'s EXPIRY_CLOSE-hold
    # release path (`_chase_released`) — every other chase (manual,
    # basket, loss-agent, a released AGENT_CLOSE hold, this hold's own
    # release-and-resume path, etc.) leaves both `None` and is completely
    # unaffected. See `order_hold.EXPIRY_REJECTION_HOLD_RELEASE_POLICY`'s
    # own comment for the full rationale.
    rejection_hold_policy: "dict | None" = None
    rejection_hold_close_time_utc: "datetime | None" = None


# O(1) (exchange, symbol) → (lot_size, tick_size) index built on top
# of the instruments cache. The cache itself is a 75k-row list — the
# legacy `for inst in resp.items` scan in `_lot_size_sync` and
# `_tick_size_sync` cost ~75k comparisons per chase attempt. A
# 5-attempt chase = 10 full scans (lot + tick lookups); a 20-attempt
# MCX chase = 40. This dict is built once per cache generation
# (lazily on first lookup; rebuilt when the underlying response id
# changes — detected by the `id(resp)` guard) so subsequent reads
# are O(1) regardless of how many chase loops are concurrent.
_INSTRUMENT_INDEX: dict[tuple[str, str], tuple[int, float]] = {}
_INSTRUMENT_INDEX_FOR: int = 0   # id(resp) the current index was built from


def _ensure_instrument_index(resp) -> None:
    """Build (or rebuild) `_INSTRUMENT_INDEX` from the given instruments
    response when the cache rotated since the last build."""
    global _INSTRUMENT_INDEX, _INSTRUMENT_INDEX_FOR
    rid = id(resp)
    if rid == _INSTRUMENT_INDEX_FOR and _INSTRUMENT_INDEX:
        return
    new_index: dict[tuple[str, str], tuple[int, float]] = {}
    for inst in resp.items:
        new_index[(inst.e, inst.s)] = (
            int(inst.ls) if inst.ls > 0 else (0 if inst.e in FO_EXCHANGES else 1),  # #72
            float(inst.ts) if inst.ts > 0 else 0.05,
        )
    _INSTRUMENT_INDEX = new_index
    _INSTRUMENT_INDEX_FOR = rid


# 2026-10-23 chase robustness (fix #3) — ceiling for any single broker
# call made via `_run`. Without this, one hung SDK call (dead socket,
# broker-side stall) parks the awaiting chase-loop coroutine forever —
# `_chase_order_impl`'s `for` loop never reaches its next iteration, so
# neither the normal max_attempts bound nor the stuck-wall-clock check
# below ever get a chance to run.
#
# Honest limitation (do not oversell this in docs/alerts): `asyncio.
# wait_for` only unblocks the AWAITING COROUTINE — it does not, and
# cannot, forcibly kill the underlying `ThreadPoolExecutor` worker
# thread (Python threads can't be pre-empted). A genuinely hung SDK call
# may still occupy that worker until it eventually returns or errors at
# the socket layer. Real socket-level timeouts belong in
# `backend/brokers/`. The value here is narrower and still real: the
# CHASE LOOP ITSELF can never be stuck awaiting one dead call forever.
_CH_BROKER_CALL_TIMEOUT_S = 30


# 2026-09 council audit fix (risk lens) — statuses that mean the
# just-cancelled order is definitively no longer live/resting at the
# broker, whether or not our own cancel_order call is what put it there.
# COMPLETE/REJECTED are included alongside CANCELLED/EXPIRED because in
# either case the order is equally gone — the only status that means
# "may still be resting" is anything NOT in this set (most commonly
# OPEN/TRIGGER PENDING, or an empty/unreadable status dict).
from backend.shared.order_limits import BROKER_TERMINAL_STATUSES as _BTS  # noqa: E402  (#73)
_CH_CONFIRMED_GONE_STATUSES = frozenset(_BTS)
_CH_CANCEL_CONFIRM_READS = 3
_CH_CANCEL_CONFIRM_WAIT_S = 1.0


# Cadence for the DEEPER broker-truth check below — a real broker round
# trip (cache-backed, but still real work), so it runs less often than
# the zero-broker-call plain DB-status check above.
_CH_RECONCILE_EVERY_N_ATTEMPTS = 3


async def _ch_loop_guards(
    *,
    algo_order_id: "int | None", attempt: int, last_progress_mono: float,
    cfg: "ChaseConfig", account: str, symbol: str, transaction_type: str,
    quantity: int, current_order_id: "str | None",
    cumulative_filled: int, current_order_filled: int,
    result: "ChaseResult", emit: Callable, agent_id: "int | None" = None,
) -> "ChaseResult | None":
    """Combined per-iteration guard (fix #3B stuck check + fix #8a's two
    reconcile checks), run at the TOP of every attempt iteration, kept
    in ONE function/ONE call site so `_chase_order_impl`'s own branch
    count grows by exactly one `if` for three otherwise-unrelated safety
    checks (CC gate).

    Returns a finalized `ChaseResult` when any check decides the chase
    must stop now; `None` (the common case) to proceed normally.
    """
    # 2026-10-23 Kill-lifecycle fix — check the operator-kill signal
    # FIRST, before any other guard, so a kill that lands while the
    # chase is sleeping between attempts (no cancel-and-replace in
    # flight right now) is honored at the very next iteration instead
    # of only being caught by the narrower post-replace check. Reuses
    # `_ch_post_replace_kill_check` (handles both the `current_order_id`
    # present and `None`/not-yet-placed cases, and the cancel-failed
    # ambiguous-abort path) rather than duplicating its cancel/emit/
    # terminal logic here.
    if await _ch_post_replace_kill_check(
        account, current_order_id, cfg, result, symbol, transaction_type,
        quantity, attempt, algo_order_id, emit,
    ):
        return result
    ext_status = await _ch_check_external_final_status(algo_order_id)
    if ext_status is None:
        # Deeper, less-frequent broker-truth check (every
        # _CH_RECONCILE_EVERY_N_ATTEMPTS attempts) — catches drift the
        # cheap DB-status check above can't see because nothing has
        # written a new status yet.
        ext_status = await _ch_periodic_broker_truth_check(
            account, current_order_id, algo_order_id, attempt,
            symbol, cfg, agent_id=agent_id,
        )
    if ext_status is not None:
        return await _ch_external_final_status_result(
            ext_status, algo_order_id, symbol, transaction_type, quantity,
            attempt, result, emit,
        )
    ceiling = _ch_stuck_ceiling_seconds(cfg)
    elapsed = _time.monotonic() - last_progress_mono
    if elapsed > ceiling:
        return await _ch_abort_stuck(
            result, account, current_order_id, cfg, symbol, transaction_type,
            quantity, cumulative_filled, current_order_filled, algo_order_id,
            emit, attempt, elapsed, ceiling, agent_id=agent_id,
        )
    return None


# ── Per-(account, symbol, exchange) position-resolution lock ───────────
# 2026-11 fix — two fully independent call sites can each start a
# `chase_order()` cycle for the SAME held position with zero shared code
# between them: `actions_live.py:_action_live_close_position` (resolves
# the real position via `_al_close_resolve_position` and persists its
# own AlgoOrder row) and `order_release.py:release_held_order` /
# `_chase_released` (resolves qty from the already-held AlgoOrder row).
# Neither waits on the other. If both fire for the same
# (account, symbol, exchange) in the same narrow window — e.g. an
# operator releases a HELD row the instant an agent's own close action
# also decides to close the same leg — each one independently reads the
# broker position (or an already-stale persisted qty) and each places
# its OWN full-size chase, doubling the intended close/open.
#
# This lock narrows (does NOT fully close — see `chase_order()`'s own
# docstring) that race: it serialises the "read the pre-fill position,
# then place the FIRST order" portion of `chase_order()` itself across
# any two CONCURRENT calls for the same key. It does not, and cannot,
# protect the callers' OWN qty-resolution reads that happen BEFORE
# `chase_order()` is ever invoked — closing that fully would require a
# shared lock held by the callers themselves, out of scope here.
#
# Mirrors `orders_place.py:_get_template_attach_lock`'s exact registry
# shape (meta-lock guarding a lazily-minted per-key `asyncio.Lock`, with
# a TTL sweep so the dict doesn't grow unbounded) — EXCEPT this lock is
# a try-lock (fail closed on contention), not a blocking `async with`:
# `_get_template_attach_lock`'s callers are idempotent once the lock is
# held (a second waiter finds the idempotency marker and no-ops), but a
# second `chase_order()` call for the same key is NOT idempotent — it
# would resolve its own fresh position read and place its own fresh
# order, which is exactly the duplicate-order risk this lock exists to
# prevent. Waiting would just delay the collision, not prevent it.
_CHASE_POSITION_LOCKS: dict[tuple[str, str, str], tuple[asyncio.Lock, float]] = {}
_CHASE_POSITION_LOCKS_META_LOCK = asyncio.Lock()
# Held time per call is always short (position read + one order
# placement — seconds, not the multi-minute cancel-and-replace retry
# loop), so a modest TTL is plenty; kept well above any realistic
# hold time to avoid evicting a live entry out from under a waiter.
_CHASE_POSITION_LOCK_TTL_S = 1800


def _chase_position_lock_key(account: str, exchange: str, symbol: str) -> tuple[str, str, str]:
    """Normalise the (account, exchange, symbol) lock key. Exchange and
    symbol are uppercased (observed call sites are already canonical,
    but this guards against a stray lower-case caller silently missing
    a real collision); account is left as-is — broker account codes are
    case-sensitive identifiers, not free text."""
    return (str(account or ""), str(exchange or "").upper(), str(symbol or "").upper())


async def _get_chase_position_lock(key: tuple[str, str, str]) -> asyncio.Lock:
    """Lazily mint one asyncio.Lock per (account, exchange, symbol) key.
    See `orders_place.py:_get_template_attach_lock` for the identical
    registry shape this mirrors."""
    async with _CHASE_POSITION_LOCKS_META_LOCK:
        now = _time.monotonic()
        _stale = [k for k, (_, ts) in _CHASE_POSITION_LOCKS.items()
                  if now - ts > _CHASE_POSITION_LOCK_TTL_S]
        for k in _stale:
            _CHASE_POSITION_LOCKS.pop(k, None)
        if _stale:
            # 2026-11-28 alert-routing fix — this is routine, self-
            # resolving housekeeping (a lock past its own TTL, evicted
            # on the next lazy mint), never an operator-actionable
            # event. Tagged shape mirrors every other alert-worthy call
            # in this file (`cancel_unconfirmed`/`concurrent_chase_
            # refused` above): `tags` additive (`log_store.tags_for()`
            # would otherwise fall back to the bare logger-name tag
            # "chase", which IS in the known alert-tag vocabulary —
            # `agent_grammar.yaml:log_tags.tags` — so a WARNING here
            # already read as alert-shaped even with no `alert_event`
            # set); `alert_event` gives `event_agents.py`'s routing a
            # real key to match on, so it stops falling through to
            # `unrouted-alert-catch-all` (confirmed: all 22 catch-all
            # fires in the prior 14 days of prod `agent_events`/
            # `log_events` were this exact message). Routed to zero
            # channels via `alert_routing._PER_SLUG_OVERRIDES
            # ["chase-lock-evicted-alert"]` — see that entry's own
            # comment and `event_agents.CHASE_LOCK_EVICTED_AGENT`.
            logger.warning(
                "[CHASE-LOCK] evicted %d stale position lock(s) (TTL=%ss): keys=%s",
                len(_stale), _CHASE_POSITION_LOCK_TTL_S, _stale,
                extra={
                    "tags": ["chase", "alert"], "alert_event": "chase_lock_evicted",
                    "source_type": "process", "source_name": "chase",
                },
            )
        entry = _CHASE_POSITION_LOCKS.get(key)
        if entry is None:
            lk = asyncio.Lock()
            _CHASE_POSITION_LOCKS[key] = (lk, now)
            return lk
        _CHASE_POSITION_LOCKS[key] = (entry[0], now)
        return entry[0]


async def _chase_position_lock_contended_result(
    account: str, exchange: str, symbol: str, transaction_type: str,
    quantity: int, agent_id: "int | None",
) -> "ChaseResult":
    """Build the fail-closed response + CRITICAL log + alert for a
    SECOND concurrent `chase_order()` call for a key whose lock is
    already held by another in-flight call's position-resolution +
    first-order-placement window. Never silently proceeds and never
    silently drops the call without a trace."""
    from backend.shared.helpers.utils import mask_account
    _masked_acct = mask_account(account)
    _detail = (
        f"Chase REFUSED — another chase_order() call is already resolving "
        f"the position for {_masked_acct} {exchange}/{symbol}. Two "
        f"concurrent close/order triggers on the same position were "
        f"detected; this call was refused rather than risk placing a "
        f"duplicate order. Retry once the in-flight chase has placed its "
        f"first order."
    )
    logger.critical(
        "[CHASE] %s", _detail,
        extra={
            "tags": ["chase", "alert"], "alert_event": "concurrent_chase_refused",
            "transaction_type": transaction_type, "symbol": symbol,
            "account": account, "quantity": quantity, "agent_id": agent_id,
            "source_type": "process", "source_name": "chase",
        },
    )
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=account, symbol=symbol, exchange=exchange,
            side=transaction_type, qty=quantity, mode="live", source="chase",
            agent_id=agent_id, error=_detail,
            # A concurrent-chase collision is exactly the class of
            # reconciliation-worthy event the other abandonment-class
            # alerts in this module bypass dedup/market-hours gates for.
            bypass_gates=True,
        )
    except Exception:
        pass
    return ChaseResult(
        account=account, symbol=symbol, transaction_type=transaction_type,
        quantity=quantity, status=ChaseStatus.FAILED, detail=_detail,
    )


async def chase_order(
    account: str,
    symbol: str,
    transaction_type: str,
    quantity: int,
    cfg: ChaseConfig | None = None,
    on_event: Callable | None = None,
    algo_order_id: int | None = None,
    already_filled: int = 0,
    already_filled_price: float = 0.0,
    agent_id: int | None = None,
) -> ChaseResult:
    """Chase a limit order until filled — public entry point.

    Thin wrapper around `_chase_order_impl` (the actual loop, unchanged
    below) that marks `algo_order_id` as "actively chasing" in this
    process for the duration of the call (`is_chase_active()`), so the
    postback handlers (`orders_postback.py`) and the `/chases/active`
    reconcile sweep (`orders.py`) know to withhold a non-FILLED terminal
    status write for this row while it's still in here. See the
    `_ACTIVE_CHASE_REFCOUNT` module-level docstring above for the full
    rationale (2026-10 fix). The `finally` guarantees the marker clears
    on every return/exception path, including every early-return branch
    inside `_chase_order_impl`.

    `agent_id` — the originating AlgoOrder row's `agent_id`, when the
    caller already has it in scope (e.g. an agent-fired place_order
    action passes `agent.id`). Threaded straight through to every
    failure alert fired inside the retry loop so it's labeled
    "Agent"/"Agent Bracket" instead of defaulting to "Manual" — see
    `alert_utils._classify_order_origin_label`. Callers with no agent
    context (ticket/basket placement, template-wing chase) omit it,
    correctly defaulting to None.

    Per-(account, symbol, exchange) position-resolution lock (2026-11
    fix) — acquired (try-lock, non-blocking) HERE, at the very top,
    BEFORE anything else runs for this call, including before
    `_ch_mark_chase_active`. A second, concurrent call for the same key
    fails closed immediately (CRITICAL log + alert + a FAILED
    `ChaseResult`) rather than racing the first call's own position
    read + first order placement — see `_CHASE_POSITION_LOCKS`'s own
    module-level docstring for the full rationale and its known,
    accepted limitation (callers' own pre-call position reads are not
    covered). The lock is released as soon as `_chase_order_impl` has
    EITHER placed+synced its first order OR decided there is nothing to
    place (see `_release_position_lock` threaded into that function) —
    well before the multi-minute cancel-and-replace retry loop runs.
    The `finally` below is a release-once backstop for every path that
    returns/raises before reaching that point inside the impl (e.g. the
    non-prod-branch / market-closed early returns), so the lock can
    never leak held.
    """
    _exchange = cfg.exchange if cfg is not None else ChaseConfig().exchange
    _lock_key = _chase_position_lock_key(account, _exchange, symbol)
    _position_lock = await _get_chase_position_lock(_lock_key)
    if _position_lock.locked():
        return await _chase_position_lock_contended_result(
            account, _exchange, symbol, transaction_type, quantity, agent_id,
        )
    # Not locked, and nothing `await`s between the check above and the
    # acquire below — this process is single-threaded/single-worker
    # (confirmed via `ps aux` against the live prod systemd unit, not
    # the checked-in .service file's own worker count), so no other
    # coroutine can slip in and acquire the lock in between. The
    # free-lock fast path inside `asyncio.Lock.acquire()` itself never
    # suspends either, closing the only other theoretical gap.
    await _position_lock.acquire()
    _lock_released = {"done": False}

    def _release_position_lock() -> None:
        if not _lock_released["done"]:
            _lock_released["done"] = True
            _position_lock.release()

    _ch_mark_chase_active(algo_order_id)
    cfg = _ch_cfg_with_tag(cfg, algo_order_id)
    try:
        return await _chase_order_impl(
            account, symbol, transaction_type, quantity,
            cfg=cfg, on_event=on_event, algo_order_id=algo_order_id,
            already_filled=already_filled, already_filled_price=already_filled_price,
            agent_id=agent_id, _release_position_lock=_release_position_lock,
        )
    finally:
        _release_position_lock()
        _ch_mark_chase_inactive(algo_order_id)
        # 2026-10-23 chase robustness (fix #8b) — immediately after an
        # ambiguous abort (cancel-unconfirmed / consecutive-errors /
        # stuck / place-timeout — every path that just wrote
        # CANCEL_FAILED because broker-side fate couldn't be confirmed),
        # make one follow-up broker-truth check to try to resolve the
        # ambiguity on the spot, instead of always leaving it for a
        # later periodic sweep or a manual operator reconcile trigger.
        # MUST run strictly after `_ch_mark_chase_inactive` above (the
        # reused reconcile logic withholds non-FILLED writes while
        # `is_chase_active()` is true) and after the ambiguous abort's
        # own terminal write, which is now `await`ed (not fire-and-
        # forget) by every path that marks `_CH_AMBIGUOUS_ABORT_IDS` —
        # otherwise a late fire-and-forget CANCEL_FAILED write could
        # stomp a correctly-reconciled CANCELLED/FILLED status back to
        # CANCEL_FAILED (CANCEL_FAILED is deliberately non-final).
        if _ch_pop_ambiguous_abort(algo_order_id):
            try:
                await _ch_backstop_reconcile_one(algo_order_id)
            except Exception as _bs_e:
                logger.debug(
                    "[CHASE] item-8b backstop reconcile raised for #%s "
                    "(swallowed — non-fatal): %s", algo_order_id, _bs_e,
                )


def _ch_release_position_lock_if_set(release_cb: "Callable[[], None] | None") -> None:
    """Call `release_cb()` when set, no-op otherwise. Extracted so each
    of `_chase_order_impl`'s two call sites is a single statement
    rather than an `if`, keeping that function's cyclomatic complexity
    within the project's radon gate (same convention as
    `_ch_loop_guards`'s own docstring elsewhere in this module) — no
    behavior change versus an inline guard."""
    if release_cb is not None:
        release_cb()


async def _chase_order_impl(
    account: str,
    symbol: str,
    transaction_type: str,
    quantity: int,
    cfg: ChaseConfig | None = None,
    on_event: Callable | None = None,
    algo_order_id: int | None = None,
    already_filled: int = 0,
    already_filled_price: float = 0.0,
    agent_id: int | None = None,
    _release_position_lock: "Callable[[], None] | None" = None,
) -> ChaseResult:
    """
    Chase a limit order until filled.

    Args:
        account: Kite account ID (e.g. 'ZG0790')
        symbol: Trading symbol (e.g. 'NIFTY24APR25000CE')
        transaction_type: 'BUY' or 'SELL'
        quantity: Number of lots/shares — the TRUE ORIGINAL total size of
                  the chase. This never changes meaning regardless of
                  `already_filled`; it's what downstream template-attach
                  sizing, logging, and G1-style checks key off of.
        cfg: Chase configuration (defaults used if None)
        on_event: Optional callback(event_type: str, detail: dict) for real-time updates
        algo_order_id: Optional AlgoOrder row id — when set, the chase
                       loop syncs broker_order_id on every successful
                       re-place and passes the id into all
                       _emit_chase_terminal calls. Required for any
                       chased order that has a template attached
                       (Phase 0.5).
        _release_position_lock: 2026-11 fix — release-once callback for
                       the per-(account, symbol, exchange) lock the
                       `chase_order()` wrapper acquired before calling
                       this function. Called as soon as this function
                       either (a) places and syncs its FIRST order, or
                       (b) decides there's nothing to place at all
                       (already fully filled at start) — i.e. once the
                       "position-resolution + order-placement" window
                       this lock protects is over. `None` for direct
                       callers/tests that bypass the public
                       `chase_order()` wrapper entirely (no lock was
                       ever acquired for them, so there's nothing to
                       release).
        already_filled: C4 — quantity already filled by a PRIOR chase
                       cycle before this call started (service-restart
                       recovery). Seeds the chase-wide cumulative-fill
                       counter so the FIRST attempt sizes its order at
                       `quantity - already_filled` instead of the full
                       original `quantity` — recovering a chase always
                       started fresh at full size pre-fix, risking a
                       full duplicate order alongside whatever was still
                       resting at the broker from before the restart.
        already_filled_price: C4 — average fill price for `already_filled`
                       (from the broker's live order-status read at
                       recovery time). Used ONLY when recovery starts
                       already fully filled (`already_filled >= quantity`)
                       — that path finalizes the chase immediately via
                       `_ch_already_filled_at_start`, and the price feeds
                       `_emit_chase_terminal`'s `final_price`, which gates
                       whether auto-TP/template-attach fire. A 0.0 here
                       silently skips attaching exits for an already-
                       filled recovery.

    Returns:
        ChaseResult with fill details
    """
    # FUTURE (not yet implemented): each call to chase_order() is its own
    # independent coroutine/task — multiple orders chase concurrently with
    # no coordination between them (see actions_live.py's
    # chase_close_positions, which explicitly fires one asyncio task per
    # position "so multiple positions close concurrently"). Nothing today
    # caps the AGGREGATE rate of cancel/replace actions this function's
    # concurrent instances send to the broker. A shared rate limiter
    # (token bucket, not a semaphore — the constraint is actions-per-SECOND,
    # not max-concurrent) acquired once per actual broker action (around
    # the cancel + replace calls below) would bound that aggregate rate
    # without touching each chase's own independent pricing/retry logic.
    # Relevant for two reasons: Kite's own API rate limits, and SEBI's
    # retail-algo framework auto-tagging any order stream exceeding ~10
    # orders/second as "algo" (see docs/proposals/ORDER_LIFECYCLE_DATA_MODEL.md
    # §9). Deliberately out of scope for Sprint 1b — logging only, no
    # behavior change — flagged here so it isn't lost.
    from backend.shared.helpers.utils import is_prod_branch
    if not is_prod_branch():
        logger.warning("[CHASE] chase_order called on non-prod branch — aborting")
        return await _ch_not_started(account, symbol, transaction_type, quantity, algo_order_id,
                                     ChaseStatus.CANCELLED, "non-prod branch")

    if cfg is None:
        cfg = _chase_default_cfg()

    # C3 — Market-hours pre-flight: chase places LIMIT orders which the
    # broker rejects instantly when the exchange is closed. Fail fast here
    # to avoid burning all max_attempts against a closed market.
    # Uses _symbol_exchange_open (not is_any_segment_open) so an NFO chase
    # is blocked during the 09:00–09:15 MCX-only window. Lazy import avoids
    # the known circular dep with agent_engine.
    try:
        from backend.api.algo.agent_engine import (  # circular: lazy OK
            _symbol_exchange_open, _build_now_ctx, _prewarm_special_sessions_for_exchange,
        )
        # Pre-warm from this async context before the sync _build_now_ctx()
        # call below (2026-10-20 fix) — closes the cold-cache gap for this
        # call site specifically.
        await _prewarm_special_sessions_for_exchange(cfg.exchange)
        if not _symbol_exchange_open(cfg.exchange, _build_now_ctx(), symbol):
            logger.warning(
                "[CHASE] %s closed — chase not started for %s on %s",
                cfg.exchange, symbol, account,
            )
            return await _ch_not_started(account, symbol, transaction_type, quantity, algo_order_id,
                                         ChaseStatus.FAILED, f"{cfg.exchange} closed — chase not started")
    except Exception as _mh_e:
        logger.warning("[CHASE] market-hours check failed (proceeding): %s", _mh_e)

    # Bug 1 fix (2026-09-30) — capture the PRE-fill net position now,
    # before the first order of this chase is placed, so the downstream
    # offsetting-position check (fired after a fill) can compare against
    # genuine pre-fill state instead of re-reading a post-fill snapshot.
    # No-op when algo_order_id is None (see _ch_seed_pre_fill_net_qty).
    await _ch_seed_pre_fill_net_qty(algo_order_id, account, cfg.exchange, symbol)
    await _ch_mark_row_chased(algo_order_id)  # before any placement (#216)

    result = ChaseResult(
        account=account, symbol=symbol,
        transaction_type=transaction_type, quantity=quantity,
    )

    emit = _ch_make_emit(on_event, account, symbol, transaction_type, quantity)
    current_order_id = None
    consecutive_errors = 0        # reset on any successful broker call
    # Operator instruction (2026-10): count BACK-TO-BACK price-shaped
    # REJECTED outcomes — a second one in a row holds the row instead of
    # placing a third attempt. Reset on any non-reject poll signal (see
    # `_ch_handle_poll_signal`).
    consecutive_price_rejections = 0
    last_placed_price: float = 0.0  # enforces minimum 1-tick movement per attempt

    # C2/C4 — cumulative_filled is the chase-WIDE running total across
    # every order placed this cycle (seeded from `already_filled` on
    # restart recovery). current_order_filled tracks how much of the
    # CURRENTLY resting order's own fill has already been folded into
    # cumulative_filled — reset to 0 every time a fresh order is placed.
    cumulative_filled    = max(0, int(already_filled or 0))
    current_order_filled = 0
    remaining_qty         = max(0, quantity - cumulative_filled)

    # C4 — recovery may have started already fully filled (the resting
    # order from before the restart finished in the gap between the
    # crash and this recovery running). Nothing to chase in that case;
    # finalize immediately rather than placing a 0-qty order
    # (BrokerInputError) or a full duplicate at `quantity`.
    _already_done = _ch_already_filled_at_start(
        quantity, cumulative_filled, remaining_qty,
        result, symbol, transaction_type, algo_order_id, emit,
        already_filled_price,
    )
    if _already_done is not None:
        # 2026-11 fix — nothing will ever be placed this cycle; the
        # position-resolution window the lock protects is already over.
        _ch_release_position_lock_if_set(_release_position_lock)
        return _already_done

    # 2026-10-23 chase robustness (fix #3B) — "real progress" = a fill
    # (full or partial) or a confirmed cancel-and-replace cycle
    # completing for a previously-resting order. Deliberately NOT
    # "_early is None", which is also true in the cancelled_continue/
    # nothing-was-resting case and would never fire. Checked against
    # `_ch_stuck_ceiling_seconds(cfg)` at the top of every iteration.
    _last_progress_mono = _time.monotonic()

    for attempt in range(1, cfg.max_attempts + 1):
        result.attempts = attempt
        result.status = ChaseStatus.CHASING

        # 2026-10-23 chase robustness (fix #3B + #8a) — one combined
        # per-iteration guard call (kept as ONE call site so this
        # function's own branch count doesn't grow by more than one
        # `if` for two unrelated safety checks — see the CC-gate note on
        # `_ch_loop_guards`'s own docstring).
        _guard_result = await _ch_loop_guards(
            algo_order_id=algo_order_id, attempt=attempt,
            last_progress_mono=_last_progress_mono, cfg=cfg,
            account=account, symbol=symbol, transaction_type=transaction_type,
            quantity=quantity, current_order_id=current_order_id,
            cumulative_filled=cumulative_filled, current_order_filled=current_order_filled,
            result=result, emit=emit, agent_id=agent_id,
        )
        if _guard_result is not None:
            return _guard_result

        _cum_before_iteration = cumulative_filled

        try:
            # Get market depth
            depth = await _run(_get_depth, account, cfg.exchange, symbol)
            price = _ch_price_for_attempt(depth, transaction_type, attempt, cfg, symbol)  # #111

            if price <= 0:
                logger.warning(f"Chase {symbol}: no valid price from depth at attempt {attempt}")
                await asyncio.sleep(cfg.interval_seconds)
                continue

            # Minimum 1-tick progression guard — when the bid-ask spread is
            # 1–2 ticks wide, spread × aggression_step × 0.5 is sub-tick and
            # _calc_limit_price can return the same snapped price for several
            # consecutive attempts. Force at least 1-tick movement so the
            # operator sees real price progression in the chase panel.
            # Extracted to `_ch_apply_min_tick_progression` (2026-10) to
            # keep chase_order's own cyclomatic complexity within the
            # project's radon gate — no behavior change.
            price = _ch_apply_min_tick_progression(
                price, last_placed_price, attempt, transaction_type, cfg, symbol, depth,
            )

            if attempt == 1:
                result.initial_price = price

            # Cancel previous order + capture any fill that landed on it
            # between its last regular poll and the cancel (C2) — a
            # cancelled limit order's filled_quantity freezes once the
            # cancel confirms, so reading post-cancel closes the race
            # window rather than merely narrowing it.
            cumulative_filled, current_order_filled, remaining_qty, _early = (
                await _ch_cancel_and_capture(
                    account, current_order_id, cfg, symbol, attempt, emit,
                    quantity, remaining_qty, cumulative_filled, current_order_filled,
                    algo_order_id, result, transaction_type, agent_id=agent_id,
                )
            )
            if _early is not None:
                # The just-cancelled order actually finished in the race
                # window before our cancel landed — nothing left to
                # chase. Placing a 0-qty order here would trip a
                # BrokerInputError and incorrectly mark the chase FAILED
                # even though it's already complete.
                return _early

            # 2026-10-23 fix #3B — a confirmed cancel-and-replace cycle
            # completing for a PREVIOUSLY-resting order counts as real
            # progress (captured before `current_order_id` is overwritten
            # by the fresh placement below).
            _confirmed_cancel_this_iter = bool(current_order_id)

            # Place new order
            try:
                current_order_id = await _run(
                    _place_order, account, symbol, transaction_type, remaining_qty, price, cfg
                )
            except TimeoutError:
                # 2026-10-23 fix #3A-2 — a place-order call that timed out
                # is NOT a generic recoverable error: `_run`'s underlying
                # worker thread may still be running and the order may
                # actually land, with its real order_id discarded by the
                # timeout. Caught HERE (before the outer `except
                # Exception` below, which would otherwise treat an
                # untyped TimeoutError as recoverable-and-retry) so this
                # never places a second live order on top of a possibly-
                # already-landed first one. Hard stop, no retry.
                return await _ch_abort_ambiguous_place_timeout(
                    result, account, symbol, transaction_type, quantity, cfg,
                    algo_order_id, emit, attempt, agent_id=agent_id,
                )
            current_order_filled = 0  # fresh order — starts unfilled
            consecutive_errors = 0   # successful placement resets the error streak
            last_placed_price = price  # track for minimum-tick progression check
            result.order_id = current_order_id
            logger.info(f"Chase {symbol}: attempt {attempt}/{cfg.max_attempts} "
                        f"— {transaction_type} {remaining_qty} @ {price} (order {current_order_id})")
            emit("order_placed", {"order_id": current_order_id, "price": price, "attempt": attempt})
            # Phase 0.5 — keep the AlgoOrder row's broker_order_id in
            # lockstep with the chase loop's current order so the
            # terminal handler + postback handler + chase panel all
            # see the LATEST broker id, not the FIRST one.
            _synced = await _sync_algo_order_id(
                algo_order_id, current_order_id,
                current_limit=price,
                interval_seconds=cfg.interval_seconds,
                attempt=attempt,
            )
            if not _synced:
                # 2026-10 audit fix — the AlgoOrder row this chase is
                # driving already finalized to a terminal status (a
                # racing postback), so the order we JUST placed can no
                # longer be tracked by this row. Stop immediately —
                # placing further orders would only compound an
                # already-untracked situation. _sync_algo_order_id has
                # already logged CRITICAL and fired the operator alert.
                return await _ch_abort_on_sync_race(
                    result, account, current_order_id, cfg,
                    algo_order_id, symbol, transaction_type, quantity, emit,
                )
            # 2026-11 fix — the first order of this chase cycle is now
            # placed AND synced to the AlgoOrder row: the
            # "position-resolution + order-placement" window the
            # per-(account, symbol, exchange) lock protects is over.
            # Release here (idempotent — a no-op on attempt 2+) so the
            # lock is never held across the sleep/poll/cancel-and-replace
            # portion of the loop below.
            _ch_release_position_lock_if_set(_release_position_lock)
            # Sprint 1b-i — chase_modify timeline event, mirroring
            # paper.py's write_event pattern. No-op for attempt 1 (the
            # initial placement) and for a None algo_order_id.
            await _ch_write_chase_modify_event(
                algo_order_id, attempt, transaction_type,
                remaining_qty, price, current_order_id,
            )

            # Audit fix (C-2) — operator-kill race: re-check the NEW id
            # immediately after place_order so a kill in the replace window
            # takes effect before the sleep, not one iteration later.
            if await _ch_post_replace_kill_check(
                account, current_order_id, cfg, result,
                symbol, transaction_type, quantity, attempt, algo_order_id, emit,
            ):
                return result

            # Wait for fill
            await asyncio.sleep(cfg.interval_seconds)

            signal, remaining_qty, cumulative_filled, current_order_filled = await _chase_poll_status(
                account, current_order_id, cfg, symbol, transaction_type,
                quantity, result, attempt, remaining_qty, algo_order_id, emit,
                cumulative_filled, current_order_filled, agent_id=agent_id,
            )
            done, current_order_id, consecutive_price_rejections = await _ch_handle_poll_signal(
                signal, current_order_id, cfg, symbol,
                consecutive_price_rejections=consecutive_price_rejections,
                account=account, transaction_type=transaction_type, quantity=quantity,
                algo_order_id=algo_order_id, result=result, emit=emit,
                agent_id=agent_id,
            )
            if done:
                return result

            # 2026-10-23 fix #3B — update the stuck-detector's "last real
            # progress" clock when THIS iteration made any: a confirmed
            # cancel-and-replace cycle for a previously-resting order, or
            # a fill (full or partial) increasing `cumulative_filled`.
            if _confirmed_cancel_this_iter or cumulative_filled > _cum_before_iteration:
                _last_progress_mono = _time.monotonic()

        except Exception as e:
            abort, consecutive_errors = await _ch_handle_attempt_error(
                e, consecutive_errors, attempt, symbol,
                account, transaction_type, quantity, current_order_id,
                cfg, result, emit, algo_order_id, agent_id=agent_id,
                cumulative_filled=cumulative_filled,
                current_order_filled=current_order_filled,
            )
            if abort is not None:
                return abort

    return await _ch_exhaust_max_attempts(
        result, current_order_id, cfg,
        account, symbol, transaction_type, quantity, algo_order_id, emit,
        agent_id=agent_id,
        cumulative_filled=cumulative_filled,
        current_order_filled=current_order_filled,
    )


# Re-exports of helpers moved to sibling modules (tests and callers patch/import
# these names on this module). Imported last: the siblings resolve chase globals
# through this module at call time.
from backend.api.algo.chase_terminal import (  # noqa: E402,F401
    _ch_capture_pre_fill_net_qty,
    _ch_seed_pre_fill_net_qty,
    _ch_apply_pre_fill_net_qty_to_snap,
    _ch_is_offsetting_sign,
    _ch_not_started,
    _chase_apply_terminal_mutation,
    _chase_snapshot_algo_row,
    _chase_terminal_update_db,
    _ch_maybe_fire_auto_tp,
    _chase_terminal_fire_fill_hooks,
    _emit_chase_terminal,
)
from backend.api.algo.chase_state import (  # noqa: E402,F401
    mark_killed,
    is_killed,
    mark_order_killed,
    is_order_killed,
    _ch_mark_chase_active,
    _ch_mark_chase_inactive,
    is_chase_active,
    _ch_mark_ambiguous_abort,
    _ch_pop_ambiguous_abort,
    _ch_backstop_reconcile_one,
    _ch_append_superseded_id, _ch_clear_row_broker_id, _ch_cfg_with_tag, _ch_mark_row_chased,
    _CH_FILL_BOOK, _ch_vwap_note, _ch_vwap_pop,
)
from backend.api.algo.chase_broker import (  # noqa: E402,F401
    _get_broker,
    _get_depth,
    _ch_snap_sell_price,
    _ch_snap_buy_price,
    _ch_extract_best_bid_ask,
    _calc_limit_price,
    _instrument_specs,
    _lot_size_sync,
    _tick_size_sync,
    _snap_to_tick,
    _ch_apply_min_tick_progression,
    _place_order,
    _cancel_order,
    _order_status,
    _run,
)
from backend.api.algo.chase_close_pricing import price_for_attempt as _ch_price_for_attempt  # noqa: E402,F401
from backend.api.algo.chase_poll import (  # noqa: E402,F401
    _sync_algo_order_id,
    _ch_apply_broker_sync_fields,
    _ch_alert_sync_final_status_race,
    _ch_compute_new_filled,
    _ch_partial_fill_no_change,
    _ch_write_partial_fill_row,
    _record_partial_fill,
    _ch_mcx_lots_broker,
    _ch_reverse_translate_mcx_filled,
    _ch_poll_handle_complete,
    _ch_poll_handle_rejected,
    _ch_poll_handle_cancelled,
    _chase_poll_status,
    _chase_default_cfg,
)
from backend.api.algo.chase_errors import (  # noqa: E402,F401
    _chase_abort_on_consecutive_errors,
    _ch_hold_on_repeated_rejection,
    _ch_handle_poll_signal,
    _ch_handle_attempt_error,
    _ch_exhaust_max_attempts,
    _ch_abort_on_sync_race,
    _ch_make_emit,
    _ch_write_order_event,
    _ch_write_chase_modify_event,
    _ch_write_cancel_confirmed_event,
    _ch_cancel_previous,
)
from backend.api.algo.chase_cancel import (  # noqa: E402,F401
    _ch_capture_late_fill,
    _ch_final_cancel_and_confirm,
    _ch_already_filled_at_start,
    _ch_build_cancel_unconfirmed_abort,
    _ch_cancel_and_capture,
    _ch_zero_remaining_fill,
    _ch_post_replace_kill_check,
    _ch_stuck_ceiling_seconds,
    _ch_check_external_final_status,
    _ch_periodic_broker_truth_check,
    _ch_external_final_status_result,
    _ch_abort_stuck,
    _ch_abort_ambiguous_place_timeout,
)
