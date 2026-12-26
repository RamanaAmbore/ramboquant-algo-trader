"""Terminal escalation for expiry closes (#114).

Nothing used to look, near the close or after it, for expiry legs that
never got filled. Two steps, both offsets from the resolved close of the
leg's exchange (`expiry_cycle_offsets`):

  urgent  close - N min .. close   "legs still open" (HELD / OPEN /
                                   UNFILLED / CANCEL_FAILED), action required
  post    close + M min ..         "legs left open at the close": these can
                                   devolve into the future or be assigned

Rows are the expiry auto-close agents' own `AlgoOrder` rows of this
session; only the newest row per leg counts, so a leg re-staged and then
filled is not reported. Read-only: no order is placed or changed here.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.api.algo.expiry_cycle_offsets import offset_minutes
from backend.api.algo.expiry_escalation import episode_already_sent, send_expiry_action_alert
from backend.api.algo.expiry_operator_cancel import is_operator_cancelled_hold
from backend.shared.exchanges import hours_group_for_exchange
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

EXPIRY_CLOSE_AGENT_SLUGS = ("expiry-day-mcx-itm-auto-close", "expiry-day-nse-itm-auto-close")
OPEN_STATUSES = ("HELD", "OPEN", "UNFILLED", "CANCEL_FAILED")
EXCHANGES = ("MCX", "NFO")


def phase_for(now_utc: datetime, close_utc: datetime) -> str | None:
    """'urgent', 'post' or None for `now` against one exchange's close."""
    urgent_from = close_utc - timedelta(minutes=offset_minutes("expiry.urgent_alert_before_close_min"))
    if urgent_from <= now_utc < close_utc:
        return "urgent"
    post_from = close_utc + timedelta(minutes=offset_minutes("expiry.post_close_report_after_min"))
    post_to = post_from + timedelta(minutes=offset_minutes("expiry.post_close_report_window_min"))
    if post_from <= now_utc < post_to:
        return "post"
    return None


def _bucket(exchange: str) -> str:
    return "NFO" if hours_group_for_exchange(exchange) == "equity" else "MCX"


def open_legs(rows, exchange: str) -> list:
    """Newest row per (account, symbol, side) on `exchange`'s bucket whose
    status is still open. `rows` need `.id .account .symbol .exchange
    .transaction_type .quantity .filled_quantity .status`."""
    latest: dict[tuple, object] = {}
    for r in rows:
        if _bucket(r.exchange) != exchange:
            continue
        key = (r.account, r.symbol, r.transaction_type)
        if key not in latest or r.id > latest[key].id:
            latest[key] = r
    # #112: a hold the operator cancelled is not re-staged, so it is listed
    # too: the leg is still open unless it was closed by hand.
    return sorted((r for r in latest.values()
                   if (r.status or "").upper() in OPEN_STATUSES or is_operator_cancelled_hold(r)),
                  key=lambda r: (r.account, r.symbol))


def status_label(row, close_utc=None) -> str:
    if not is_operator_cancelled_hold(row):
        return row.status
    from backend.api.algo.expiry_cycles import cycle_of_instant
    cycle = cycle_of_instant(getattr(row, "created_at", None), close_utc) if close_utc else None
    return f"operator-cancelled in cycle {cycle}, still open" if cycle else \
        "operator-cancelled, still open"


def render_legs(legs, phase: str, exchange: str, close_utc=None) -> tuple[str, str]:
    from backend.shared.helpers.utils import mask_account
    if phase == "urgent":
        mins = int(offset_minutes("expiry.urgent_alert_before_close_min"))
        title = f"{exchange} expiry: {len(legs)} close leg(s) still open, {mins} min to close"
        head = "Not filled yet. Close by hand now if in the money:"
    else:
        title = f"{exchange} expiry: {len(legs)} close leg(s) left open at the close"
        head = ("Not closed before the market shut. An in-the-money leg will be "
                "settled, devolved or assigned by the exchange. Check the book:")
    lines = [head]
    for r in legs:
        left = int(r.quantity or 0) - int(r.filled_quantity or 0)
        lines.append(f"  {mask_account(r.account)} {r.transaction_type} {left} of "
                     f"{int(r.quantity or 0)} {r.symbol} [{status_label(r, close_utc)}] order #{r.id}")
    return title, "\n".join(lines)


async def _fetch_session_rows(now_utc: datetime) -> list:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import Agent, AlgoOrder
    from backend.api.algo.expiry_freeze import session_date_of
    async with async_session() as s:
        ids = (await s.execute(
            select(Agent.id).where(Agent.slug.in_(EXPIRY_CLOSE_AGENT_SLUGS)))).scalars().all()
        if not ids:
            return []
        rows = (await s.execute(
            select(AlgoOrder).where(
                AlgoOrder.agent_id.in_(ids), AlgoOrder.mode == "live",
                AlgoOrder.created_at >= now_utc - timedelta(hours=20),
            ))).scalars().all()
    session = session_date_of(now_utc)
    return [r for r in rows if session_date_of(r.created_at) == session]


async def expiry_terminal_check_once(now_utc: datetime | None = None, *,
                                     fetch_rows=_fetch_session_rows,
                                     close_resolver=None) -> list[str]:
    """One pass. Returns the episode keys alerted this pass. No DB read
    outside a phase window, so it is cheap on the 30 s loop."""
    now_utc = now_utc or datetime.now(timezone.utc)
    if close_resolver is None:
        from backend.api.algo.expiry_cycle_offsets import resolved_close_utc as close_resolver
    from zoneinfo import ZoneInfo
    ist = ZoneInfo("Asia/Kolkata")
    ist_now = now_utc.astimezone(ist)
    sent: list[str] = []
    rows = None
    for exchange in EXCHANGES:
        # Yesterday's close too: close + offset can fall after midnight.
        for day in (ist_now.date(), ist_now.date() - timedelta(days=1)):
            close_utc = close_resolver(exchange, day)
            phase = phase_for(now_utc, close_utc)
            if phase is not None:
                break
        episode = f"terminal:{phase}:{exchange}"
        close_ist = close_utc.astimezone(ist)  # the episode day is the close's day
        if phase is None or episode_already_sent(episode, close_ist):
            continue
        if rows is None:
            rows = await fetch_rows(now_utc)
        legs = open_legs(rows, exchange)
        if not legs:
            continue
        title, body = render_legs(legs, phase, exchange, close_utc)
        logger.error(f"[EXPIRY-TERMINAL] {title}\n{body}")
        if send_expiry_action_alert(title, body, episode=episode, now=close_ist):
            sent.append(episode)
    return sent
