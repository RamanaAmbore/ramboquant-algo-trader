"""One account's positions, in the API process or under the connection service.

`broker_apis.fetch_positions(account=...)` builds its handle from this
process's own broker sessions. Under the connection service the API process has
none, so the read is made through the account's broker proxy instead, with the
same per-account normalisation (quantities in contracts, stale marks on failure).
"""
from __future__ import annotations

from backend.brokers import broker_apis


def fetch_account_positions(account: str, **kwargs) -> list:
    """`[DataFrame]` of `account`; a failed read is flagged, never an empty book.
    An empty `account` reads every account."""
    if not account or not broker_apis._use_conn_service():
        return broker_apis.fetch_positions(account=account, **kwargs)
    from backend.brokers import get_broker
    return [broker_apis._fetch_positions_local.__wrapped__(account=account, broker=get_broker(account))]
