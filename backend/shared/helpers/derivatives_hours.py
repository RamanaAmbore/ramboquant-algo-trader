"""Equity-derivatives (NFO/BFO) hours (#140, SEBI circular of 15 Oct 2026).

Index and stock F&O trade later than the cash session; an expiring INDEX
contract keeps the cash close (that contract-level rule is
``backend/api/helpers/fo_contract.py``). The hours live in config
``derivatives_hours``; no clock time is written here.
"""
from __future__ import annotations

from datetime import time

from backend.shared import exchanges as _exchanges

GROUP = "derivatives"
#: order-hours group -> config block that holds its session (outside market_segments)
HOURS_KEY = {"currency": "currency_hours", GROUP: "derivatives_hours"}


def is_derivatives(exchange: "str | None") -> bool:
    return _exchanges.hours_group_for_exchange(exchange) == GROUP


def config_block() -> "dict | None":
    from backend.shared.helpers.utils import config
    return config.get(HOURS_KEY[GROUP], None)


def cfg_for_group(group: "str | None", segments: dict) -> "dict | None":
    """Session config of an order-hours group; F&O without its own block follows cash."""
    from backend.shared.helpers.utils import config
    own = config.get(HOURS_KEY.get(group, ""), None)
    return own or segments.get("equity" if group == GROUP else group)


def close_time() -> "time | None":
    """Configured F&O close; None when not configured (F&O then follows cash)."""
    cfg = config_block()
    if not cfg:
        return None
    sessions = cfg.get("sessions") or [{"end": cfg.get("hours_end")}]
    try:
        h, m = str(sessions[-1]["end"]).split(":")[:2]
        return time(int(h), int(m))
    except (KeyError, ValueError):
        return None


def cash_exchange(exchange: str) -> str:
    """The cash exchange an F&O exchange belongs to."""
    return "BSE" if (exchange or "").upper() == "BFO" else "NSE"
