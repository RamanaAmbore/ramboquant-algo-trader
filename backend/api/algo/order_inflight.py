"""The shared "is this contract already being worked" gate (#224).

`position_busy()` is the one check used before an agent close, held close,
chase-close, place-order, expiry staging and a held-order release.
`claim_or_refuse()` adds the skip log, audit and alert.

Database-backed (not pure) — deliberately NOT part of `order_hold.py`,
whose own docstring commits to "no database, no broker calls".
"""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_EXP_IN_FLIGHT_STATUSES = ("HELD", "OPEN", "CANCEL_FAILED")


@dataclass(frozen=True)
class Holder:
    """Who holds a contract. `order_id` is None when the rows could not be
    read (unknown is treated as busy)."""
    order_id: "int | None"
    agent_id: "int | None" = None
    status: str = "UNKNOWN"
    source: str = ""

    def describe(self) -> str:
        if self.order_id is None:
            return "the order rows could not be read"
        return f"order #{self.order_id} ({self.status}, {self.source or 'manual'})"


def _still_holding(rows: list, exclude_id: "int | None", cancelled) -> list:
    """The matched rows that still hold: ended since the book was read, or this
    session (or chased now), not just cancelled by this chain, and for a
    release only older HELD rows."""
    from backend.api.algo.chase import is_chase_active
    from backend.api.algo.expiry_freeze import session_date_of
    today = session_date_of(datetime.now(timezone.utc))
    rows = [r for r in rows
            if r.status not in _EXP_IN_FLIGHT_STATUSES
            or session_date_of(r.created_at) == today or is_chase_active(r.id)]
    if cancelled:
        rows = [r for r in rows if r.status not in ("OPEN", "CANCEL_FAILED")
                or str(r.broker_order_id) not in cancelled]
    if exclude_id is not None:
        rows = [r for r in rows if r.status != "HELD" or r.id < exclude_id]
    return rows


def _holding_filters(read_at: "datetime | None") -> list:
    from sqlalchemy import and_, or_
    from backend.api.models import AlgoOrder
    holds = AlgoOrder.status.in_(_EXP_IN_FLIGHT_STATUSES)
    if read_at:
        holds = or_(holds, and_(AlgoOrder.status == "FILLED", AlgoOrder.filled_at >= read_at),
                    and_(AlgoOrder.ended_at >= read_at, or_(
                        AlgoOrder.status == "FILLED", AlgoOrder.filled_quantity > 0)))
    return [AlgoOrder.mode == "live", holds]


async def _select_rows(filters: list) -> list:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    async with async_session() as s:
        return (await s.execute(
            select(AlgoOrder).where(*filters).order_by(AlgoOrder.id)
        )).scalars().all()


async def holding_rows(
    account: str, exchange: str, symbol: str, product: "str | None",
    *, exclude_id: "int | None" = None, read_at: "datetime | None" = None,
    cancelled: "set | frozenset" = frozenset(),
) -> list:
    """Every row that holds the contract (`position_busy`'s rule), oldest
    first. Raises when the rows cannot be read."""
    from sqlalchemy import func
    from backend.api.models import AlgoOrder
    # account / symbol keep their index; both spellings are matched.
    filters = [
        AlgoOrder.account.in_({account, account.upper()}),
        AlgoOrder.symbol.in_({symbol, symbol.upper()}),
        func.upper(AlgoOrder.exchange) == exchange.upper(),
        *_holding_filters(read_at),
    ]
    if product is not None:
        filters.append(func.upper(AlgoOrder.product) == product.upper())
    if exclude_id is not None:
        filters.append(AlgoOrder.id != exclude_id)
    rows = await _select_rows(filters)
    return _still_holding(rows, exclude_id, cancelled) if rows else []


def _contract_key(account: str, exchange: str, symbol: str, product) -> tuple:
    return tuple(str(v or "").upper() for v in (account, exchange, symbol, product))


def _holder(r) -> Holder:
    return Holder(r.id, r.agent_id, r.status, str(r.source or ""))


async def held_contracts(accounts: set, read_at: "datetime | None" = None) -> dict:
    """{contract key: Holder} for a batch, in one read, so a held contract costs
    no preflight. Only a skip list: `claim_or_refuse` still checks under the
    lock before any row is written. Unreadable = empty."""
    from backend.api.models import AlgoOrder
    led = _LEDGER.get()
    done = led.root.cancelled if led else frozenset()
    names = {n for a in accounts for n in (a, a.upper())}
    try:
        rows = await _select_rows([AlgoOrder.account.in_(names), *_holding_filters(read_at)])
        rows = _still_holding(rows, None, done) if rows else []
    except Exception as e:
        logger.warning(f"Held contracts not read for this batch: {e}")
        return {}
    return {_contract_key(r.account, r.exchange, r.symbol, r.product): _holder(r) for r in rows}


async def refuse_if_held(agent, action: str, account: str, exchange: str, symbol: str,
                         product: str, side: str, qty: int, held: dict) -> bool:
    """True when the batch read shows the contract held; the refusal is recorded."""
    holder = held.get(_contract_key(account, exchange, symbol, product))
    if holder is None:
        return False
    await _report_refusal(agent, action, (account, exchange, symbol, product), holder, side,
                          qty, "", quiet_own=True, log=True, led=_LEDGER.get())
    return True


async def position_busy(
    account: str, exchange: str, symbol: str, product: "str | None",
    *, exclude_id: "int | None" = None, read_at: "datetime | None" = None,
    cancelled: "set | frozenset" = frozenset(), ignore: "set | frozenset" = frozenset(),
) -> "Holder | None":
    """#224: the one "is this contract already being worked" check. The key is
    the exact contract per account and product, with no side. None = free.

    Holds: a live-mode row that is HELD, OPEN or CANCEL_FAILED, from the
    current session (`expiry_freeze.session_date_of`) or with a chase running
    now. Paper, shadow, sim and draft rows place nothing at the broker.
    It reads the database only: a CANCEL_FAILED row holds until
    `cancel_failed_reconciler` has confirmed it ended. `product=None` matches
    every product.

    `exclude_id` is the row being released: it never holds against itself,
    and of the other HELD rows only an older one (lower id) does, so two held
    rows on one contract cannot block each other for ever.

    `read_at` is when the caller's position book was read. A row that filled
    at or after that (or part filled and ended then) also holds.

    `cancelled` are broker order ids the broker has just confirmed cancelled
    for this chain: the row may still read OPEN.

    `ignore` are rows this chain has just cleared (#224 takeover).

    A lookup failure returns an unknown `Holder`: nothing is placed.
    """
    try:
        rows = await holding_rows(account, exchange, symbol, product, exclude_id=exclude_id,
                                  read_at=read_at, cancelled=cancelled)
        return next((_holder(r) for r in rows if r.id not in ignore), None)
    except Exception as e:
        logger.warning(
            f"Position check failed for {symbol}, treating it as busy "
            f"rather than risking a duplicate order: {e}"
        )
        return Holder(None)


def read_mark(at: "datetime | None" = None) -> datetime:
    """The `read_at` for a book read at `at` (now when not given or naive):
    the broker position cache can be this much older than the read."""
    if at is None or at.tzinfo is None:
        at = datetime.now(timezone.utc)
    return at - timedelta(seconds=30)


_LOCKS: "dict[tuple[str, str], asyncio.Lock]" = {}


def position_lock(account: str, symbol: str) -> asyncio.Lock:
    """Held across "check, then write the order row", so two tasks of this
    process cannot both find the contract free."""
    return _LOCKS.setdefault((account, symbol), asyncio.Lock())


# ── Outcome ledger ──────────────────────────────────────────────────────────
@dataclass
class Ledger:
    """What the gate decided inside one fire / chain / action."""
    parent: "Ledger | None" = None
    placed: int = 0
    refused: int = 0
    foreign: int = 0     # refused because of somebody else's order
    ran: int = 0         # actions that did something (set by `execute()`)
    holds: list = field(default_factory=list)   # what was refused, and the holder
    cancelled: set = field(default_factory=set)   # kept on the root

    def note(self, what: str, by: int = 1) -> None:
        node = self
        while node is not None:
            setattr(node, what, getattr(node, what) + by)
            node = node.parent

    def hold(self, text: str) -> None:
        node = self
        while node is not None:
            node.holds.append(text)
            node = node.parent

    @property
    def root(self) -> "Ledger":
        return self.parent.root if self.parent else self

    @property
    def blocked(self) -> bool:
        return bool(self.refused) and not self.placed


_LEDGER: "ContextVar[Ledger | None]" = ContextVar("position_ledger", default=None)


def current_ledger() -> "Ledger | None":
    return _LEDGER.get()


@contextmanager
def ledger(parent: "Ledger | None" = None):
    """Collect gate outcomes; counts propagate to the enclosing ledger."""
    led = Ledger(parent=parent or _LEDGER.get())
    token = _LEDGER.set(led)
    try:
        yield led
    finally:
        _LEDGER.reset(token)


def note_ran() -> None:
    """An action did something this fire must not repeat, such as a REJECTED row."""
    led = _LEDGER.get()
    if led:
        led.note("ran")


def note_cancelled(order_ids: list) -> None:
    """Broker order ids a cancel in this chain has had confirmed."""
    led = _LEDGER.get()
    if led:
        led.root.cancelled.update(str(i) for i in order_ids if i)


async def withdraw(agent, action: str, symbol: str, reason: str) -> None:
    """The gate let it through but nothing was staged: a skip, not a success."""
    led = _LEDGER.get()
    if led:
        led.note("placed", -1)
        led.note("refused")
    await _log_skip(agent, action, symbol, reason)


# One alert per (acting agent, contract, holder) until the contract is free.
_EPISODES: set = set()


async def _take_over(holder, agent, action: str, key: tuple, side: str, qty: int,
                     read_at, proceed, done) -> tuple:
    """(remaining holder, quantity granted, why nothing) after a loss stop or
    expiry close has tried to clear a profit-booking order."""
    from backend.api.algo import order_takeover
    account, exchange, symbol, product = key
    taken = await order_takeover.clear_profit_booking(
        agent, action, account, exchange, symbol, product, side, qty, read_at, proceed)
    if taken is None:
        return holder, True, ""
    remaining, why, cleared = taken
    if not remaining:
        return holder, True, why
    # Fills up to now are in the fresh position read, so no `read_at` here.
    holder = await position_busy(account, exchange, symbol, product,
                                 cancelled=done, ignore=cleared)
    return holder, remaining, why


async def _cleared_for_a_stop(agent, account, exchange, symbol, product) -> bool:
    """True when a profit-booking agent's contract was cleared this session."""
    from backend.api.algo import order_takeover
    cls = await order_takeover.order_class(getattr(agent, "id", None))
    return (cls == order_takeover.PROFIT_BOOKING
            and await order_takeover.cleared_this_session(account, exchange, symbol, product))


async def _report_refusal(agent, action: str, key: tuple, holder: Holder, side: str, qty: int,
                          why: str, *, quiet_own: bool, log: bool, led) -> None:
    """Skip log, ledger, and one audit and alert per episode."""
    account, exchange, symbol, product = key
    agent_id = getattr(agent, "id", None)
    # An agent re-scanning its own pending order is the normal quiet skip.
    own = quiet_own and agent_id is not None and holder.agent_id == agent_id
    if led:
        led.note("refused")
        if not own:
            led.note("foreign")
    slug = getattr(agent, "slug", None) or "unknown"
    reason = f"{side} {qty} {symbol} ({exchange}, {product}) is held by {holder.describe()}"
    if why:
        reason = f"{reason}; {why}"
    logger.info(f"[POSITION] {slug}: {action} skipped: {reason}")
    if led and not own:
        from backend.shared.helpers.utils import mask_account
        led.hold(f"{action} refused on {mask_account(account)}: {reason}")
    if log:
        await _log_skip(agent, action, symbol, reason)
    if own:
        return
    episode = (agent_id, key, holder.order_id, why)
    if episode not in _EPISODES:
        _EPISODES.add(episode)
        _audit_skip(slug, agent_id, action, account, reason)
        await _alert_refused(slug, agent_id, action, account, exchange, symbol, side, qty, reason)


async def claim_or_refuse(
    agent, action: str, account: str, exchange: str, symbol: str,
    product: "str | None", side: str, qty: int,
    *, exclude_id: "int | None" = None, read_at: "datetime | None" = None, proceed=None,
) -> "bool | int":
    """True = the contract is free, go ahead. False = place nothing: the skip
    is logged, and when somebody else holds it, audited and alerted once.

    An int = a loss stop or expiry close cleared a profit-booking order
    (`order_takeover`): place that quantity. `proceed` is awaited before
    anything is cancelled, for a caller that may still decide not to place."""
    led = _LEDGER.get()
    done = led.root.cancelled if led else frozenset()
    holder = await position_busy(account, exchange, symbol, product,
                                 exclude_id=exclude_id, read_at=read_at, cancelled=done)
    key = (account, exchange, symbol, product)
    granted, why = True, ""
    if holder is not None:
        holder, granted, why = await _take_over(
            holder, agent, action, key, side, qty, read_at, proceed, done)
    elif await _cleared_for_a_stop(agent, account, exchange, symbol, product):
        if led:
            led.note("refused")
        if exclude_id is None:
            await _log_skip(agent, action, symbol,
                            "cleared for a loss stop or expiry close this session")
        return False
    if holder is None:
        _EPISODES.difference_update({e for e in _EPISODES if e[1] == key})
        if led:
            led.note("placed")
        return granted
    await _report_refusal(agent, action, key, holder, side, qty, why,
                          quiet_own=exclude_id is None, log=exclude_id is None, led=led)
    return False


async def release_refusal(row, category: "str | None") -> "str | None":
    """Why this held row cannot be released now, else None."""
    source = str(getattr(row, "source", "") or "")
    slug = source.removeprefix("agent:") if source.startswith("agent:") else (category or "release")
    if category == "expiry_close":
        slug = "expiry-close"
    agent = SimpleNamespace(id=getattr(row, "agent_id", None), slug=slug)
    free = await claim_or_refuse(
        agent, "release", row.account, row.exchange, row.symbol, row.product,
        row.transaction_type, int(row.quantity), exclude_id=row.id, read_at=read_mark())
    return None if free else "another order is working on this position"


async def _log_skip(agent, action: str, symbol: str, reason: str) -> None:
    try:
        from backend.api.algo.events import log_event
        await log_event(
            agent, "action_skipped", f"Action {action} skipped: {reason}",
            {"action_type": action, "symbol": symbol, "skip_reason": reason,
             "agent_kind": getattr(agent, "kind", None)},
            sim_mode=False, mode="live",
        )
    except Exception as e:
        logger.warning(f"action_skipped log_event failed: {e}")


def _audit_skip(slug: str, agent_id, action: str, account: str, reason: str) -> None:
    try:
        from backend.api.audit import write_audit_event
        from backend.shared.helpers.utils import mask_account
        write_audit_event(
            category="agent.action", action=f"AGENT_{action.upper()}_SKIPPED",
            actor_username=f"agent:{slug}", actor_role="system",
            target_type="agent", target_id=str(agent_id) if agent_id else None,
            summary=f"{action} skipped acct={mask_account(account)}: {reason}"[:1000],
            status_code=409,
        )
    except Exception as e:
        logger.warning(f"refusal audit failed: {e}")


async def _alert_refused(slug, agent_id, action, account, exchange, symbol,
                         side, qty, reason) -> None:
    """Expiry closes and loss stops are urgent; others are an order alert."""
    try:
        from backend.shared.helpers.alert_utils import (
            _DISPATCH_LOGGER, send_order_failure_alert)
        from backend.shared.helpers.utils import mask_account
        from backend.api.algo import order_takeover
        if (action == "expiry_close" or slug == "expiry-close"   # release_refusal's name
                or await order_takeover.order_class(agent_id) in order_takeover.PRIORITY_CLASSES):
            body = f"Nothing placed. Account {mask_account(account)}: {reason}"
            _DISPATCH_LOGGER.warning(
                f"[POSITION-BUSY] {body}",
                extra={"tags": ["agent", "alert"], "alert_event": "agent_close_hold",
                       "title": f"{action} refused: {slug}", "body": body,
                       "action_required": True, "agent_id": agent_id, "agent_name": slug},
            )
            return
        await asyncio.to_thread(
            send_order_failure_alert,
            account=account, symbol=symbol, exchange=exchange, side=side, qty=qty,
            mode="live", source=f"agent:{slug}", error=f"{action} skipped: {reason}",
            agent_id=agent_id, bypass_gates=True,
        )
    except Exception as e:
        logger.warning(f"refusal alert failed: {e}")


async def _exp_verify_cancel_failed_leg(row, snapshot: "dict | None" = None,
                                        *, alert_unknown: bool = True) -> bool:
    """Re-verify ONE `CANCEL_FAILED` `AlgoOrder` row against real broker
    truth. Returns True when the row must STILL be treated as
    in-flight (blocking); False when it is confirmed resolved and safe
    to allow a fresh close to be staged/placed for this leg.

    Three outcomes, matching `get_broker_order_truth`'s own contract —
    never a silent guess:
      - genuinely terminal (cancelled/rejected/expired, or filled) →
        not blocking. A genuine fill is reconciled onto the row via
        `apply_order_truth` (writes the FIFO ledger on FILLED) so the
        row doesn't sit at CANCEL_FAILED forever once the real outcome
        is known.
      - confirmed still resting at the broker → stays blocking. Alerts
        as stale UNLESS a live chase is already working this exact
        `algo_order_id` (`chase.is_chase_active`) — a chase genuinely
        in progress is not "silently unmanaged", so no alert.
      - truth unavailable (lookup failed, or no usable broker id) →
        stays blocking, and always alerts (never silently guessed).
    """
    from backend.api.routes.orders_helpers import get_broker_order_truth
    from backend.api.algo.chase import is_chase_active
    from backend.api.algo.order_poll import reconcile_row_and_followup

    try:
        truth = await (get_broker_order_truth(row.broker_order_id) if snapshot is None
                       else get_broker_order_truth(row.broker_order_id, snapshot))
    except Exception as e:
        logger.error(
            f"CANCEL_FAILED order {row.id} ({row.symbol}, {row.account}) — "
            f"broker truth lookup failed: {e}. Staying blocked; needs manual review."
        )
        if alert_unknown:
            _exp_alert_cancel_failed_stale(row, f"broker truth lookup failed: {e}")
        return True

    if not truth.available:
        logger.error(
            f"CANCEL_FAILED order {row.id} ({row.symbol}, {row.account}) — "
            f"broker truth unavailable. Staying blocked; needs manual review."
        )
        if alert_unknown:
            _exp_alert_cancel_failed_stale(row, "broker truth unavailable")
        return True

    if truth.algo_status is None:
        # Confirmed still resting at the broker (not yet terminal).
        if not is_chase_active(row.id):
            logger.error(
                f"CANCEL_FAILED order {row.id} ({row.symbol}, {row.account}) — "
                f"confirmed still resting at the broker with no active chase. "
                f"Staying blocked; needs manual review."
            )
            _exp_alert_cancel_failed_stale(
                row, "confirmed still resting at the broker with no active chase")
        return True

    # Genuinely terminal: settle it with the shared follow-up (correction alert,
    # ws-resubscribe). It refuses a row a chase now owns or a stale order id.
    try:
        return await reconcile_row_and_followup(row, snapshot, source="cancel-failed") is None
    except Exception as e:
        logger.warning(f"Reconcile of CANCEL_FAILED order {row.id} failed: {e}")
        return True


# In-process dedup for the alert below — keyed by AlgoOrder.id, same
# convention as `background.py:_AUTO_RELEASE_FAILED_ALERTED`. A stale
# CANCEL_FAILED leg is re-checked on every re-scan; without this it
# would page the operator again every ~30 minutes for the same row.
_CANCEL_FAILED_ALERTED: set[int] = set()


def _exp_alert_cancel_failed_stale(row, reason: str) -> None:
    """Action-required alert for a CANCEL_FAILED leg that could not be
    confirmed resolved — never a silent `logger.error` alone, which
    only reaches the generic ERROR_AGENT catch-all (Telegram only, with
    its own repeat-gate). `bypass_gates=True` so a closed-market gate
    never suppresses a genuine "this leg may still need manual
    attention" warning on expiry day. One alert per row for the process
    lifetime (ids are never reused)."""
    if row.id in _CANCEL_FAILED_ALERTED:
        return
    _CANCEL_FAILED_ALERTED.add(row.id)
    try:
        from backend.shared.helpers.alert_utils import send_order_failure_alert
        send_order_failure_alert(
            account=row.account, symbol=row.symbol, exchange=row.exchange,
            side=row.transaction_type, qty=int(row.quantity), mode="live",
            source="expiry-cancel-failed-reverify",
            error=(
                f"CANCEL_FAILED order {row.id} could not be confirmed resolved: "
                f"{reason}. It holds the contract until the broker confirms; check "
                f"the order book and the position."
            ),
            bypass_gates=True,
        )
    except Exception as e:
        logger.warning(f"CANCEL_FAILED alert itself failed for order {row.id}: {e}")
