"""A failed or partial expiry scan is never quiet (#110 R8).

The close fire used to log one ERROR and return when the scan raised, and to
mention UNKNOWN-moneyness legs (underlying price not resolved, so the leg is
neither closed nor cleared) only when nothing else needed closing. Both now
send an action-required alert, and the scan is tried up to three times
inside the fire before it is given up.
"""

from __future__ import annotations

import asyncio

from backend.api.algo.expiry_escalation import send_expiry_action_alert
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

SCAN_ATTEMPTS = 3
RETRY_PAUSE_SECONDS = 2.0


async def scan_with_retry(engine, agent, shim, exchanges, *, attempts: int = SCAN_ATTEMPTS,
                          pause: float = RETRY_PAUSE_SECONDS) -> list | None:
    """`engine.scan_positions()` off the event loop, retried. Returns the
    legs to close, or None after the last failure (alert sent)."""
    slug, error = getattr(agent, "slug", "?"), None
    for attempt in range(1, attempts + 1):
        try:
            return await asyncio.to_thread(engine.scan_positions)
        except Exception as e:
            error = e
            logger.error(f"[LIVE] expiry_auto_close: scan failed for agent {slug} "
                         f"(attempt {attempt} of {attempts}): {e}")
            if attempt < attempts and pause > 0:
                await asyncio.sleep(pause)
    names = sorted(exchanges or ())
    send_expiry_action_alert(
        "Expiry scan failed: close by hand",
        f"The expiry close scan failed {attempts} times in a row for {', '.join(names)} "
        f"({error}). Nothing was staged or closed by this fire. Check the expiring legs "
        f"and close by hand if in the money.",
        episode="scan_failed:" + ",".join(names), agent=agent, now=getattr(shim, "now", None))
    return None


def unknown_moneyness_legs(engine, exchanges) -> list:
    wanted = {e.upper() for e in (exchanges or ())}
    return [p for p in (getattr(getattr(engine, "state", None), "positions", None) or [])
            if (p.exchange or "").upper() in wanted and p.moneyness == "UNKNOWN"]


def report_unknown_moneyness(agent, engine, shim, exchanges, *, log=None) -> list:
    """Alert for expiring legs the scan could not classify. Runs whether or
    not other legs are being closed. Returns the legs. Never raises. `log` is
    the calling action's logger (its CRITICAL line is what the log agents tag)."""
    try:
        legs = unknown_moneyness_legs(engine, exchanges)
        if not legs:
            return []
        from backend.shared.helpers.utils import mask_account
        names = sorted(exchanges or ())
        body = (f"{len(legs)} expiring position(s) in {names} have UNKNOWN moneyness "
                f"(underlying price not resolved) and were skipped. This is not a clean "
                f"scan. Check and close by hand if in the money:\n"
                + "\n".join(f"  {mask_account(p.account)} {p.tradingsymbol} "
                            f"qty {getattr(p, 'quantity', '?')}" for p in legs))
        (log or logger).critical(f"[LIVE] expiry_auto_close: agent {getattr(agent, 'slug', '?')}: {body}")
        send_expiry_action_alert(
            "Expiry scan partial: legs with unknown moneyness", body,
            episode="unknown_moneyness:" + ",".join(
                sorted(f"{p.account}:{p.tradingsymbol}" for p in legs)),
            agent=agent, now=getattr(shim, "now", None))
        return legs
    except Exception as e:
        logger.error(f"[EXPIRY-SCAN] unknown-moneyness report failed: {e}")
        return []
