"""Per-fill trade log writer (`trade_fills`) — normalise, attribute, insert.

Writers: the `trades()` poll (`background_tasks/trade_fill_poll.py`), the Console
reconcile (`trade_fill_reconcile.py`) and the Groww derived path (`trade_fill_derived.py`),
all funnelling through `attribute_and_store`. This module is the pure/DB half: broker-row
normalisation, origin resolution, and an idempotent `INSERT ... ON CONFLICT DO NOTHING`.

Origin rule (resolved with the RAW account, BEFORE the account is masked):
  1. Match the broker order id against AlgoOrder.broker_order_id, the chase
     superseded-id list, and AlgoOrderEvent.broker_order_id_at_event
     (live-mode rows of that raw account only).
  2. A postback ORPHAN row (`orphan postback from ...` detail) is not a
     platform order -> 'broker-direct'. A row bound by the postback FUZZY
     fallback (marker in `detail`) is not trustworthy -> 'unknown'.
  3. Otherwise agent/manual naming uses `alert_utils.resolve_origin()`, the
     same resolver the alert code uses: 'manual' -> 'manual-platform',
     any other name -> 'agent:<name>'.
  4. No match -> 'broker-direct' (placed in the broker app). A fill whose
     order id does not resolve yet is held for `_UNRESOLVED_GRACE_S` first,
     because the order's `broker_order_id` is written just after placement
     and an instant fill can be polled before it lands (append-only table:
     a wrong origin could not be corrected later).
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from backend.api.algo.trade_fill_context import DELAYED_AFTER_S, build_contexts
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import is_account_registered, mask_account

logger = get_logger(__name__)

_IST = ZoneInfo("Asia/Kolkata")

# Marker appended to AlgoOrder.detail by orders_postback's fuzzy fallback bind.
FUZZY_BIND_MARKER = "[pb-fuzzy-bound]"
ORPHAN_DETAIL_PREFIX = "orphan postback from "

_UNRESOLVED_GRACE_S = 45.0
# fill older than this when captured -> quality 'delayed' (SSOT shared with the context snapshot)
_DELAYED_AFTER_S = DELAYED_AFTER_S

# (account_key, trade_id) -> monotonic time first seen with an unresolvable order id.
_UNRESOLVED_FIRST_SEEN: dict[tuple[str, str], float] = {}
# masked account -> last warn time, so an unregistered account warns once per hour.
_UNREGISTERED_WARNED: dict[str, float] = {}


def broker_short(broker_id: str) -> str:
    """'zerodha_kite' -> 'kite', 'dhan' -> 'dhan', else '' (Groww is not covered yet)."""
    b = str(broker_id or "").lower()
    if "kite" in b:
        return "kite"
    if "dhan" in b:
        return "dhan"
    return ""


def _aware_ist(v: Any) -> Optional[datetime]:
    """Kite ships naive IST datetimes; Dhan a 'YYYY-MM-DD HH:MM:SS' IST string."""
    if v in (None, ""):
        return None
    if isinstance(v, str):
        s = v.strip().replace("T", " ")
        try:
            v = datetime.fromisoformat(s)
        except ValueError:
            return None
    if not isinstance(v, datetime):
        return None
    if v.tzinfo is None:
        v = v.replace(tzinfo=_IST)
    return v.astimezone(timezone.utc)


def _fill_core(raw: dict) -> Optional[dict]:
    """Validated numeric/identity fields of a trade row, or None when unusable."""
    try:
        trade_id = str(raw.get("trade_id") or "").strip()
        qty = int(raw.get("quantity") or 0)
        price = float(raw.get("average_price") or raw.get("price") or 0)
    except (TypeError, ValueError):
        return None
    sym = str(raw.get("tradingsymbol") or "").strip()
    side = str(raw.get("transaction_type") or "").upper()
    if not (trade_id and sym and qty > 0 and price > 0 and side in ("BUY", "SELL")):
        return None
    return {"trade_id": trade_id, "symbol": sym, "quantity": qty, "price": price, "side": side}


def _exchange_order_id(raw: dict) -> Optional[str]:
    """Exchange-side order id from the broker payload (Kite `exchange_order_id`, Dhan raw
    `exchangeOrderId`), or None. Never derived or invented."""
    v = raw.get("exchange_order_id") or (raw.get("_raw") or {}).get("exchangeOrderId")
    v = str(v or "").strip()
    return v[:64] or None


def _fill_time(raw: dict, captured_at: datetime) -> tuple[datetime, str]:
    """(UTC fill time, quality). No usable broker timestamp -> capture time, 'delayed'."""
    ts = _aware_ist(raw.get("fill_timestamp")) or _aware_ist(raw.get("exchange_timestamp")) \
        or _aware_ist(raw.get("order_timestamp"))
    if ts is None:
        return captured_at, "delayed"
    late = (captured_at - ts).total_seconds() > _DELAYED_AFTER_S
    return ts, "delayed" if late else "live"


def normalise_fill(broker: str, raw: dict, captured_at: datetime) -> Optional[dict]:
    """Broker trade row (Kite shape; Dhan is already normalised to it) -> fill dict, or None
    when the row lacks a trade id / positive quantity / price."""
    core = _fill_core(raw)
    if core is None:
        return None
    from backend.api.algo.expiry_freeze import session_date_of
    product = str(raw.get("product") or (raw.get("_raw") or {}).get("productType") or "")
    ts, quality = _fill_time(raw, captured_at)
    return {
        **core, "broker": broker, "order_id": str(raw.get("order_id") or ""),
        "exchange_order_id": _exchange_order_id(raw),
        "exchange": str(raw.get("exchange") or ""), "product": product[:8],
        "filled_at": ts, "session_date": session_date_of(ts), "quality": quality,
    }


async def _candidate_orders(session, raw_account: str, ids: list[str],
                            since: Optional[datetime] = None) -> tuple[list, dict]:
    """(live AlgoOrder rows of this raw account touching any id, {event broker id: algo order id})."""
    from sqlalchemy import or_, select
    from backend.api.models import AlgoOrder, AlgoOrderEvent
    since = since or datetime.now(timezone.utc) - timedelta(days=3)
    conds = [AlgoOrder.broker_order_id.in_(ids)]
    conds += [AlgoOrder.superseded_broker_order_ids_json.like(f'%"{i}"%') for i in ids]
    ev_map = {r[1]: r[0] for r in (await session.execute(
        select(AlgoOrderEvent.order_id, AlgoOrderEvent.broker_order_id_at_event)
        .where(AlgoOrderEvent.broker_order_id_at_event.in_(ids)))).all()}
    if ev_map:
        conds.append(AlgoOrder.id.in_(list(ev_map.values())))
    rows = (await session.execute(
        select(AlgoOrder).where(
            AlgoOrder.account == raw_account, AlgoOrder.mode == "live",
            AlgoOrder.created_at >= since, or_(*conds),
        ).order_by(AlgoOrder.id)
    )).scalars().all()
    return list(rows), ev_map


def _origin_candidate(row: Any, names: dict) -> tuple[int, str, Optional[int]]:
    """(rank, origin, algo_order_id) for one matched row; lower rank wins."""
    from backend.shared.helpers.alert_utils import resolve_origin
    detail = str(getattr(row, "detail", "") or "")
    if detail.startswith(ORPHAN_DETAIL_PREFIX):
        return 2, "broker-direct", None
    if FUZZY_BIND_MARKER in detail:
        return 1, "unknown", row.id
    who = resolve_origin(row.agent_id, names.get(row.agent_id) if row.agent_id is not None else None)
    return 0, ("manual-platform" if who == "manual" else f"agent:{who}"), row.id


async def resolve_origins(session, raw_account: str, order_ids: list[str],
                          since: Optional[datetime] = None) -> dict[str, tuple[str, Optional[int]]]:
    """order_id -> (origin, algo_order_id) for every id that matches a platform order.
    Ids absent from the result did not match anything. `since` widens the default
    3-day AlgoOrder look-back (reconcile of an older session)."""
    from sqlalchemy import select
    from backend.api.models import Agent

    ids = sorted({i for i in order_ids if i})
    if not ids:
        return {}
    rows, ev_map = await _candidate_orders(session, raw_account, ids, since)
    agent_ids = {r.agent_id for r in rows if r.agent_id is not None}
    names: dict[int, str] = {}
    if agent_ids:
        names = {a.id: a.name for a in (await session.execute(
            select(Agent).where(Agent.id.in_(agent_ids)))).scalars().all()}
    out: dict[str, tuple[str, Optional[int]]] = {}
    for oid in ids:
        cands = [_origin_candidate(r, names) for r in rows if _row_owns(r, oid, ev_map)]
        if cands:
            best = min(cands, key=lambda c: c[0])
            out[oid] = (best[1][:96], best[2])
    return out


def _row_owns(row: Any, order_id: str, ev_map: dict) -> bool:
    if str(row.broker_order_id or "") == order_id or ev_map.get(order_id) == row.id:
        return True
    raw = getattr(row, "superseded_broker_order_ids_json", None)
    if raw and order_id in raw:
        try:
            return order_id in [str(x) for x in (json.loads(raw) or [])]
        except (TypeError, ValueError):
            return False
    return False


async def to_contracts(broker: str, fills: list[dict]) -> tuple[list[dict], int]:
    """Kite ships MCX/NCO trade quantity in LOTS (see `kite.from_kite_qty`); the platform
    stores contracts, as Dhan's `_normalise_trades` already does. Returns (fills, deferred):
    a Kite commodity fill whose lot size is unknown is deferred, never stored in the wrong unit."""
    if broker != "kite":
        return fills, 0
    from backend.brokers.adapters.kite import from_kite_qty, get_lot_size
    from backend.shared.exchanges import is_commodity_exchange
    out: list[dict] = []
    deferred = 0
    for f in fills:
        if not is_commodity_exchange(f["exchange"]):
            out.append(f)
            continue
        lot = await get_lot_size(f["exchange"], f["symbol"])
        if lot <= 0:
            deferred += 1
            continue
        out.append({**f, "quantity": from_kite_qty(f["exchange"], f["quantity"], lot)})
    return out, deferred


async def insert_fills(session, rows: list[dict]) -> int:
    """Idempotent bulk insert; returns rows actually inserted."""
    if not rows:
        return 0
    from backend.api.models_trade_fills import TradeFill
    if session.bind.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        from sqlalchemy.dialects.postgresql import insert
    now = datetime.now(timezone.utc)
    stmt = insert(TradeFill).values([{**r, "captured_at": now} for r in rows]).on_conflict_do_nothing(
        index_elements=["broker", "account_key", "trade_id"])
    res = await session.execute(stmt)
    await session.commit()
    return max(int(res.rowcount or 0), 0)


def account_is_writable(raw_account: str) -> bool:
    """Only a registered account (provably unique mask) is ever written; an unregistered
    one logs one masked WARNING per hour."""
    if is_account_registered(raw_account):
        return True
    masked = mask_account(raw_account)
    if time.monotonic() - _UNREGISTERED_WARNED.get(masked, 0.0) > 3600:
        _UNREGISTERED_WARNED[masked] = time.monotonic()
        logger.warning("[TRADE-FILLS] account %s not registered in the mask registry; fills not recorded", masked)
    return False


async def record_account_fills(session, broker: str, raw_account: str, raw_rows: list[dict]) -> dict:
    """Normalise, attribute and insert one account's trade-book rows. Never raises
    for a bad row; returns counters {seen, new, inserted, held, skipped}."""
    from sqlalchemy import select
    from backend.api.models_trade_fills import TradeFill

    stats = {"seen": 0, "new": 0, "inserted": 0, "held": 0, "skipped": 0}
    masked = mask_account(raw_account)
    if not account_is_writable(raw_account):
        stats["skipped"] = len(raw_rows)
        return stats
    captured_at = datetime.now(timezone.utc)
    fills = [f for f in (normalise_fill(broker, r, captured_at) for r in raw_rows) if f]
    stats["seen"] = len(fills)
    if not fills:
        return stats
    known = set((await session.execute(
        select(TradeFill.trade_id).where(
            TradeFill.broker == broker, TradeFill.account_key == masked,
            TradeFill.trade_id.in_([f["trade_id"] for f in fills]))
    )).scalars().all())
    fresh = [f for f in fills if f["trade_id"] not in known]
    stats["new"] = len(fresh)
    if not fresh:
        return stats
    fresh, deferred = await to_contracts(broker, fresh)
    stats["held"] += deferred
    return await attribute_and_store(session, broker, raw_account, masked, fresh, "poll", stats)


async def attribute_and_store(session, broker: str, raw_account: str, masked: str, fresh: list[dict],
                              source: str, stats: dict, *, grace: bool = True) -> dict:
    """Resolve origin (RAW account), build the cached-only context snapshot, insert.
    Shared by the `trades()` poll, the Groww derived-from-order path and the
    reconcile job. `grace=False` (reconcile: the order is long settled) skips the
    unresolved-order grace hold and labels a non-match 'broker-direct'."""
    origins = await resolve_origins(session, raw_account, [f["order_id"] for f in fresh])
    now_m = time.monotonic()
    out: list[dict] = []
    for f in fresh:
        hit = origins.get(f["order_id"])
        key = (masked, f["trade_id"])
        if hit is None:
            first = _UNRESOLVED_FIRST_SEEN.setdefault(key, now_m) if grace else now_m - _UNRESOLVED_GRACE_S
            if now_m - first < _UNRESOLVED_GRACE_S:
                stats["held"] += 1
                continue
            hit = ("broker-direct", None)
        _UNRESOLVED_FIRST_SEEN.pop(key, None)
        out.append({**f, "account_key": masked, "origin": hit[0], "algo_order_id": hit[1], "source": source})
    if source != "reconcile":
        for row, ctx in zip(out, await build_contexts(session, broker, raw_account, masked, out)):
            row["context"] = ctx
    stats["inserted"] = await insert_fills(session, out)
    return stats
