"""Expiry close plan: what closes, what is netted, what needs nothing (#110, #126).

ONE plan per exchange, built from the ONE classifier
(`ExpiryEngine.classify_prepared`: moneyness with the ITM buffer, MCX
depth-first netting with the futures offset rules, NFO no netting). The plan
adds nothing to the decision; it presents it: the resolved close, every
option leg expiring today, the netting pairs, the quantity still to close,
the reason and the status of the leg's close order. The Expiry-close grid
renders it (`GET /api/expiry/close-plan`); the browser no longer nets or
classifies. A guard test fails when a module spells its own moneyness ladder
or netting.

Plan (JSON):
  generated_at, exchanges[]:
    exchange, close_utc, minutes_to_close, status (ok | degraded |
    unavailable), note, pairs[] {pair_id, legs[leg id], kind}, legs[]:
      id, leg_key, account (masked), symbol, product, option_type (CE | PE |
      FUT), strike, underlying, expiry, qty, lots, moneyness, depth_pct,
      pair_id, residual_qty, needs_close, reason, reason_code, order_status,
      order_id
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from backend.api.algo.expiry_net_pairs import group_of, is_future, netted_qty
from backend.api.helpers.leg_key import leg_key
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

EXCHANGES = ("MCX", "NFO")
OPERATOR_CANCELLED = "OPERATOR_CANCELLED"
NETTED_REASON = "Netted: the broker settles the pair at expiry"
UNKNOWN_REASON = "Moneyness unknown (no underlying price): check this leg by hand"
REAL_ACCOUNT = "_account"          # internal only; stripped by `present`


def exchanges_for(param: str | None) -> tuple[str, ...]:
    want = (param or "ALL").strip().upper()
    if want in ("ALL", ""):
        return EXCHANGES
    if want == "NSE":
        want = "NFO"
    if want not in EXCHANGES:
        raise ValueError(f"exchange must be ALL, MCX or NFO, not {param!r}")
    return (want,)


def order_statuses(rows) -> dict[tuple, tuple[str, int | None]]:
    """(account, symbol[, product]) -> (status of the newest close order row, its id)."""
    from backend.api.algo.expiry_operator_cancel import is_operator_cancelled_hold
    newest: dict[tuple, object] = {}
    for r in rows or []:
        product = str(getattr(r, "product", None) or "").upper()
        key = (r.account, r.symbol) + ((product,) if product else ())
        if key not in newest or (r.id or 0) > (newest[key].id or 0):
            newest[key] = r
    return {k: (OPERATOR_CANCELLED if is_operator_cancelled_hold(r) else (r.status or "").upper(), r.id)
            for k, r in newest.items()}


def status_of(statuses, account, symbol, product) -> tuple:
    """This product's newest status, else that of a row carrying no product. A
    position with no product takes the newest row of any product."""
    name = str(product or "").strip().upper()
    if not name:
        found = [v for k, v in statuses.items() if k[:2] == (account, symbol)]
        return max(found, key=lambda v: v[1] or 0, default=(None, None))
    return statuses.get((account, symbol, name)) or statuses.get((account, symbol), (None, None))


def unread_note(bad) -> str:
    """Names the accounts whose book was not read; their rows are not listed."""
    from backend.shared.helpers.utils import mask_account
    names = ", ".join(mask_account(account) for account, _ in bad)
    return (f"Positions of {len(bad)} account(s) are not a fresh broker read ({names}): "
            "they are not listed. Check the broker.")


def readable(positions, bad) -> list:
    unread = {account for account, _ in bad}
    return [p for p in positions if p.account not in unread]


def _lots(qty: int, lot: int | None):
    return qty // lot if lot and lot > 0 and qty % lot == 0 else None


def _depth_pct(p):
    from backend.api.algo.expiry_net_priority import _UNKNOWN_DEPTH, itm_depth
    depth = itm_depth(p)
    return None if depth == _UNKNOWN_DEPTH else round(depth * 100.0, 3)


def _reason(p, paired: bool, residual: int) -> tuple[str, str]:
    """(text, code). Code: ITM | ITM+buffer | NTM | netted | UNKNOWN | ATM | OTM."""
    money = p.moneyness or "UNKNOWN"
    if p.needs_close:
        return (p.close_reason or f"{money}: close before expiry"), money
    if paired and residual == 0:
        return NETTED_REASON, "netted"
    if money == "UNKNOWN":
        return UNKNOWN_REASON, "UNKNOWN"
    return f"{money}: no close needed", money


def _option_leg(p, exchange: str, statuses: dict, lot: int | None) -> dict:
    key = leg_key(p.account, exchange, p.tradingsymbol, p.product)
    paired = group_of(p) is not None
    residual = int((p.residual_qty or p.quantity) if p.needs_close else 0)
    text, code = _reason(p, paired, residual)
    status, order_id = status_of(statuses, p.account, p.tradingsymbol, p.product)
    from backend.shared.helpers.utils import mask_account
    return {"id": key, "leg_key": key, "account": mask_account(p.account), REAL_ACCOUNT: p.account,
            "symbol": p.tradingsymbol, "product": p.product, "option_type": p.instrument_type,
            "strike": p.strike, "underlying": p.underlying,
            "expiry": p.expiry.isoformat() if p.expiry else None,
            "qty": int(p.quantity), "lots": _lots(int(p.quantity), lot),
            "moneyness": p.moneyness or "UNKNOWN", "depth_pct": _depth_pct(p),
            "pair_id": None, "residual_qty": residual, "needs_close": bool(p.needs_close),
            "reason": text, "reason_code": code, "order_status": status, "order_id": order_id}


def _future_leg(f, exchange: str, lot: int | None) -> dict:
    """A future that offsets an option: shown with the quantity it offsets."""
    key = leg_key(f.account, exchange, f.tradingsymbol, f.product)
    used = netted_qty(f)
    from backend.shared.helpers.utils import mask_account
    return {"id": key, "leg_key": key, "account": mask_account(f.account), REAL_ACCOUNT: f.account,
            "symbol": f.tradingsymbol, "product": f.product, "option_type": "FUT", "strike": None,
            "underlying": f.underlying, "expiry": None, "qty": used, "lots": _lots(used, lot),
            "position_qty": int(f.quantity), "moneyness": "", "depth_pct": None, "pair_id": None,
            "residual_qty": 0, "needs_close": False,
            "reason": f"Future offsets {abs(used)} of its {abs(int(f.quantity))}",
            "reason_code": "netted", "order_status": None, "order_id": None}


def _pairs(options, legs_by_obj: dict, exchange: str, lot_of) -> list[dict]:
    """Netting groups of `options`, numbered in a stable order. Adds the
    offsetting futures to `legs_by_obj` and sets `pair_id` on every member."""
    groups: list[list] = []
    for p in options:
        g = group_of(p)
        if g is not None and not any(g is seen for seen in groups):
            groups.append(g)
    built = []
    for g in groups:
        for m in g:
            if id(m) not in legs_by_obj and is_future(m):
                legs_by_obj[id(m)] = _future_leg(m, exchange, lot_of(m.tradingsymbol))
        ids = sorted(legs_by_obj[id(m)]["id"] for m in g if id(m) in legs_by_obj)
        kind = "opt_fut" if any(is_future(m) for m in g) else "opt_opt"
        built.append((ids, kind, g))
    out = []
    for n, (ids, kind, g) in enumerate(sorted(built, key=lambda b: b[0]), start=1):
        pair_id = f"{exchange}-N{n}"
        for m in g:
            if id(m) in legs_by_obj:
                legs_by_obj[id(m)]["pair_id"] = pair_id
        out.append({"pair_id": pair_id, "legs": ids, "kind": kind})
    return out


def build_exchange_plan(exchange: str, positions, *, rows=(), close_utc=None, now_utc=None,
                        lot_of=lambda symbol: None, status: str = "ok", note: str = "") -> dict:
    """Pure: the plan of one exchange from already classified `positions`."""
    options = [p for p in positions or [] if (p.exchange or "").upper() == exchange]
    statuses = order_statuses(rows)
    legs_by_obj = {id(p): _option_leg(p, exchange, statuses, lot_of(p.tradingsymbol)) for p in options}
    pairs = _pairs(options, legs_by_obj, exchange, lot_of)
    mins = None
    if close_utc is not None and now_utc is not None:
        mins = round((close_utc - now_utc).total_seconds() / 60.0, 1)
    legs = sorted(legs_by_obj.values(), key=lambda leg: leg["id"])
    return {"exchange": exchange, "close_utc": close_utc.isoformat() if close_utc else None,
            "minutes_to_close": mins, "status": status, "note": note, "pairs": pairs, "legs": legs}


def _frame_lots(engine) -> dict[str, int]:
    """symbol -> contract size from the position frames. Kite's MCX instrument
    record says lot_size 1; the frames carry the real one (GOLD 100, GOLDM 10)."""
    table: dict[str, int] = {}
    for df in getattr(engine, "_position_frames", None) or []:
        if not {"lot_size", "tradingsymbol"} <= set(getattr(df, "columns", ())):
            continue
        for symbol, size in zip(df["tradingsymbol"], df["lot_size"]):
            try:
                if int(size) > 0:
                    table[symbol] = int(size)
            except (TypeError, ValueError):
                pass
    return table


def _lot_lookup(engine):
    table: dict[str, int] = {}
    for items in (getattr(engine, "_instruments_cache", None) or {}).values():
        for inst in items or []:
            if isinstance(inst, dict) and inst.get("tradingsymbol"):
                try:
                    table[inst["tradingsymbol"]] = int(inst.get("lot_size") or 0)
                except (TypeError, ValueError):
                    pass
    table.update(_frame_lots(engine))
    return lambda symbol: table.get(symbol) or None


async def _scan():
    from backend.api.algo.derivatives import _load_instruments_items
    from backend.api.algo.expiry import ExpiryEngine
    await _load_instruments_items()
    engine = ExpiryEngine()
    to_close = await asyncio.to_thread(engine.scan_positions)
    # `state.positions` holds every expiring leg; it is not set when none expire.
    return engine, (list(engine.state.positions or []) if to_close or engine.state.positions else [])


async def _session_rows(now_utc):
    from backend.api.algo.expiry_terminal_check import _fetch_session_rows
    return await _fetch_session_rows(now_utc)


async def build_plan(now_utc: datetime | None = None, *, scan=None, fetch_rows=None,
                     close_resolver=None) -> dict:
    """The plan of every exchange. Never raises: a scan that fails or reads a
    substitute frame is reported in `status` / `note`, never as an empty plan."""
    from backend.api.algo.expiry_cycle_offsets import resolved_close_utc
    from backend.api.algo.expiry_frame_flags import degraded_frames
    from backend.shared.helpers.date_time_utils import timestamp_indian
    now_utc = now_utc or datetime.now(timezone.utc)
    close_resolver = close_resolver or resolved_close_utc
    status, note, engine, positions, rows = "ok", "", None, [], []
    try:
        engine, positions = await (scan or _scan)()
        bad = degraded_frames(getattr(engine, "_position_frames", None))
        if bad:
            status, note = "degraded", unread_note(bad)
            positions = readable(positions, bad)
    except Exception as e:
        logger.error(f"[EXPIRY-PLAN] position scan failed: {e}")
        status, note = "unavailable", "Position scan failed: the plan is not known. Check the book."
    try:
        rows = await (fetch_rows or _session_rows)(now_utc)
    except Exception as e:
        logger.error(f"[EXPIRY-PLAN] order rows not read: {e}")
        note = (note + " Order status not known.").strip()
    lot_of = _lot_lookup(engine)
    today = timestamp_indian().date()
    plans = []
    for exchange in EXCHANGES:
        try:
            close_utc = close_resolver(exchange, today)
        except Exception:
            close_utc = None
        plans.append(build_exchange_plan(exchange, positions, rows=rows, close_utc=close_utc,
                                         now_utc=now_utc, lot_of=lot_of, status=status, note=note))
    return {"generated_at": now_utc.isoformat(), "exchanges": plans}


def present(plan: dict, exchange: str | None = "ALL", allowed_accounts=None) -> dict:
    """The plan for one viewer: the requested exchange(s), only the accounts
    the viewer may see (None = all), and no real account id."""
    want = exchanges_for(exchange)
    allowed = None if allowed_accounts is None else {str(a).upper() for a in allowed_accounts}
    out = []
    for ex in plan.get("exchanges") or []:
        if ex["exchange"] not in want:
            continue
        legs = [{k: v for k, v in leg.items() if k != REAL_ACCOUNT} for leg in ex["legs"]
                if allowed is None or str(leg.get(REAL_ACCOUNT, "")).upper() in allowed]
        keep = {leg["id"] for leg in legs}
        pairs = [p for p in ex["pairs"] if any(i in keep for i in p["legs"])]
        out.append({**ex, "legs": legs, "pairs": pairs})
    return {"generated_at": plan.get("generated_at"), "exchanges": out}
