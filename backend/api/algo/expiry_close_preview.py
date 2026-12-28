"""Expiry close PREVIEW for the Expiry-close grid (#146).

"What would be closed if the selected expiry were today?" for one underlying,
optionally narrowed to some expiry dates (none = every expiry held).

Read only. It reuses the engine's position fetch, underlying price lookup and
`classify_prepared` (moneyness, ITM buffer, MCX netting with futures) and the
plan presenter. It never stages or places an order: the closing engine still
selects only the legs that expire today (`ExpiryEngine.scan_positions`).

Futures are listed (netting partner or not) but never marked for close,
because the engine does not close futures.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

from backend.api.algo import expiry_close_plan as cp
from backend.api.helpers.leg_key import leg_key
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

FUTURE_REASON = "Future: the expiry engine does not close futures. Check by hand."
_IST = ZoneInfo("Asia/Kolkata")


def parse_selection(underlying: str | None, expiry: str | None) -> tuple[str, tuple[str, ...]]:
    """(root, sorted ISO expiry dates). `_NEXT` is a UI suffix, not a root."""
    root = (underlying or "").strip().upper().removesuffix("_NEXT")
    dates = tuple(sorted({d.strip() for d in (expiry or "").split(",") if d.strip()}))
    return root, dates


def _scan_sync(root: str, dates: tuple[str, ...]):
    """(engine, option legs, futures): the selection, classified as if each
    expiry date were today."""
    from backend.api.algo.expiry import ExpiryEngine
    engine = ExpiryEngine()
    held = engine._fetch_option_positions()
    futures = [f for f in engine._fetch_future_positions() if f.underlying == root]
    options = [p for p in held if p.underlying == root and p.expiry
               and (not dates or p.expiry.isoformat() in dates)]
    if options:
        ltps = engine._fetch_underlying_ltps(options)
        for p in options:
            p.underlying_ltp = ltps.get(p.underlying, 0)
    for day in sorted({p.expiry for p in options}):
        engine.classify_prepared([p for p in options if p.expiry == day], futures,
                                 ref=datetime.combine(day, time(9, 15), tzinfo=_IST))
    return engine, options, futures


async def _scan(root: str, dates: tuple[str, ...]):
    from backend.api.algo.derivatives import _load_instruments_items
    await _load_instruments_items()
    return await asyncio.to_thread(_scan_sync, root, dates)


def _problems(engine, root: str) -> tuple[str, str]:
    """(status, note): a read that is not complete must not look like 'nothing'."""
    from backend.api.algo.expiry_frame_flags import degraded_frames
    notes = []
    frames = getattr(engine, "_position_frames", None) or []
    bad = degraded_frames(frames)
    if bad:
        notes.append(f"Positions of {len(bad)} account(s) are not a fresh broker read.")
    lost = [d for d in getattr(engine, "_dropped_legs", [])
            if str(d.get("symbol", "")).upper().startswith(root)]
    if lost:
        notes.append(f"{len(lost)} position(s) have no instrument record and are not listed.")
    seen = {str(e).upper() for f in frames if not f.empty and "exchange" in f for e in f["exchange"]}
    cache = getattr(engine, "_instruments_cache", {})
    missing = [e for e in cp.EXCHANGES if e in seen and not cache.get(e)]
    if missing:
        notes.append(f"Instrument list of {', '.join(missing)} did not load.")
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


async def build_preview(underlying: str, expiries: tuple[str, ...] = (),
                        now_utc: datetime | None = None, *, scan=None, fetch_rows=None) -> dict:
    """Plan-shaped preview. Never raises: a failed read is `unavailable`."""
    from backend.api.algo.derivatives import is_mcx_underlying
    now_utc = now_utc or datetime.now(timezone.utc)
    status, note, engine, options, futures, rows = "ok", "", None, [], [], []
    try:
        engine, options, futures = await (scan or _scan)(underlying, expiries)
        status, note = _problems(engine, underlying)
    except Exception as e:
        logger.error(f"[EXPIRY-PREVIEW] position scan failed: {e}")
        status, note = "unavailable", "Position scan failed: the preview is not known. Check the book."
    try:
        rows = await (fetch_rows or cp._session_rows)(now_utc)
    except Exception as e:
        logger.error(f"[EXPIRY-PREVIEW] order rows not read: {e}")
        note = (note + " Order status not known.").strip()
    lot_of = cp._lot_lookup(engine)
    home = "MCX" if is_mcx_underlying(underlying) else "NFO"
    plans = []
    for exchange in cp.EXCHANGES:
        plan = cp.build_exchange_plan(exchange, options, rows=rows, now_utc=now_utc,
                                      lot_of=lot_of, status=status, note=note)
        if exchange == home:
            listed = {leg["id"] for leg in plan["legs"]}
            idle = [_idle_future(f, exchange, lot_of(f.tradingsymbol)) for f in futures]
            plan["legs"] = sorted(plan["legs"] + [x for x in idle if x["id"] not in listed],
                                  key=lambda leg: leg["id"])
        plans.append(plan)
    return {"generated_at": now_utc.isoformat(), "exchanges": plans}
