"""Rules of a held profit close (#223): the auto release switch, the alert
text, legs expiring today, and the checks at release.

Placement is not here: holds are staged by `order_hold_gate.record_held_order`
and released by `order_release.release_held_order`.
"""
from __future__ import annotations

from types import SimpleNamespace

from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.order_pool import run_order
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.order_limits import BROKER_TERMINAL_STATUSES

logger = get_logger(__name__)

GAIN_METRIC = "short_option_gain_from_entry_pct"
DEFAULT_HOLD_MIN = 15.0
_PARAMS = ("autorelease", "hold_min")
_ALERTED: set[tuple] = set()  # (row id, kind): one notice per row per process
_UNKNOWN_EXPIRY: set[str] = set()  # logged once


def opted_in(params: "dict | None") -> bool:
    """True when a close_position call carries its own hold parameters."""
    return any(k in (params or {}) for k in _PARAMS)


def _hold_min(params: dict) -> float:
    value = params.get("hold_min")
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    return float(value) if ok else DEFAULT_HOLD_MIN


def _switch_on(params: dict) -> bool:
    return str(params.get("autorelease")).strip().lower() == "true"


def release_minutes(agent, params: "dict | None") -> "float | None":
    """Minutes until a staged close is released by itself; None = never.
    Without `autorelease` the agent's `release_timeout_minutes` decides."""
    params = params or {}
    if "autorelease" in params:
        return _hold_min(params) if _switch_on(params) else None
    from backend.api.algo.actions_live_helpers import _al_resolve_release_timeout_minutes
    return _al_resolve_release_timeout_minutes(agent)


def close_params(agent) -> dict:
    """Params of the agent's first close_position action."""
    for action in getattr(agent, "actions", None) or []:
        if isinstance(action, dict) and action.get("type") == "close_position":
            return action.get("params") or {}
    return {}


def hold_window_text(agent, params: "dict | None") -> str:
    """The time to act and the switch, for the alerts; "" without `autorelease`."""
    params = params or {}
    if "autorelease" not in params:
        return ""
    head = f"You have {_hold_min(params):g} minutes to act. Auto release is "
    if release_minutes(agent, params) is None:
        return head + ("OFF: the close stays held until you release or cancel it, "
                       "and is cleared at session end.")
    return head + (f"ON: it is released after {_hold_min(params):g} minutes unless "
                   f"cancelled, if the profit target still holds and no order is "
                   f"already working.")


def may_expire_today(symbol: str, now=None) -> bool:
    """`symbol` expires on the IST date of `now`, or that cannot be told. Those
    legs belong to the expiry close agent. The parser's monthly date can be days
    off, so on a live tick (`now` within a day of the clock) an unlisted or
    not yet loaded contract counts as unknown. A historical `now` (replay) uses
    the parser's date."""
    from backend.api.algo.grammar import _parsed_or_none, _real_expiry_date_for_symbol
    clock = timestamp_indian()
    if now is None:
        now = clock
    if now.tzinfo is not None:
        now = now.astimezone(clock.tzinfo)
    expiry = _real_expiry_date_for_symbol(symbol)
    if expiry is None:
        if abs((clock.date() - now.date()).days) <= 1:
            if symbol not in _UNKNOWN_EXPIRY:
                _UNKNOWN_EXPIRY.add(symbol)
                logger.warning(f"[PROFIT-HOLD] {symbol}: expiry not in the instruments "
                               f"list yet, leg left out")
            return True
        expiry = (_parsed_or_none(symbol) or {}).get("expiry")
    return expiry == now.date()


def gain_threshold(conditions) -> "float | None":
    """Lowest profit-target leaf of a condition tree; None when it has none."""
    if not isinstance(conditions, dict):
        return None
    if conditions.get("metric") == GAIN_METRIC and conditions.get("op") in (">=", ">"):
        value = conditions.get("value")
        return float(value) if isinstance(value, (int, float)) else None
    found = [t for key in ("all", "any") for c in conditions.get(key) or []
             if (t := gain_threshold(c)) is not None]
    return min(found) if found else None


async def _read_positions(account: str) -> list:
    from backend.api.algo.account_positions import fetch_account_positions
    return await run_order(fetch_account_positions, account)


async def _read_quote(account: str, key: str) -> dict:
    from backend.api.algo.chase_quote_source import market_quote
    from backend.brokers import get_broker
    return await run_order(market_quote, [key], get_broker(account))


def _short_rows(dfs, row) -> list[dict]:
    """Short position rows of the held leg, of its own product when there is one."""
    records = [r for df in dfs or [] if df is not None and not df.empty
               for r in df.to_dict("records")
               if r.get("tradingsymbol") == row.symbol and r.get("exchange") == row.exchange
               and float(r.get("quantity") or 0) < 0]
    return [r for r in records if r.get("product") == row.product] or records


async def auto_release_refusal(row, agent) -> "str | None":
    """Why an auto release must not happen now, None when it may. Only agents
    with a profit target are checked. A leg with no short position left
    passes: the release's position check settles it."""
    target = gain_threshold(getattr(agent, "conditions", None))
    if target is None:
        return None
    if may_expire_today(row.symbol):
        return ("the leg expires today (or its expiry is not known) and the expiry close cannot stage it while "
                "this order is held: release or cancel it by hand")
    from backend.api.algo.grammar_tokens.metric_short_option_gain_from_entry_pct import (
        _metric_short_option_gain_from_entry_pct as gain_of)
    from backend.api.algo.order_release import _positions_data_unreliable
    try:
        dfs = await _read_positions(row.account)
        if _positions_data_unreliable(dfs):
            return "positions data stale or unavailable"
        legs = _short_rows(dfs, row)
        if not legs:
            return None
        key = f"{row.exchange}:{row.symbol}"
        ltp = ((await _read_quote(row.account, key)) or {}).get(key, {}).get("last_price")
        ctx = SimpleNamespace(now=timestamp_indian())
        gains = [gain_of(ctx, {**leg, "last_price": ltp, "price_source": None}) for leg in legs]
    except Exception as e:
        return f"profit could not be checked: {e}"
    if any(g is None for g in gains):
        return "profit could not be checked: no usable price"
    if min(gains) < target:
        return f"profit {min(gains):.1f}% is below the {target:g}% target"
    return None


async def resting_order_reason(account: str, symbol: str) -> "str | None":
    """Why a release must wait for the broker order book: an order is working
    on the symbol, or the book cannot be read."""
    try:
        from backend.brokers import get_broker
        book = await run_order(get_broker(account).orders)
        if not isinstance(book, list):
            return "order book not readable"
        for order in book:
            status = str(order.get("status") or "").upper()
            if str(order.get("tradingsymbol") or "").upper() == symbol.upper() \
                    and status not in BROKER_TERMINAL_STATUSES:
                return (f"a {order.get('transaction_type')} order is already resting on "
                        f"{symbol} (status {status})")
    except Exception as e:
        return f"order book not readable: {e}"
    return None


async def release_block(row, record: dict) -> "str | None":
    """Check at every release (operator or auto) of a held profit close. Other
    categories, expiry closes included, never read the book here."""
    if record.get("category") != "agent_close":
        return None
    return await resting_order_reason(row.account, row.symbol)


async def auto_release_refused(row, category: str, agent) -> bool:
    """True when the sweep must leave this row HELD; says so once per row."""
    if category != "agent_close":
        return False
    why = await auto_release_refusal(row, agent)
    if why is None:
        return False
    logger.info(f"[AUTO-RELEASE] HELD order {row.id} {row.symbol} stays held: {why}")
    kind = "expiry" if may_expire_today(row.symbol) else "target"
    if (row.id, kind) not in _ALERTED:
        _ALERTED.add((row.id, kind))
        try:
            from backend.api.algo.order_events import write_event
            await write_event(row.id, "held", f"Not auto released: {why}", {"actor": "auto-release"})
            if kind == "expiry":
                from backend.shared.helpers.alert_utils import send_order_failure_alert
                send_order_failure_alert(
                    account=row.account, symbol=row.symbol, exchange=row.exchange,
                    side=row.transaction_type, qty=int(row.quantity), mode="live",
                    source="auto-release", error=f"HELD order {row.id}: {why}.",
                    agent_id=row.agent_id, bypass_gates=True)
        except Exception as e:
            logger.warning(f"[AUTO-RELEASE] notice for order {row.id} failed: {e}")
    return True
