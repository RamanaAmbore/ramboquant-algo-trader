"""Warn while a chase still fits that MCX netting is about to break (#208).

A near-the-money leg nets only against its own mirror contract
(`expiry_itm_buffer`), so a small move of the underlying can turn a pair that
needs no close into two legs that do, minutes before the close. From cycle 2's
alert time the one-minute trigger re-runs the SAME classifier
(`ExpiryEngine.classify_prepared`) on copies of the scanned legs at shifted
spots, up to `expiry.netting_break_margin_pct` each way, and sends one
action-required alert per leg set per day with the legs and the trigger price.

Alert only: nothing is staged, and the live scan's legs are never touched.
"""

from __future__ import annotations

import copy
from dataclasses import replace

from backend.api.algo.expiry_cycle_config import agent_cycle
from backend.api.algo.expiry_cycle_rules import zero_hold_fits
from backend.api.algo.expiry_escalation import send_expiry_action_alert
from backend.api.algo.expiry_itm_buffer import buffer_pct_for, label_boundaries
from backend.api.algo.expiry_net_pairs import netted_qty
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

SETTING = "expiry.netting_break_margin_pct"
DEFAULT_MARGIN_PCT = 0.5
MAX_MARGIN_PCT = 5.0
# Netting priority also moves with spot (deepest first), so sample between the
# moneyness boundaries too, at this step (% of spot).
_STEP_PCT = 0.05


def margin_pct() -> float:
    """Move of the underlying (% of spot) to look ahead. 0 = off."""
    try:
        from backend.shared.helpers.settings import get_float
        value = float(get_float(SETTING, DEFAULT_MARGIN_PCT))
    except Exception:
        value = DEFAULT_MARGIN_PCT
    return max(0.0, min(MAX_MARGIN_PCT, value))


def _due(exchange: str, mins: float) -> bool:
    """From cycle 2's alert time until no chase fits any more. MCX only:
    NFO has no netting."""
    if exchange != "MCX" or not zero_hold_fits(2, mins):
        return False
    from backend.api.algo.expiry_cycles import cycle_starts
    own = agent_cycle(2, exchange)
    return mins <= cycle_starts()[2] + (own.alert_lead if own else 0.0)


def _classify(probe, legs, futures, spot: float) -> dict:
    """(symbol, product) -> (leg copy, quantity left to close) with the underlying at `spot`."""
    opts = [replace(p, underlying_ltp=spot, needs_close=False, close_reason="") for p in legs]
    probe.classify_prepared(opts, [replace(f) for f in futures])
    return {(p.tradingsymbol, p.product): (p, p.residual_qty if p.needs_close else 0) for p in opts}


def _samples(probe, legs, spot: float, limit: float) -> list[tuple[float, float]]:
    """(edge, spot to classify at) for every interval from `spot` out to
    `limit`, nearest first. `edge` is the price at which the interval starts."""
    lo, hi = sorted((spot, limit))
    edges = {spot, limit}
    buffer = buffer_pct_for(legs[0].underlying)
    for p in legs:
        edges.update(b for b in label_boundaries(p.strike, p.instrument_type,
                                                 probe._ntm_buffer, buffer) if lo < b < hi)
    step = spot * _STEP_PCT / 100.0 * (1 if limit > spot else -1)
    edges.update(spot + step * n for n in range(1, int((hi - lo) / abs(step)) + 1))
    ordered = sorted(edges, reverse=limit < spot)
    return [(a, (a + b) / 2.0) for a, b in zip(ordered, ordered[1:]) if abs(b - a) > 1e-6]


def _first_break(probe, legs, futures, spot: float, limit: float, base: dict):
    """(trigger price, [(leg, extra quantity)]) of the nearest move that takes
    a leg netted now into the close list, or None."""
    for edge, at in _samples(probe, legs, spot, limit):
        moved = _classify(probe, legs, futures, at)
        grown = [(leg, abs(moved[s][1]) - abs(left)) for s, (leg, left) in base.items()
                 if abs(moved[s][1]) > abs(left)]
        if any(netted_qty(leg) for leg, _ in grown):
            return edge, grown
    return None


def find_breaks(engine, legs, futures, margin: float) -> list[dict]:
    """Per (account, underlying, expiry) group and direction: the nearest
    netting break within `margin` % of the current spot."""
    probe = copy.copy(engine)
    probe.quiet_netting = True
    groups: dict[tuple, list] = {}
    for p in legs:
        if p.exchange == "MCX" and p.underlying_ltp > 0:
            groups.setdefault((p.account, p.underlying, p.expiry), []).append(p)
    out = []
    for (account, underlying, _expiry), group in groups.items():
        spot = group[0].underlying_ltp
        own = [f for f in futures if f.account == account and f.underlying == underlying]
        base = _classify(probe, group, own, spot)
        if not any(netted_qty(leg) for leg, _ in base.values()):
            continue
        for word, sign in (("above", 1), ("below", -1)):
            found = _first_break(probe, group, own, spot, spot * (1 + sign * margin / 100.0), base)
            if found:
                out.append({"account": account, "underlying": underlying, "spot": spot,
                            "word": word, "trigger": found[0], "legs": found[1]})
    return out


def _render(breaks: list[dict], mins: float) -> str:
    from backend.shared.helpers.utils import mask_account
    lines = [f"These legs need no close now but will if the underlying moves "
             f"({mins:.0f} min to close):"]
    for b in breaks:
        legs = ", ".join(f"{'BUY' if leg.quantity < 0 else 'SELL'} {qty} {leg.tradingsymbol}"
                         for leg, qty in b["legs"])
        lines.append(f"  {mask_account(b['account'])} {b['underlying']} (now {b['spot']:.2f}) "
                     f"{b['word']} {b['trigger']:.2f}: {legs}")
    lines.append("Nothing is staged for this. Close or roll now, or watch the price: "
                 "a crossing close to the close may leave no time for a chase.")
    return "\n".join(lines)


def _by_leg_set(breaks: list[dict]) -> dict[str, list[dict]]:
    """Breaks keyed by the accounts and symbols they name, so another leg set
    coming into range never repeats this one."""
    out: dict[str, list[dict]] = {}
    for b in breaks:
        key = ",".join(sorted({f"{b['account']}:{leg.tradingsymbol}" for leg, _ in b["legs"]}))
        out.setdefault(key, []).append(b)
    return out


def report_fragile_netting(agent, engine, exchange: str, mins: float, now) -> bool:
    """Alert when netted legs of `exchange` would need closing after a small
    move, once per leg set per day. Returns True when an alert went out.
    Never raises."""
    try:
        margin = margin_pct()
        if margin <= 0 or not _due(exchange, mins):
            return False
        legs = getattr(getattr(engine, "state", None), "positions", None) or []
        breaks = find_breaks(engine, legs,
                             getattr(engine, "_scan_futures", None) or [], margin)
        sent = [send_expiry_action_alert(
            f"{exchange} expiry: netting breaks on a small price move", _render(group, mins),
            episode=f"net_fragile:{exchange}:{key}", agent=agent, now=now)
            for key, group in _by_leg_set(breaks).items()]
        return any(sent)
    except Exception as e:  # a warning must never stop the close cycle
        logger.error(f"[EXPIRY-NETTING-WATCH] {exchange}: check failed: {e}")
        return False
