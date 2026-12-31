"""Expiry close PREVIEW for the Expiry-close grid (#146).

"What would be closed if the selected expiry were today?" for one underlying,
optionally narrowed to some expiry dates (none = every expiry held).

Read only. It reuses the engine's position fetch, underlying price lookup and
`classify_prepared` (moneyness, ITM buffer, MCX netting with futures) and the
plan presenter. It never stages or places an order: the closing engine still
selects only the legs that expire today (`ExpiryEngine.scan_positions`).

Futures are listed (netting partner or not) but never marked for close,
because the engine does not close futures. A future whose contract has closed
is not listed (#177).
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from backend.api.algo import expiry_close_plan as cp
from backend.api.algo.expiry_frame_flags import degraded_frames
from backend.api.helpers.leg_key import leg_key
from backend.shared.helpers.market_times import NSE_OPEN
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

FUTURE_REASON = "Future: the expiry engine does not close futures. Check by hand."
_IST = ZoneInfo("Asia/Kolkata")


def parse_selection(underlying: str | None, expiry: str | None) -> tuple[str, tuple[str, ...]]:
    """(root, sorted ISO expiry dates). `_NEXT` is a UI suffix, not a root."""
    root = (underlying or "").strip().upper().removesuffix("_NEXT")
    dates = tuple(sorted({d.strip() for d in (expiry or "").split(",") if d.strip()}))
    return root, dates


def _home(underlying: str) -> str:
    from backend.api.algo.derivatives import is_mcx_underlying
    return "MCX" if is_mcx_underlying(underlying) else "NFO"


def _has_closed(day, exchange: str, now_utc: datetime) -> bool:
    """True when `day`'s session of `exchange` is over: today's expiry counts
    until the close, then it is as expired as yesterday's."""
    from backend.api.algo.expiry import _resolve_exchange_close_utc
    today = now_utc.astimezone(_IST).date()
    if day != today:
        return day < today
    return now_utc >= _resolve_exchange_close_utc(exchange, day)


def _scan_sync(root: str, dates: tuple[str, ...]):
    """(engine, [(option legs, futures) per expiry], idle-future candidates),
    each expiry classified as if it were today."""
    from backend.api.algo.expiry import ExpiryEngine
    engine = ExpiryEngine()
    held = engine._fetch_option_positions()
    futures = [f for f in engine._fetch_future_positions() if f.underlying == root]
    options = [p for p in held if p.underlying == root and p.expiry
               and (not dates or p.expiry.isoformat() in dates)]
    now_utc = datetime.now(timezone.utc)
    groups = []
    for day in sorted({p.expiry for p in options}):
        legs = [p for p in options if p.expiry == day]
        if _has_closed(day, _home(root), now_utc):
            continue                     # expired: not a position to close
        # Priced as on its own expiry day: a later expiry devolves into a later future.
        engine._scan_day = day
        ltps = engine._fetch_underlying_ltps(legs)
        for p in legs:
            p.underlying_ltp = ltps.get(p.underlying, 0)
        # Fresh copies: netting records on the future, and each expiry is its own "today".
        partners = [replace(f) for f in futures]
        engine.classify_prepared(legs, partners, ref=datetime.combine(day, NSE_OPEN, tzinfo=_IST))
        groups.append((legs, partners))

    home = _home(root)
    return engine, groups, [f for f in futures
                            if _list_future(engine, f, home, dates, now_utc)]


def _list_future(engine, f, exchange: str, dates: tuple[str, ...], now_utc: datetime) -> bool:
    """True when `f` belongs in the grid: in the selection and its contract not
    closed. An unknown expiry keeps the row."""
    from backend.api.algo.expiry import _coerce_expiry_date
    info = engine._get_instrument_info(exchange, f.tradingsymbol) or {}
    day = _coerce_expiry_date(info.get("expiry"))
    if day is None:
        return True
    if _has_closed(day, exchange, now_utc):
        return False
    return not dates or day.isoformat() in dates


async def _scan(root: str, dates: tuple[str, ...]):
    from backend.api.algo.derivatives import _load_instruments_items
    await _load_instruments_items()
    return await asyncio.to_thread(_scan_sync, root, dates)


def _problems(engine, root: str) -> tuple[str, str]:
    """(status, note): a read that is not complete must not look like 'nothing'."""
    notes = []
    frames = getattr(engine, "_position_frames", None) or []
    bad = degraded_frames(frames)
    if bad:
        notes.append(cp.unread_note(bad))
    lost = [d for d in getattr(engine, "_dropped_legs", [])
            if str(d.get("symbol", "")).upper().startswith(root)]
    if lost:
        notes.append(f"{len(lost)} position(s) have no instrument record and are not listed.")
    seen = {str(e).upper() for f in frames if not f.empty and "exchange" in f for e in f["exchange"]}
    cache = getattr(engine, "_instruments_cache", {})
    home = _home(root)
    if home in seen and not cache.get(home):
        notes.append(f"Instrument list of {home} did not load.")
        return "unavailable", " ".join(notes)
    return ("degraded" if notes else "ok"), " ".join(notes)


def _idle_future(f, exchange: str, lot: int | None) -> dict:
    from backend.shared.helpers.utils import mask_account
    key = leg_key(f.account, exchange, f.tradingsymbol, f.product)
    qty = int(f.quantity)
    return {"id": key, "leg_key": key, "account": mask_account(f.account), cp.REAL_ACCOUNT: f.account,
            "symbol": f.tradingsymbol, "product": f.product, "option_type": "FUT", "strike": None,
            "underlying": f.underlying, "expiry": None, "qty": qty, "lots": cp._lots(qty, lot),
            "position_qty": qty, "moneyness": "", "depth_pct": None, "pair_id": None,
            "residual_qty": 0, "needs_close": False, "reason": FUTURE_REASON,
            "reason_code": "future", "order_status": None, "order_id": None}


def _exchange_plan(exchange: str, groups, **kw) -> dict:
    """One plan from the per-expiry classifications, with unique pair and leg ids."""
    built = [cp.build_exchange_plan(exchange, options, **kw) for options, _ in groups]
    plan = built[0] if built else cp.build_exchange_plan(exchange, [], **kw)
    legs, pairs, seen = [], [], set()
    for n, part in enumerate(built):
        renamed = {p["pair_id"]: f"{exchange}-N{len(pairs) + i + 1}" for i, p in enumerate(part["pairs"])}
        ids = {}
        for leg in part["legs"]:
            ids[leg["id"]] = f"{leg['id']}#{n}" if leg["id"] in seen else leg["id"]
            seen.add(ids[leg["id"]])
            legs.append({**leg, "id": ids[leg["id"]], "pair_id": renamed.get(leg["pair_id"])})
        pairs += [{**p, "pair_id": renamed[p["pair_id"]], "legs": [ids[i] for i in p["legs"]]}
                  for p in part["pairs"]]
    return {**plan, "legs": sorted(legs, key=lambda leg: leg["id"]), "pairs": pairs}


async def build_preview(underlying: str, expiries: tuple[str, ...] = (),
                        now_utc: datetime | None = None, *, scan=None, fetch_rows=None) -> dict:
    """Plan-shaped preview. Never raises: a failed read is `unavailable`."""
    now_utc = now_utc or datetime.now(timezone.utc)
    status, note, engine, groups, futures, rows = "ok", "", None, [], [], []
    try:
        engine, groups, futures = await (scan or _scan)(underlying, expiries)
        status, note = _problems(engine, underlying)
        bad = degraded_frames(getattr(engine, "_position_frames", None))
        groups = [(cp.readable(legs, bad), cp.readable(partners, bad)) for legs, partners in groups]
        futures = cp.readable(futures, bad)
    except Exception as e:
        logger.error(f"[EXPIRY-PREVIEW] position scan failed: {e}")
        status, note = "unavailable", "Position scan failed: the preview is not known. Check the book."
    try:
        rows = await (fetch_rows or cp._session_rows)(now_utc)
    except Exception as e:
        logger.error(f"[EXPIRY-PREVIEW] order rows not read: {e}")
        note = (note + " Order status not known.").strip()
    lot_of = cp._lot_lookup(engine)
    home = _home(underlying)
    plans = []
    for exchange in cp.EXCHANGES:
        plan = _exchange_plan(exchange, groups, rows=rows, now_utc=now_utc,
                              lot_of=lot_of, status=status, note=note)
        if exchange == home:
            listed = {leg["leg_key"] for leg in plan["legs"]}
            idle = [_idle_future(f, exchange, lot_of(f.tradingsymbol)) for f in futures]
            plan["legs"] = sorted(plan["legs"] + [x for x in idle if x["leg_key"] not in listed],
                                  key=lambda leg: leg["id"])
        plans.append(plan)
    return {"generated_at": now_utc.isoformat(), "exchanges": plans}
