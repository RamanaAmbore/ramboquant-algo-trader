"""Hold the expiry after-close report until the next morning's market status.

The terminal check still runs at close + N; only the operator delivery waits.
One `settings` row per exchange (`task_markers.*`, survives restart and the
prune) holds the report. The expiry watch loop calls `deliver_due`: it sends
once the status marker covers the due day (the morning after the close), or at
a fixed fallback after the status start time. A report that cannot be persisted
is sent at once by the caller. Send comes before the delivered mark, so a crash
between the two repeats the report rather than losing it.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.api.algo.expiry_escalation import episode_already_sent, send_expiry_action_alert
from backend.shared.helpers import market_times as _mt
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

IST = ZoneInfo("Asia/Kolkata")
EXCHANGES = ("MCX", "NFO")
FALLBACK_DELAY = timedelta(minutes=10)   # after the status start, when no status went out
_SETTLE = timedelta(seconds=20)          # the status record drains before the report
_BOOT_GRACE = timedelta(minutes=3)       # a restarted process: the status catch-up goes first
_WRITE_TIMEOUT_S = 10.0

_first_pass: datetime | None = None
_marker_seen: dict[str, datetime] = {}   # report id -> first pass that saw the marker
_sent: set[str] = set()                  # sent by this process, maybe not yet marked


def reset_state() -> None:
    """Test hook: what a process restart forgets."""
    global _first_pass
    _first_pass = None
    _marker_seen.clear()
    _sent.clear()


def key_for(exchange: str) -> str:
    return f"task_markers.expiry_report_held.{exchange}"


def _read(key: str) -> str:
    from backend.shared.helpers.settings import get_string
    return get_string(key, "")


async def _write(key: str, value: str) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(key, value, category="task_markers",
                     description="Expiry after-close report waiting for the market status.")


async def _status_marker() -> date | None:
    from backend.api.background_tasks.session_cycle import _msr_marker_date
    return await _msr_marker_date()


def _load(exchange: str) -> dict | None:
    raw = _read(key_for(exchange))
    if not raw:
        return None
    try:
        item = json.loads(raw)
        date.fromisoformat(item["close"])
        return item
    except Exception as e:
        logger.critical(f"[EXPIRY-REPORT] {exchange}: held report unreadable ({e}): {raw}")
        return None


async def _save(exchange: str, item: dict) -> bool:
    try:
        await asyncio.wait_for(_write(key_for(exchange), json.dumps(item)), _WRITE_TIMEOUT_S)
        return True
    except Exception as e:
        logger.warning(f"[EXPIRY-REPORT] {exchange}: not persisted: {type(e).__name__}: {e}")
        return False


def already_held(exchange: str, close_day: date) -> bool:
    """The report of this close is held or already delivered."""
    item = _load(exchange)
    return item is not None and item["close"] == close_day.isoformat()


def _report_id(exchange: str, item: dict) -> str:
    return f"terminal:post:{exchange}:{item['close']}"


def _send(exchange: str, item: dict, now: datetime) -> bool:
    """True when this report has been sent (now or earlier by this process)."""
    rid = _report_id(exchange, item)
    now_ist = now.astimezone(IST)
    if rid in _sent or episode_already_sent(rid, now_ist):
        return True
    if not send_expiry_action_alert(item["title"], item["body"], episode=rid, now=now_ist):
        return False
    _sent.add(rid)
    return True


async def hold(exchange: str, close_day: date, title: str, body: str,
               now: datetime) -> bool:
    """Persist the report for tomorrow morning. False: the caller sends it now."""
    old = _load(exchange)
    if old and not old.get("delivered") and not _send(exchange, old, now):
        return False      # keep the older report in its slot
    return await _save(exchange, {"close": close_day.isoformat(), "title": title,
                                  "body": body, "delivered": False})


async def _is_due(exchange: str, item: dict, now: datetime) -> bool:
    due_day = date.fromisoformat(item["close"]) + timedelta(days=1)
    if now.astimezone(IST).date() < due_day:
        return False
    fallback = datetime.combine(due_day, _mt.market_status_report_start(),
                                tzinfo=IST) + FALLBACK_DELAY
    try:
        marker = await _status_marker()
    except Exception as e:
        logger.warning(f"[EXPIRY-REPORT] market status marker unreadable: {e}")
        marker = None
    if marker is not None and marker >= due_day:
        seen = _marker_seen.setdefault(_report_id(exchange, item), now)
        return now - seen >= _SETTLE
    return now >= fallback and now - _first_pass >= _BOOT_GRACE


async def deliver_due(now: datetime | None = None) -> None:
    """One pass: send every held report whose time has come."""
    global _first_pass
    now = now or datetime.now(timezone.utc)
    _first_pass = _first_pass or now
    for exchange in EXCHANGES:
        item = _load(exchange)
        if item is None or item.get("delivered"):
            continue
        if _report_id(exchange, item) not in _sent and not await _is_due(exchange, item, now):
            continue
        if _send(exchange, item, now):
            await _save(exchange, {**item, "delivered": True})
