"""Terminal escalation for expiry closes (#114).

Nothing used to look, near the close or after it, for expiry legs that
never got filled. Two steps, both offsets from the resolved close of the
leg's exchange (`expiry_cycle_offsets`):

  urgent  close - N min .. close   "legs still open": every leg whose newest row is
                                   not FILLED or settled flat, plus scanned
                                   legs with no close order; action required
  post    close + M min ..         "legs left open at the close": these can
                                   devolve into the future or be assigned

The urgent alert goes out at once. The post report is checked at close + M but
delivered after the next morning's market status (`expiry_report_hold`).

A leg is listed only while the broker book holds it and netting leaves it to
close; the expiry agents' `AlgoOrder` rows of this session only annotate it
(newest row per leg). After the close an account whose book was not read is
named and none of its legs is listed. Read-only: no order is placed or changed
here.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.api.algo import expiry_report_hold as report_hold
from backend.api.algo.expiry_cycle_offsets import offset_minutes
from backend.api.algo.expiry_escalation import episode_already_sent, send_expiry_action_alert
from backend.api.algo.expiry_operator_cancel import is_operator_cancelled_hold
from backend.shared.exchanges import hours_group_for_exchange
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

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
    return "NFO" if hours_group_for_exchange(exchange) in ("equity", "derivatives") else "MCX"


def open_legs(rows, exchange: str) -> list:
    """Newest row per (account, symbol, side) on `exchange`'s bucket whose
    status is still open. `rows` need `.id .account .symbol .exchange
    .transaction_type .quantity .filled_quantity .status`."""
    # D4: every newest row that is not FILLED or system-resolved flat is open
    # (REJECTED, killed, superseded, operator-cancelled: the leg is not closed).
    from backend.api.algo.expiry_terminal_legs import newest_open_rows
    return newest_open_rows(rows, lambda r: _bucket(r.exchange) == exchange)


def status_label(row, close_utc=None) -> str:
    if not is_operator_cancelled_hold(row):
        return row.status
    from backend.api.algo.expiry_cycles import cycle_of_instant
    cycle = cycle_of_instant(getattr(row, "created_at", None), close_utc) if close_utc else None
    return f"operator-cancelled in cycle {cycle}, still open" if cycle else \
        "operator-cancelled, still open"


def _time_left(close_utc, now_utc) -> str:
    """Whole minutes left (#208); the configured offset when not known."""
    if close_utc is None or now_utc is None:
        return f"{int(offset_minutes('expiry.urgent_alert_before_close_min'))} min"
    mins = int((close_utc - now_utc).total_seconds() // 60)
    return f"{mins} min" if mins >= 1 else "under 1 min"


def render_legs(legs, phase: str, exchange: str, close_utc=None, *,
                now_utc=None) -> tuple[str, str]:
    from backend.shared.helpers.utils import mask_account
    if phase == "urgent":
        title = (f"{exchange} expiry: {len(legs)} close leg(s) still open, "
                 f"{_time_left(close_utc, now_utc)} to close")
        head = "Not filled yet. Close by hand now if in the money:"
    else:
        shut = close_utc.astimezone(ZoneInfo("Asia/Kolkata")) if close_utc else None
        of_day = f" of {shut:%a %d %b}" if shut else ""
        title = f"{exchange} expiry: {len(legs)} close leg(s) left open at the close{of_day}"
        at = f" ({shut:%H:%M} IST{of_day})" if shut else ""
        head = (f"Not closed before the market shut{at}. An in-the-money leg will be "
                "settled, devolved or assigned by the exchange. Check the book:")
    lines = [head]
    if not legs:      # only unread accounts: say that, claim nothing open
        title = f"{exchange} expiry: positions not read after the close{of_day}"
        lines = []
    for r in legs:
        left = int(r.quantity or 0) - int(r.filled_quantity or 0)
        ref = f"order #{r.id}" if r.id is not None else "nothing staged"
        lines.append(f"  {mask_account(r.account)} {r.transaction_type} {left} of "
                     f"{int(r.quantity or 0)} {r.symbol} [{status_label(r, close_utc)}] {ref}")
    return title, "\n".join(lines)


async def _fetch_session_rows(now_utc: datetime) -> list:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.algo.expiry_close_agents import close_agent_ids
    from backend.api.algo.expiry_freeze import session_date_of
    ids = await close_agent_ids()   # #127: every expiry close agent, no slug list
    if not ids:
        return []
    async with async_session() as s:
        rows = (await s.execute(
            select(AlgoOrder).where(
                AlgoOrder.agent_id.in_(ids), AlgoOrder.mode == "live",
                AlgoOrder.created_at >= now_utc - timedelta(hours=20),
            ))).scalars().all()
    session = session_date_of(now_utc)
    return [r for r in rows if session_date_of(r.created_at) == session]


async def expiry_terminal_check_once(now_utc: datetime | None = None, *,
                                     fetch_rows=_fetch_session_rows,
                                     close_resolver=None, scan=None,
                                     live=None, held_note=None) -> list[str]:
    """One pass. Returns the episode keys alerted this pass. No DB read
    and no scan outside a phase window, so it is cheap on the 30 s loop.
    `scan(exchange, day)` gives the legs expiring on the close's `day` that still
    need closing (None = rows only). `live()` gives the broker positions now: a row
    whose position is closed or reversed is not reported (None = rows as they are).
    `held_note(exchange)` adds, after the close, the HELD rows that could not be cleared."""
    now_utc = now_utc or datetime.now(timezone.utc)
    if close_resolver is None:
        from backend.api.algo.expiry_cycle_offsets import resolved_close_utc as close_resolver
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
        if phase == "post" and report_hold.already_held(exchange, close_ist.date()):
            continue
        if rows is None:
            rows = await fetch_rows(now_utc)
        message = await _build_message(rows, exchange, day, phase, close_utc,
                                       scan=scan, live=live, held_note=held_note,
                                       now_utc=now_utc)
        if message is None:
            continue
        title, body = message
        if await _announce(exchange, phase, title, body, close_ist, now_utc):
            sent.append(episode)
    return sent


async def _build_message(rows, exchange: str, day, phase: str, close_utc: datetime, *,
                         scan, live, held_note, now_utc=None) -> "tuple[str, str] | None":
    """(title, body) of this exchange's report, or None when there is nothing to say."""
    from backend.api.algo.expiry_terminal_legs import (
        live_or_note, report_needs, scan_or_note, unstaged_scan_legs)
    post = phase == "post"
    legs = open_legs(rows, exchange)
    scanned, note = await scan_or_note(scan, exchange, day)  # D4 union; #157: the close's day
    legs = legs + unstaged_scan_legs(scanned, legs)
    # #157/#181: the book and its netting decide, not the order rows
    legs, live_note = await live_or_note(
        live, legs, needs=report_needs(scanned, phase), drop_unread=post)
    if note and live is not None and post:
        note = ("Position scan failed: netting could not be applied, legs are order rows "
                "capped to the book. Check the book.")
    held = await _held_lines(held_note, exchange) if post else ""
    unread = live_note if post else ""
    if not (legs or held or unread):
        return None
    title, body = render_legs(legs, phase, exchange, close_utc, now_utc=now_utc)
    if not legs and not live_note:
        title = f"{exchange} expiry: held order(s) not cleared after the close"
    return title, "\n".join(part for part in (body, note, live_note, held) if part)


async def _held_lines(held_note, exchange: str) -> str:
    if held_note is None:
        return ""
    try:
        return await held_note(exchange)
    except Exception as e:
        logger.error(f"[EXPIRY-TERMINAL] {exchange}: held orders not read: {e}")
        return "Held orders could not be read. Check the order book."


async def _announce(exchange: str, phase: str, title: str, body: str,
                    close_ist: datetime, now_utc: datetime) -> bool:
    """Urgent: log and alert. Post: log only (`self_alerted` keeps the error
    agent quiet) and hold for the morning; send now if it cannot be held."""
    extra = {"self_alerted": True} if phase == "post" else None
    logger.error(f"[EXPIRY-TERMINAL] {title}\n{body}", extra=extra)
    if phase == "post" and await report_hold.hold(
            exchange, close_ist.date(), title, body, now_utc):
        return True
    return send_expiry_action_alert(title, body, episode=f"terminal:{phase}:{exchange}",
                                    now=close_ist)
