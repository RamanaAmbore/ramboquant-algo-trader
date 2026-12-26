"""Freeze-quantity slicing and the pre-close margin preflight (#110 R11).

Slicing. An exchange rejects one order above the instrument's freeze
quantity. A close larger than that is staged as slices, one after the other:
the staged quantity is capped at the freeze quantity, and once that slice has
filled the next cycle pass sees the remaining position in its fresh scan and
stages the next slice (`expiry_cycle_rules.restage_keys`, zero hold: the
operator already reviewed the first slice). One row per slice, so the HELD
dedup and the in-flight guard keep working unchanged.

The freeze quantity comes from the instrument row when the broker dump
carries `freeze_qty` (Kite's does not) and otherwise from the setting
`expiry.freeze_qty_by_underlying`, a JSON object such as {"NIFTY": 1800}.
With neither, nothing is capped (as before).

Preflight. `preflight_section` runs the order preflight (segment, freeze,
margin) for every leg that needs closing; `cycle1_preflight` adds it to the
cycle 1 alert only, so a margin shortfall on a buyback is known at T-75.
"""

from __future__ import annotations

import json
from dataclasses import is_dataclass, replace
from types import SimpleNamespace

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

SETTING_KEY = "expiry.freeze_qty_by_underlying"


def _setting_map() -> dict:
    try:
        from backend.shared.helpers.settings import get_string
        raw = json.loads(get_string(SETTING_KEY, "{}") or "{}")
        return {str(k).upper(): int(v) for k, v in raw.items() if int(v) > 0}
    except Exception as e:
        logger.warning(f"[EXPIRY-FREEZE] {SETTING_KEY} is not a JSON object of positive "
                       f"integers, ignored: {e}")
        return {}


def _instrument_freeze(engine, pos) -> int | None:
    bucket = "NFO" if (pos.exchange or "").upper() in ("NSE", "NFO") else "MCX"
    for inst in (getattr(engine, "_instruments_cache", None) or {}).get(bucket) or []:
        if isinstance(inst, dict) and inst.get("tradingsymbol") == pos.tradingsymbol:
            try:
                return int(inst.get("freeze_qty") or 0) or None
            except (TypeError, ValueError):
                return None
    return None


def freeze_qty_for(engine, pos, setting_map: dict | None = None) -> int | None:
    found = _instrument_freeze(engine, pos)
    if found:
        return found
    smap = _setting_map() if setting_map is None else setting_map
    return smap.get(str(getattr(pos, "underlying", "") or "").upper())


def _with_residual(pos, residual: int):
    if is_dataclass(pos):
        return replace(pos, residual_qty=residual)
    return SimpleNamespace(**{**vars(pos), "residual_qty": residual})


def cap_to_freeze(engine, legs) -> list:
    """`legs` with each residual capped at its freeze quantity (first slice).
    A leg within its freeze quantity, or with none known, is returned as is."""
    smap = _setting_map()
    out = []
    for pos in legs:
        try:
            residual = int(pos.residual_qty)
            freeze = freeze_qty_for(engine, pos, smap)
        except Exception:
            out.append(pos)
            continue
        if freeze and abs(residual) > freeze:
            logger.warning(f"[EXPIRY-FREEZE] {pos.tradingsymbol}: close of {abs(residual)} is above "
                           f"the freeze quantity {freeze}; staging a slice of {freeze}, the rest "
                           f"follows when it has filled")
            pos = _with_residual(pos, freeze if residual > 0 else -freeze)
        out.append(pos)
    return out


async def cycle1_preflight(context, exchange: str, positions) -> str | None:
    """The preflight block for the CYCLE 1 pre-close alert only (T-75): the
    alert that fires while the exchange is still nearer cycle 1's start than
    cycle 2's. Any other fire of the shared alert section (cycle 2 alert, the
    auto-close agents' own lines, a context with no countdown) gets None."""
    try:
        from backend.api.algo.expiry_context_shim import expiry_context_shim
        from backend.api.algo.expiry_cycles import cycle_starts
        from backend.api.algo.grammar_tokens.metric_is_expiry_preclose_alert_window import (
            _MINUTES_UNTIL_CLOSE_RESOLVERS)
        resolver = _MINUTES_UNTIL_CLOSE_RESOLVERS.get((exchange or "").upper())
        mins = resolver(expiry_context_shim(context), None) if resolver else None
        starts = cycle_starts()
        if mins is None or float(mins) <= (starts[1] + starts[2]) / 2.0:
            return None
    except Exception as e:
        logger.warning(f"[EXPIRY-PREFLIGHT] {exchange}: cycle check failed, no preflight block: {e}")
        return None
    return await preflight_section(positions)


async def preflight_section(positions, *, run=None) -> str | None:
    """'Preflight' lines for the legs that need closing, or None when there
    are none. Never raises: a preflight that cannot run says so."""
    legs = [p for p in positions or [] if getattr(p, "needs_close", False)
            and int(getattr(p, "residual_qty", 0) or 0) != 0]
    if not legs:
        return None
    if run is None:
        from backend.api.algo.actions_preflight import run_preflight as run
    from backend.shared.helpers.utils import mask_account
    lines = ["Preflight (segment, freeze quantity, margin):"]
    for p in legs:
        side = "SELL" if p.residual_qty > 0 else "BUY"
        order = {"exchange": p.exchange, "tradingsymbol": p.tradingsymbol, "symbol": p.tradingsymbol,
                 "transaction_type": side, "side": side, "quantity": abs(int(p.residual_qty)),
                 "qty": abs(int(p.residual_qty)), "product": p.product, "order_type": "LIMIT",
                 "price": float(getattr(p, "ltp", 0) or 0), "intent": "close"}
        head = f"  {mask_account(p.account)} {side} {order['quantity']} {p.tradingsymbol}: "
        try:
            res = await run(p.account, order)
            blocked = res.get("blocked") or []
            lines.append(head + ("OK" if res.get("ok") and not blocked else "; ".join(
                f"{b.get('code')}: {b.get('reason')}" for b in blocked) or "not OK"))
        except Exception as e:
            lines.append(head + f"preflight could not run ({e})")
    return "\n".join(lines)
