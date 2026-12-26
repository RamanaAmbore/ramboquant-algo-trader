"""Blind expiry scan is never an all-clear (#113).

`ExpiryEngine._load_instruments` returns `[]` when the broker call raises
or comes back empty, and the scan then drops every position because no
instrument row is found for it. The caller sees "0 positions expiring
today", which reads exactly like a clean book.

The condition gate that fired the agent already saw a held leg expiring
today on that exchange (from the position rows in the cycle context). So
"the gate rows show an open leg expiring today, the scan did not find that
leg (same account and symbol)" is a contradiction, and so is an empty instrument list.
Both are reported as a critical action-required alert, once per episode.
"""

from __future__ import annotations

from backend.api.algo.expiry_escalation import send_expiry_action_alert
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _inst_exchange(exchange: str) -> str:
    """Instrument list the engine reads for a position exchange (same
    two-bucket rule as `ExpiryEngine._fetch_option_positions`)."""
    return "NFO" if (exchange or "").upper() in ("NSE", "NFO") else "MCX"


def gate_open_legs_expiring_today(shim, exchange: str) -> list[dict]:
    """Open (non-zero quantity) option (CE/PE) rows on `exchange` whose contract
    expires today, from the cycle's own position rows. Real instrument
    expiry first, parser guess only on a cache miss: the same order the
    condition gate uses."""
    from backend.api.algo.grammar import _parsed_or_none, _real_expiry_date_for_symbol
    now = getattr(shim, "now", None)
    today = now.date() if now is not None else None
    out: list[dict] = []
    for r in getattr(shim, "position_rows", None) or []:
        if (r.get("exchange") or "").upper() != exchange:
            continue
        try:
            qty = int(float(r.get("quantity") or 0))
        except (TypeError, ValueError):
            qty = 0
        if qty == 0:
            continue
        sym = r.get("tradingsymbol") or ""
        parsed = _parsed_or_none(sym)
        if not parsed or not parsed.get("expiry"):
            continue
        # R13: the scan lists expiring OPTIONS only. A lone expiring future is
        # not something it could have found, so it is not evidence of a blind scan.
        if parsed.get("kind") != "opt" or parsed.get("opt_type") not in ("CE", "PE"):
            continue
        expiry = _real_expiry_date_for_symbol(sym) or parsed["expiry"]
        if today is not None and expiry == today:
            out.append({"account": r.get("account") or "", "symbol": sym, "qty": qty})
    return out


def blind_scan_findings(engine, shim, exchanges, scanned=None) -> dict[str, dict]:
    """Per exchange: why the scan cannot be trusted, and the gate legs it
    missed. Empty dict when every exchange's scan is consistent. Pass
    `scanned` (the scan's expiring positions) when no engine is at hand;
    the instruments reason is then not known and reads as a plain miss."""
    if scanned is None:
        scanned = getattr(getattr(engine, "state", None), "positions", None) or []
    cache = getattr(engine, "_instruments_cache", None)
    findings: dict[str, dict] = {}
    for exchange in sorted(exchanges or ()):
        gate_legs = gate_open_legs_expiring_today(shim, exchange)
        if not gate_legs:
            continue
        # R9: per leg, not per exchange. One scanned leg on the exchange used
        # to clear every other gate leg there (another account, another symbol).
        found = {(getattr(p, "account", None), p.tradingsymbol) for p in scanned
                 if (p.exchange or "").upper() == exchange}
        missing = [g for g in gate_legs if (g["account"], g["symbol"]) not in found]
        if not missing:
            continue
        no_inst = cache is not None and not cache.get(_inst_exchange(exchange))
        if no_inst:
            reason = "instruments list failed to load or is empty"
        elif not found:
            reason = "scan found no expiring leg"
        else:
            reason = f"scan missed {len(missing)} of {len(gate_legs)} expiring leg(s)"
        findings[exchange] = {"reason": reason, "legs": missing}
    return findings


def render_blind_scan(findings: dict[str, dict]) -> str:
    from backend.shared.helpers.utils import mask_account
    lines: list[str] = [
        "The expiry scan is BLIND, not clean. Nothing was staged or closed "
        "automatically. Check these legs and close by hand if in the money:",
    ]
    for exchange, f in findings.items():
        lines.append(f"{exchange}: {f['reason']}")
        for leg in f["legs"]:
            lines.append(f"  {mask_account(leg['account'])} {leg['symbol']} qty {leg['qty']}")
    return "\n".join(lines)


def report_blind_scan(agent, engine, shim, exchanges, *, source: str,
                      scanned=None) -> str | None:
    """Log ERROR and send the critical alert when the scan is blind for
    any of `exchanges`. Returns the rendered text, or None when the scan
    is consistent. The alert goes out once per (exchange set, day)."""
    try:
        findings = blind_scan_findings(engine, shim, exchanges, scanned)
    except Exception as e:
        logger.error(f"[EXPIRY-BLIND] guard failed ({source}): {e}")
        return None
    if not findings:
        return None
    body = render_blind_scan(findings)
    sent = send_expiry_action_alert(
        "Expiry scan blind: close by hand",
        body, episode="blind_scan:" + ",".join(findings), agent=agent,
        now=getattr(shim, "now", None),
    )
    # ERROR once per episode (it reaches the error alert agent too); the
    # repeats of the same episode stay in the log at WARNING.
    (logger.error if sent else logger.warning)(f"[EXPIRY-BLIND] {source}: {body}")
    return body
