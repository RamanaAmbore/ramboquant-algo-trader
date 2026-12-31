"""Quote source for chase pricing and the hold-release price check (#110 D2).

A quote is read through the market-data broker (`get_market_data_broker()`,
the failover price broker), not the account's own adapter: a Dhan or Groww
account adapter returns `{}` for a quote, so a Dhan expiry close could never
pass the release price check or price a chase attempt. The account broker is
only the fallback when the market-data broker raises or has no row for the
key. Order placement, modify and cancel stay on the account broker.
"""

from __future__ import annotations

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _market_data_broker():
    from backend.brokers.registry import get_market_data_broker
    return get_market_data_broker()


def market_quote(keys: list[str], account_broker=None, *, market_broker=None) -> dict:
    """`{key: quote}` for `keys`. Market-data broker first; `account_broker`
    fills in only what that did not return."""
    from backend.api.helpers.quote_gateway import order_read  # live, never the stored quotes
    out: dict = {}
    try:
        out = dict(order_read(market_broker or _market_data_broker(), keys) or {})
    except Exception as e:
        logger.warning(f"[QUOTE-SOURCE] market-data quote failed for {keys}: {e}")
    missing = [k for k in keys if not out.get(k)]
    if missing and account_broker is not None:
        try:
            fallback = order_read(account_broker, missing) or {}
        except Exception as e:
            if not out:
                raise
            logger.warning(f"[QUOTE-SOURCE] account quote failed for {missing}: {e}")
            fallback = {}
        out.update({k: v for k, v in fallback.items() if v})
    return out
