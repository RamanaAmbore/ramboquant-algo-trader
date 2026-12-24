"""Reconcile `trade_fills` against the Kite Console tradebook (`broker_pnl_history`).

The `trades()` poll (`background_tasks/trade_fill_poll.py`) is the live writer. The
daily Console tradebook sync (`scripts/kite_console_pnl_sync.py`, unchanged) is now
a RECONCILIATION source only: any Console fill missing from `trade_fills` (the poll
could not reach the broker, a restart ate a window, ...) is inserted with
`source='reconcile'`, `quality='backfilled'`, `context=NULL`.

Verified key equality (read-only against prod, 2026-12-20): of 995 Kite fills present
in BOTH the Console tradebook and the `daily_book` trades snapshot (raw Kite
`trades()` rows), `trade_id` joined on all 995, and Console `order_id` equalled the
Kite row's `exchange_order_id` on all 995 (price equal; Console `quantity` equals Kite
quantity x lot size, i.e. CONTRACTS, the unit `trade_fills` stores). So the unique
key `(broker, account_key, trade_id)` is shared and `ON CONFLICT DO NOTHING` makes the
job idempotent; no separate reconcile key is needed.

Console `order_id` is the EXCHANGE order id, while `trade_fills.order_id` (poll rows)
and `AlgoOrder.broker_order_id` hold Kite's order id. Origin therefore resolves
through the Kite->exchange id map in the `daily_book` trades snapshot of that
account/day; when that map has no entry the origin is `unknown` (never a guessed
`broker-direct`), unless exactly one live AlgoOrder of that account matches symbol,
side and timing (placed within 3 h before the fill) AND its remaining quantity budget
(order quantity minus the fills already stored for it) covers the fill.

Kite only: Dhan Console-style tradebook rows carry no `trade_id`. An account whose
masked key does not unmask to a registered account is skipped and counted.
The scheduled run never reaches back before the first session the live poll wrote (with no
poll row yet, only the newest session), so the first prod run is not a bulk historical import.
A routine reconcile only logs (one masked INFO summary; a WARNING when it inserted
something, i.e. the poll had a gap). It never goes through the alert pipeline.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import is_account_registered, mask_account, unmask_account

logger = get_logger(__name__)

LAST_SUMMARY_KEY = "task_markers.trade_fill_reconcile_last"
_FUZZY_WINDOW = timedelta(hours=3)


def _console_fill(row: Any, xo_to_kite: dict[str, str]) -> Optional[dict]:
    """One `broker_pnl_history` tradebook row -> fill dict (contracts), or None."""
    from backend.api.algo.trade_fills import _aware_ist
    from backend.api.algo.expiry_freeze import session_date_of
    raw = row.raw_row or {}
    try:
        qty = int(round(float(raw.get("quantity") or 0)))
        price = float(raw.get("price") or 0)
    except (TypeError, ValueError):
        return None
    side = str(raw.get("trade_type") or "").upper()
    ts = _aware_ist(raw.get("order_execution_time"))
    tid = str(row.trade_id or "").strip()
    if not (tid and row.symbol and qty > 0 and price > 0 and side in ("BUY", "SELL") and ts):
        return None
    xo = str(row.order_id or "")
    return {"trade_id": tid, "order_id": xo_to_kite.get(xo, xo), "exchange_order_id": xo or None,
            "exchange": str(row.exchange or "")[:8],
            "symbol": str(row.symbol), "product": "", "side": side, "quantity": qty, "price": price,
            "filled_at": ts, "session_date": session_date_of(ts), "quality": "backfilled",
            "_xo_known": xo in xo_to_kite}


async def _exchange_order_map(session, raw_account: str, d0: date, d1: date) -> dict[str, str]:
    """{exchange order id: Kite order id}: `trade_fills` rows carrying `exchange_order_id`
    first (GAP-42), then the `daily_book` trades snapshots (raw Kite `trades()` rows) for
    ids not found there (older rows). Empty when neither has data."""
    from sqlalchemy import select
    from backend.api.models import DailyBook
    from backend.api.models_trade_fills import TradeFill
    out: dict[str, str] = {}
    for xo, oid in (await session.execute(select(TradeFill.exchange_order_id, TradeFill.order_id).where(
            TradeFill.broker == "kite", TradeFill.account_key == mask_account(raw_account),
            TradeFill.exchange_order_id.isnot(None), TradeFill.session_date >= d0,
            TradeFill.session_date <= d1 + timedelta(days=1)))).all():
        if xo and oid and oid != xo:        # reconcile rows with no mapping hold the exchange id itself
            out[str(xo)] = str(oid)
    rows = (await session.execute(select(DailyBook.payload_json).where(
        DailyBook.kind == "trades", DailyBook.account.in_([raw_account, mask_account(raw_account)]),
        DailyBook.date >= d0, DailyBook.date <= d1 + timedelta(days=1)))).scalars().all()
    for p in rows:
        try:
            d = json.loads(p) if isinstance(p, str) else (p or {})
        except ValueError:
            continue
        xo, oid = str(d.get("exchange_order_id") or ""), str(d.get("order_id") or "")
        if xo and oid:
            out.setdefault(xo, oid)
    return out


async def _fuzzy_origin(session, raw_account: str, f: dict, used: dict[int, int]) -> tuple[str, Optional[int]]:
    """No exchange->Kite id mapping: accept a UNIQUE live platform order matching symbol,
    side and timing whose remaining quantity budget (order quantity minus the fills
    already stored for it, minus those matched earlier in this run) covers this fill.
    Anything else is 'unknown': a broker-app fill must never be pinned on an agent
    just because the platform also traded that contract earlier."""
    from sqlalchemy import func, select
    from backend.api.models import AlgoOrder
    from backend.api.models_trade_fills import TradeFill
    from backend.api.algo.trade_fills import resolve_origins
    rows = (await session.execute(select(AlgoOrder).where(
        AlgoOrder.account == raw_account, AlgoOrder.mode == "live", AlgoOrder.symbol == f["symbol"],
        AlgoOrder.transaction_type == f["side"], AlgoOrder.quantity >= f["quantity"],
        AlgoOrder.created_at >= f["filled_at"] - _FUZZY_WINDOW, AlgoOrder.created_at <= f["filled_at"],
        AlgoOrder.broker_order_id.isnot(None)))).scalars().all()
    if len(rows) != 1:
        return "unknown", None
    o = rows[0]
    stored = (await session.execute(select(func.coalesce(func.sum(TradeFill.quantity), 0)).where(
        TradeFill.algo_order_id == o.id))).scalar_one()
    if int(stored) + used.get(o.id, 0) + f["quantity"] > int(o.quantity):
        return "unknown", None
    bid = str(o.broker_order_id)
    hit = (await resolve_origins(session, raw_account, [bid], f["filled_at"] - timedelta(days=2))).get(bid)
    if hit is None:
        return "unknown", None
    used[o.id] = used.get(o.id, 0) + f["quantity"]
    return hit


async def _origins_for(session, raw_account: str, fills: list[dict]) -> dict[str, tuple[str, Optional[int]]]:
    """trade_id -> (origin, algo_order_id)."""
    from backend.api.algo.trade_fills import resolve_origins
    since = min(f["filled_at"] for f in fills) - timedelta(days=2)
    by_oid = await resolve_origins(session, raw_account, [f["order_id"] for f in fills if f["_xo_known"]], since)
    out: dict[str, tuple[str, Optional[int]]] = {}
    used: dict[int, int] = {}
    for f in sorted(fills, key=lambda x: x["filled_at"]):
        if f["_xo_known"]:
            out[f["trade_id"]] = by_oid.get(f["order_id"], ("broker-direct", None))
        else:
            out[f["trade_id"]] = await _fuzzy_origin(session, raw_account, f, used)
    return out


async def _reconcile_account(session, masked: str, rows: list, d0: date, d1: date, stats: dict) -> None:
    from sqlalchemy import select
    from backend.api.algo.trade_fills import insert_fills
    from backend.api.models_trade_fills import TradeFill
    raw = unmask_account(masked)
    if raw == masked or not is_account_registered(raw):
        stats["skipped_accounts"] += 1
        return
    xo_map = await _exchange_order_map(session, raw, d0, d1)
    fills = [f for f in (_console_fill(r, xo_map) for r in rows) if f and d0 <= f["session_date"] <= d1]
    stats["console"] += len(fills)
    known = set((await session.execute(select(TradeFill.trade_id).where(
        TradeFill.broker == "kite", TradeFill.account_key == masked,
        TradeFill.trade_id.in_([f["trade_id"] for f in fills]) if fills else False))).scalars().all())
    missing = [f for f in fills if f["trade_id"] not in known]
    stats["present"] += len(fills) - len(missing)
    if not missing:
        return
    origins = await _origins_for(session, raw, missing)
    out = []
    for f in missing:
        o, aid = origins[f["trade_id"]]
        row = {k: v for k, v in f.items() if k != "_xo_known"}
        out.append({**row, "broker": "kite", "account_key": masked, "origin": o, "algo_order_id": aid,
                    "source": "reconcile", "quality": "backfilled"})
    stats["inserted"] += await insert_fills(session, out)


async def _latest_console_date(session) -> Optional[date]:
    from sqlalchemy import func, select
    from backend.api.models import BrokerPnlHistory
    return (await session.execute(select(func.max(BrokerPnlHistory.trade_date)).where(
        BrokerPnlHistory.report_type == "tradebook", BrokerPnlHistory.broker == "kite"))).scalar_one_or_none()


async def reconcile_trade_fills(session_date: Optional[date] = None, *, days: int = 1, session: Any = None,
                                not_before: Optional[date] = None) -> dict:
    """Insert Console tradebook fills missing from `trade_fills` for the `days` sessions
    ending at `session_date` (default: the newest session with Console rows). Returns
    {from, to, console, present, inserted, skipped_accounts}. `not_before` clamps the
    window start (the scheduled run uses the first session the live poll wrote, so it
    never "backfills" sessions from before the poll existed). Never raises."""
    stats = {"from": None, "to": None, "console": 0, "present": 0, "inserted": 0, "skipped_accounts": 0}
    try:
        if session is None:
            from backend.api.database import async_session
            async with async_session() as s:
                return await reconcile_trade_fills(session_date, days=days, session=s, not_before=not_before)
        d1 = session_date or await _latest_console_date(session)
        if d1 is None:
            return stats
        d0 = d1 - timedelta(days=max(1, days) - 1)
        if not_before is not None:
            d0 = min(d1, max(d0, not_before))
        stats["from"], stats["to"] = d0.isoformat(), d1.isoformat()
        for masked, rows in (await _console_rows(session, d0, d1)).items():
            await _reconcile_account(session, masked, rows, d0, d1, stats)
        _log_summary(stats)
    except Exception as e:
        logger.warning("[TRADE-FILLS-RECONCILE] failed (%s)", type(e).__name__)
        stats["error"] = type(e).__name__
    return stats


async def _console_rows(session, d0: date, d1: date) -> dict[str, list]:
    from sqlalchemy import select
    from backend.api.models import BrokerPnlHistory as B
    rows = (await session.execute(select(B).where(
        B.report_type == "tradebook", B.broker == "kite", B.trade_id.isnot(None),
        B.trade_date >= d0, B.trade_date <= d1 + timedelta(days=1)))).scalars().all()
    out: dict[str, list] = {}
    for r in rows:
        out.setdefault(r.account, []).append(r)
    return out


def _log_summary(stats: dict) -> None:
    msg = ("[TRADE-FILLS-RECONCILE] %s..%s console=%s present=%s inserted=%s skipped_accounts=%s",
           stats["from"], stats["to"], stats["console"], stats["present"], stats["inserted"],
           stats["skipped_accounts"])
    (logger.warning if stats["inserted"] else logger.info)(*msg)


def summary_json(stats: dict) -> str:
    return json.dumps({**stats, "ran_at": datetime.now(timezone.utc).isoformat()})


# ── daily task (hook: `trade_fill_poll.start_tasks`, so background.py is untouched) ──

SYNCED_THROUGH_KEY = "task_markers.kite_console_pnl_sync_last_mtd_end_date"
DONE_THROUGH_KEY = "task_markers.trade_fill_reconcile_through"
_CHECK_EVERY_S = 1800
_WINDOW_DAYS = 3


async def _read_marker_date(session, key: str) -> Optional[date]:
    """Direct single-key SELECT (the Console sync runs in a separate subprocess, so the
    in-process settings cache would be stale; see entry_baseline_reconcile)."""
    from sqlalchemy import select
    from backend.api.models import Setting
    raw = (await session.execute(select(Setting.value).where(Setting.key == key))).scalar_one_or_none()
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


async def _first_poll_session(session) -> Optional[date]:
    from sqlalchemy import func, select
    from backend.api.models_trade_fills import TradeFill
    return (await session.execute(select(func.min(TradeFill.session_date)).where(TradeFill.source == "poll"))).scalar_one_or_none()


async def reconcile_if_due() -> Optional[dict]:
    """Run once the Console tradebook sync has advanced past what was last reconciled.
    Prod only. Returns the stats, or None when nothing was due. Never raises."""
    try:
        from backend.shared.helpers.utils import is_engine_idle, is_prod_branch
        if not is_prod_branch() or is_engine_idle():
            return None
        from backend.api.database import async_session
        async with async_session() as s:
            through = await _read_marker_date(s, SYNCED_THROUGH_KEY)
            done = await _read_marker_date(s, DONE_THROUGH_KEY)
        if through is None or (done is not None and through <= done):
            return None
        async with async_session() as s:
            first_poll = await _first_poll_session(s)
        stats = await reconcile_trade_fills(through, days=_WINDOW_DAYS, not_before=first_poll or through)
        if "error" not in stats and (not stats["skipped_accounts"] or stats["console"]):
            from backend.shared.helpers.settings import set_string
            await set_string(DONE_THROUGH_KEY, through.isoformat(), category="task_markers",
                             description="Newest Console-tradebook session date trade_fills was reconciled through.")
            await set_string(LAST_SUMMARY_KEY, summary_json(stats), category="task_markers",
                             description="Last trade_fills reconcile summary (counts only).")
        return stats
    except Exception as e:
        logger.warning("[TRADE-FILLS-RECONCILE] check failed (%s)", type(e).__name__)
        return None


async def _task_trade_fill_reconcile() -> None:
    import asyncio
    await asyncio.sleep(120)
    while True:
        try:
            await reconcile_if_due()
        except asyncio.CancelledError:
            raise
        await asyncio.sleep(_CHECK_EVERY_S)


def start_tasks(supervised) -> list:
    from backend.shared.helpers.tasks import spawn_retained
    return [spawn_retained(supervised(_task_trade_fill_reconcile, name="bg-trade-fill-reconcile"),
                           name="bg-trade-fill-reconcile")]
