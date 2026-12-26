"""Inputs of the independent expiry checks (#110 R10).

`ExpiryEngine._load_instruments` returns `[]` when the instrument list
cannot be loaded, and the position fetch then drops every leg because it
finds no instrument row. To the dead-man and readiness checks that read as
"no legs expire today", so they marked themselves done for the day. An
instruments failure is now its own error: the check is not marked done, it
runs again on the next pass, and an action-required alert says it is blind.
"""

from __future__ import annotations

from backend.api.algo.expiry_escalation import send_expiry_action_alert
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


class InstrumentsNotLoaded(RuntimeError):
    """The engine needed an exchange's instrument list and got none."""


def _bucket(exchange: str) -> str:
    return "NFO" if (exchange or "").upper() in ("NSE", "NFO") else "MCX"


def assert_instruments_loaded(engine, exchange: str) -> None:
    """Raise when the engine tried to load `exchange`'s instruments (it held
    a position there) and the list came back empty."""
    cache = getattr(engine, "_instruments_cache", None) or {}
    bucket = _bucket(exchange)
    if bucket in cache and not cache[bucket]:
        raise InstrumentsNotLoaded(f"{bucket} instrument list failed to load or is empty")


def alert_check_blind(check: str, exchange: str, error, now=None) -> bool:
    body = (f"The {check} for {exchange} could not run: {error}. It has NOT confirmed that "
            f"nothing expires today and will try again on the next pass. Check the expiring "
            f"legs by hand.")
    logger.error(f"[EXPIRY-CHECK-BLIND] {body}")
    return send_expiry_action_alert(f"{exchange} expiry: {check} is blind", body,
                                    episode=f"check_blind:{check}:{exchange}", now=now)
