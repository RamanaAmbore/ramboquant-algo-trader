"""Same-evening read-only check of `trade_fills` against the broker tradebook (#109 item 2).

The settled EOD snapshot stores the broker's `trades()` rows in `daily_book`
(kind='trades', raw row in `payload_json`). Any `trade_id` in that snapshot that
`trade_fills` does not hold for the session is a poll gap; the Console reconcile
(`trade_fill_reconcile`) only repairs it the next morning. This check never writes
fills: it counts the gaps and alerts once per session date (masked account ids).
Rows without a `trade_id` (some non-Kite payloads) are not comparable and skipped.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_ALERTED: set[str] = set()


def snapshot_trade_ids(rows: list[tuple[str, str]]) -> dict[str, set[str]]:
    """[(raw account, payload_json)] -> {masked account: {trade_id}}."""
    from backend.shared.helpers.utils import mask_account
    out: dict[str, set[str]] = {}
    for acct, payload in rows:
        try:
            tid = str((json.loads(payload or "{}") or {}).get("trade_id") or "").strip()
        except (TypeError, ValueError):
            continue
        if tid:
            out.setdefault(mask_account(acct), set()).add(tid)
    return out


def missing_fills(snap: dict[str, set[str]], stored: dict[str, set[str]]) -> dict[str, int]:
    """Per masked account: broker trade ids absent from `trade_fills`."""
    return {a: len(ids - stored.get(a, set())) for a, ids in snap.items()
            if ids - stored.get(a, set())}


async def _load(session_date: date) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import DailyBook
    from backend.api.models_trade_fills import TradeFill
    async with async_session() as s:
        snap_rows = (await s.execute(select(DailyBook.account, DailyBook.payload_json).where(
            DailyBook.date == session_date, DailyBook.kind == "trades"))).all()
        fills = (await s.execute(select(TradeFill.account_key, TradeFill.trade_id).where(
            TradeFill.session_date == session_date))).all()
    stored: dict[str, set[str]] = {}
    for key, tid in fills:
        stored.setdefault(key, set()).add(str(tid))
    return snapshot_trade_ids([(a, p) for a, p in snap_rows]), stored


async def alert_fill_drift(session_date: date) -> int:
    """Total missing fills (0 when clean or on error); alerts once per session date."""
    try:
        gaps = missing_fills(*await _load(session_date))
    except Exception as e:
        logger.warning(f"trade_fills evening check failed: {e}")
        return 0
    total = sum(gaps.values())
    key = str(session_date)
    if not total or key in _ALERTED:
        return total
    _ALERTED.add(key)
    try:
        from backend.shared.helpers.alert_utils import send_ntfy_alert
        detail = ", ".join(f"{a}: {n}" for a, n in sorted(gaps.items()))
        msg = (f"{total} broker trade(s) for session {session_date} are missing from "
               f"trade_fills ({detail}). The next-morning Console reconcile will backfill them.")
        logger.warning(msg)
        await asyncio.to_thread(send_ntfy_alert, "trade_fills drift", msg)
    except Exception as e:
        logger.warning(f"trade_fills drift alert failed: {e}")
    return total
