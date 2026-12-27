"""A derivative leg the expiry scan cannot look up is never dropped silently (#123).

`ExpiryEngine._fetch_option_positions` finds each position's instrument row by
exact tradingsymbol in the Kite-shaped instrument list. A Dhan or Groww leg
whose symbol is not in that list had no row and was skipped with no log, the
same way a cash-equity row is skipped, so the scan read as clean.

A non-zero position on an exchange the engine routes (NFO, MCX) with no
instrument row is now logged CRITICAL, like an unsupported exchange, once per
account and symbol per day, and kept on `engine._dropped_legs` for the scan's
callers. An EMPTY instrument list is not reported here: that is a blind scan,
which `expiry_check_inputs` and `expiry_scan_guard` already alert on.
"""

from __future__ import annotations

from backend.api.algo.expiry_cycle_config import EXCHANGES as DERIVATIVE_EXCHANGES  # the expiry agents' exchanges
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

_LOGGED: dict[tuple, str] = {}


def reset() -> None:
    _LOGGED.clear()


def _today_iso() -> str:
    from backend.shared.helpers.date_time_utils import timestamp_indian
    return timestamp_indian().date().isoformat()


def note_dropped_leg(engine, row, inst_exchange: str) -> None:
    """Record and log a position row that has no instrument row. Never raises."""
    try:
        exchange = str(row.get("exchange", "") or "").upper()
        if exchange not in DERIVATIVE_EXCHANGES:
            return                                    # cash equity: not in an F&O list by design
        if not (getattr(engine, "_instruments_cache", None) or {}).get(inst_exchange):
            return                                    # empty list: the blind-scan checks own it
        account, symbol = str(row.get("account", "") or ""), str(row.get("tradingsymbol", "") or "")
        leg = {"account": account, "symbol": symbol, "exchange": exchange,
               "qty": int(row.get("quantity", 0))}
        engine._dropped_legs.append(leg)
        day = _today_iso()
        if _LOGGED.get((account, symbol)) == day:
            return
        for key in [k for k, v in _LOGGED.items() if v != day]:
            _LOGGED.pop(key, None)
        _LOGGED[(account, symbol)] = day
        from backend.shared.helpers.utils import mask_account
        logger.critical(
            f"[EXPIRY] {symbol} ({mask_account(account)}) qty {leg['qty']} on {exchange} is not "
            f"in the {inst_exchange} instrument list, so its expiry and strike are unknown and "
            f"the expiry scan skipped it. This position needs MANUAL review for expiry-day "
            f"risk; it will NOT be auto-closed by this engine.")
    except Exception as e:
        logger.error(f"[EXPIRY] dropped-leg report failed: {e}")
