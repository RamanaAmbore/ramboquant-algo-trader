"""One account-ordering rule for backend payloads (#79 DRV-22 backend half).

Mirrors frontend/src/lib/account.js `compareAccountsBy`: display_order
ascending (unknown account = 999), then account id. The order map is
`{account_id: display_order}` from broker_accounts.display_order.

`load_account_order_map` is the async loader (direct async query, never the
sync thread+asyncio.run path of broker_apis.get_account_order_map, which
corrupts the asyncpg pool when called from a route).
"""
from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping

UNKNOWN_ORDER = 999


def account_sort_key(order_map: Mapping[str, int] | None) -> Callable[[str], tuple[int, str]]:
    """Sort key for an account id under `order_map`."""
    m = order_map or {}
    return lambda a: (m.get(a, UNKNOWN_ORDER), str(a))


def sort_by_account_order(
    items: Iterable[Any], order_map: Mapping[str, int] | None,
    key: Callable[[Any], str] = str,
) -> list[Any]:
    """Return `items` ordered by account display order; `key` extracts the account id."""
    ak = account_sort_key(order_map)
    return sorted(items, key=lambda it: ak(key(it)))


async def load_account_order_map() -> dict[str, int]:
    """{account_id: display_order} from the DB; {} when unreachable."""
    try:
        from sqlalchemy import select
        from backend.api.database import shared_async_session
        from backend.api.models import BrokerAccount
        async with shared_async_session() as sess:
            rows = (await sess.execute(
                select(BrokerAccount.account, BrokerAccount.display_order)
            )).all()
        return {str(r.account): int(r.display_order) for r in rows}
    except Exception:
        return {}


def order_account_rows(resp: Any, order_map: Mapping[str, int] | None) -> Any:
    """Copy of a rows-bearing response (funds) with per-account rows in display
    order and TOTAL last; never mutates the (possibly cached) input."""
    import msgspec
    accts = [r for r in resp.rows if r.account != "TOTAL"]
    totals = [r for r in resp.rows if r.account == "TOTAL"]
    ordered = sort_by_account_order(accts, order_map, key=lambda r: r.account)
    return msgspec.structs.replace(resp, rows=[*ordered, *totals])
