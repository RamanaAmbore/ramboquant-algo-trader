"""Close time of one F&O contract, and the order gate's use of it (#140).

An expiring index contract stops at the cash close; every other F&O contract,
stock contracts on their expiry day included, trades to the F&O close.
"""
from __future__ import annotations

from datetime import date, datetime

from backend.shared.helpers import derivatives_hours as _dh

_EXTRA_INDEX_ROOTS = frozenset({"NIFTYNXT50", "SENSEX50"})


def is_index_root(root: "str | None") -> bool:
    from backend.api.algo.derivatives_symbols import index_spot
    name = (root or "").upper()
    return name in _EXTRA_INDEX_ROOTS or index_spot(name) is not None


def _parsed(symbol: str) -> dict:
    from backend.api.algo.derivatives_symbols import parse_tradingsymbol
    return parse_tradingsymbol(symbol or "") or {}


def contract_close_hm(exchange: str, expiry: date, symbol: str) -> "tuple[int, int] | None":
    """(hour, minute) the contract stops trading on its expiry date. *symbol* is
    a tradingsymbol or an underlying root."""
    from backend.shared.helpers.date_time_utils import close_time_for_exchange
    root = _parsed(symbol).get("root") or symbol
    if _dh.is_derivatives(exchange) and is_index_root(root):
        return close_time_for_exchange(_dh.cash_exchange(exchange), expiry)
    return close_time_for_exchange(exchange, expiry)


#: MCX agri roots (same set as the screen's MCX_AGRI_COMMODITIES).
MCX_AGRI_ROOTS = frozenset({
    "MENTHAOIL", "COTTON", "CASTORSEED", "KAPAS", "CARDAMOM", "CPO", "RBDPMOLEIN",
})


def mcx_analytics_close_hm(root: str, expiry: date) -> "tuple[int, int]":
    """MCX close for DTE/greeks: agri at its day close, every other root at the
    DST-aware evening close (issue 209)."""
    from backend.api.algo.derivatives import mcx_non_agri_close_time
    from backend.shared.helpers import market_times as mt
    close = (mt.MCX_AGRI_CLOSE if (root or "").upper() in MCX_AGRI_ROOTS
             else mcx_non_agri_close_time(expiry))
    return close.hour, close.minute


def analytics_close_hm(root: str, expiry: date) -> "tuple[int, int]":
    """Non-MCX close for DTE/greeks, from an underlying root alone."""
    from backend.api.algo.derivatives_symbols import is_bse_underlying
    from backend.shared.helpers.date_time_utils import close_time_for_exchange
    from backend.shared.helpers import market_times as mt
    if (root or "").upper().endswith("INR"):  # currency pairs: unchanged
        hm = close_time_for_exchange("NSE", expiry)
    else:
        hm = contract_close_hm("BFO" if is_bse_underlying(root) else "NFO", expiry, root)
    return hm or (mt.NSE_CLOSE.hour, mt.NSE_CLOSE.minute)


def contract_ceased(exchange: str, symbol: "str | None", now: "datetime | None" = None) -> bool:
    """True when *symbol* is an index contract expiring today whose trading has
    stopped although its exchange is still open."""
    if not symbol or not _dh.is_derivatives(exchange):
        return False
    parsed = _parsed(symbol)
    if not is_index_root(parsed.get("root")):
        return False
    from backend.api.algo.grammar import _real_expiry_date_for_symbol
    from backend.shared.helpers.date_time_utils import timestamp_indian
    now = now or timestamp_indian()
    if (_real_expiry_date_for_symbol(symbol.upper()) or parsed.get("expiry")) != now.date():
        return False
    close = contract_close_hm(exchange, now.date(), symbol)
    return close is not None and (now.hour, now.minute) > close


def order_gate_key(exchange: str, segment: str, ctx: dict) -> str:
    """The segment flag an exchange's order gate reads. A context without the
    currency / F&O flag (hand-built) keeps the cash-segment flag."""
    from backend.shared import exchanges as _exchanges
    group = _exchanges.hours_group_for_exchange(exchange)
    own = {"currency": "cds_open", _dh.GROUP: "nfo_open"}.get(group)
    if own and own in ctx:
        return own
    return "nse_open" if segment == "equity" else "mcx_open"
