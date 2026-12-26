"""Failure alerts for the Kite Console sync (P&L, tradebook, ledger), #109.

Kept out of `kite_console_pnl_sync.py` (size ratchet). Every helper takes the
script's own `alert_critical` as an argument, so there is no import cycle and
the alert convention (CRITICAL, tagged, flushed once) stays in one place.
Accounts are always the masked form; nothing here reads an unmasked id.
"""
from __future__ import annotations

import json
import os
import time as _time_mod

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Report type -> operator-facing name. The scrape layer uses "pnl".
REPORT_NAMES = {"pnl": "P&L", "tradebook": "trade", "ledger": "ledger"}
ALL_REPORTS = "P&L, trade and ledger"
_REASON_MAX = 140
_STATE_PATH = "/tmp/ramboq_kite_console_sync_alerted.json"

EVENT_SKIPPED = "kite_console_sync_skipped"
EVENT_SUMMARY = "kite_console_sync_summary"


def report_name(report_type: str) -> str:
    return REPORT_NAMES.get(report_type, report_type)


def _load(path: str) -> dict:
    try:
        with open(path) as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _episode_key(blocked_until: "float | None") -> str:
    """One cool-off episode = one persisted `blocked_until`; it only changes
    when a later login attempt fails again and arms a new block."""
    if blocked_until:
        return str(int(blocked_until))
    return "day-" + _time_mod.strftime("%Y-%m-%d")


def claim_cooloff_alert(masked: str, blocked_until: "float | None",
                        path: "str | None" = None) -> bool:
    """True exactly once per (account, cool-off episode); records the claim."""
    path = path or _STATE_PATH
    key = _episode_key(blocked_until)
    data = _load(path)
    if data.get(masked) == key:
        return False
    data[masked] = key
    try:
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w") as fp:
            json.dump(data, fp)
        os.replace(tmp, path)
    except OSError as e:
        logger.warning("[KITE-CONSOLE-SYNC] could not persist cool-off alert marker: %s", e)
    return True


async def note_cooloff_skip(masked: str, blocked_until: "float | None", alert_critical) -> None:
    """Login cool-off skip: log every run, alert once per account per episode."""
    logger.warning("[KITE-CONSOLE-SYNC] %s: login cooling off, skipping this run", masked)
    if not claim_cooloff_alert(masked, blocked_until):
        return
    until = (_time_mod.strftime("%Y-%m-%d %H:%M UTC", _time_mod.gmtime(blocked_until))
             if blocked_until else "unknown")
    await alert_critical(
        "Kite Console sync skipped: login cooling off", masked,
        detail=f"{ALL_REPORTS} were not synced for this account (retry after {until}); "
               "repeats are suppressed until the cool-off episode changes",
        alert_event=EVENT_SKIPPED,
    )


async def safe_ingest(ingest, alert_critical, masked, segment, report_type, start, end, raw):
    """Run one chunk's ingest. A DB/parse exception is alerted with the report
    named and returned as a chunk error, so the account's other chunks go on."""
    try:
        return await ingest(masked, segment, report_type, start, end, raw)
    except Exception as e:
        logger.exception("[KITE-CONSOLE-SYNC] ingest failed for %s/%s", segment, report_type)
        await alert_critical(
            f"Kite Console ingest failed ({segment}/{report_name(report_type)})", masked,
            detail=f"{type(e).__name__}: {e}",
        )
        return 0, [f"{segment}/{report_type}: ingest failed: {e}"]


def failure_entry(segment: str, report_type: str, start, end, reason: str) -> dict:
    return {"report": report_type, "segment": segment, "start": start, "end": end,
            "reason": reason}


def _fmt_failure(f: dict) -> str:
    window = f"{f['start']}..{f['end']}" if f.get("start") and f.get("end") else ""
    where = " ".join(x for x in (f.get("segment") or "", window) if x)
    reason = " ".join(str(f.get("reason", "")).split())[:_REASON_MAX]
    return f"{report_name(f['report'])} failed" + (f" [{where}]" if where else "") + f": {reason}"


def _outcome_lines(o) -> "list[str]":
    reason = getattr(o, "reason", "")
    if reason == "login_cooling_off":
        return [f"{ALL_REPORTS} not synced: login cooling off"]
    if reason == "login_failed":
        return [f"{ALL_REPORTS} not synced: Console login failed"]
    if reason.startswith("crashed"):
        return [f"{ALL_REPORTS} not synced: {reason}"]
    return [_fmt_failure(f) for f in getattr(o, "failures", [])]


def build_summary(outcomes) -> "tuple[list[str], str]":
    """(masked accounts with failures, multi-line detail); empty when clean."""
    accounts: "list[str]" = []
    lines: "list[str]" = []
    for o in outcomes:
        if getattr(o, "ok", True):
            continue
        items = _outcome_lines(o) or [f"sync failed: {getattr(o, 'reason', '') or 'unknown'}"]
        accounts.append(o.account)
        lines.append(f"{o.account}: " + "; ".join(items))
    return accounts, "\n".join(lines)


async def send_sync_summary(outcomes, alert_critical, *, partial: bool = False) -> bool:
    """ONE end-of-run alert listing, per account, which reports failed and why.
    Sends nothing on a clean run or a narrowed (`partial`) run. Returns whether
    an alert was sent."""
    accounts, detail = build_summary(outcomes)
    if partial or not accounts:
        return False
    await alert_critical(
        f"Kite Console sync summary: {len(accounts)} account(s) with failures",
        ", ".join(accounts), detail="\n" + detail, alert_event=EVENT_SUMMARY,
    )
    return True
