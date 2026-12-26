"""#79 DRV-22 backend half: one display-order rule shared with frontend compareAccountsBy."""
import asyncio

from backend.api.helpers.account_order import (
    account_sort_key, load_account_order_map, sort_by_account_order,
)
from backend.api.routes.funds import _funds_order_rows
from backend.api.routes.nav import _nav_build_account_rows
from backend.api.schemas import FundsResponse, FundsRow

ORDER = {"ZG0790": 1, "DH3747": 2, "GR87DF": 3, "DH6847": 4}


def _js_compare(order):
    # transliteration of compareAccountsBy in frontend/src/lib/account.js
    def cmp(a, b):
        oa, ob = order.get(a, 999), order.get(b, 999)
        if oa != ob:
            return oa - ob
        return (a > b) - (a < b)
    return cmp


def test_parity_with_frontend_comparator():
    import functools
    ids = ["DH6847", "ZG0790", "XX0001", "DH3747", "AA0001", "GR87DF"]
    assert sort_by_account_order(ids, ORDER) == sorted(ids, key=functools.cmp_to_key(_js_compare(ORDER)))
    assert sort_by_account_order(ids, ORDER) == ["ZG0790", "DH3747", "GR87DF", "DH6847", "AA0001", "XX0001"]


def test_empty_map_falls_back_to_id():
    assert sort_by_account_order(["B", "A"], None) == ["A", "B"]
    assert account_sort_key({"A": 5})("A") == (5, "A")


def test_loader_returns_dict():
    assert isinstance(asyncio.run(load_account_order_map()), dict)


def test_funds_rows_ordered_total_last_without_mutating_input():
    rows = [FundsRow(account=a, cash=1.0, avail_margin=1.0, used_margin=1.0, collateral=0.0)
            for a in ("DH6847", "TOTAL", "ZG0790")]
    resp = FundsResponse(rows=rows, refreshed_at="x")
    out = _funds_order_rows(resp, ORDER)
    assert [r.account for r in out.rows] == ["ZG0790", "DH6847", "TOTAL"]
    assert [r.account for r in resp.rows] == ["DH6847", "TOTAL", "ZG0790"]
    assert out.rows[0].util_pct == 50.0


def test_nav_rows_follow_order_map():
    by = {a: {"cash": 1.0, "pos_m2m": 0.0} for a in ("DH6847", "ZG0790", "DH3747")}
    rows = _nav_build_account_rows(by, True, False, ORDER)
    assert [r.account for r in rows] == ["ZG0790", "DH3747", "DH6847"]
    assert [r.account for r in _nav_build_account_rows(by, True)] == ["DH3747", "DH6847", "ZG0790"]
