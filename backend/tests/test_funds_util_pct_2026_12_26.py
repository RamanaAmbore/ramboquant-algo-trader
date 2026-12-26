"""#76 DRV-19 backend half: util_pct / total_margin on the /funds payload.

Parity with frontend fundsAggregate.js fundsRowUtilPct / fundsRowUtilPctOrNull
over the same eight shapes as fundsAggregate.test.js.
"""
import msgspec
import pytest

from backend.api.helpers.funds_util import util_pct, util_pct_or_null
from backend.api.routes.funds import _funds_rebuild_total_row
from backend.api.schemas import FundsRow

# (used, avail, expected_or_null) mirroring the JS `old` getter shapes.
SHAPES = [
    (25, 75, 25.0),
    (0, 0, None),
    (None, 10, 0.0),
    (10, None, 100.0),
    (None, None, None),     # {} and null rows
    (-5, 3, None),          # non-positive capacity
    ('12', '88', 12.0),     # numeric strings
    (40, 60, 40.0),
]


@pytest.mark.parametrize("used,avail,exp", SHAPES)
def test_parity_shapes(used, avail, exp):
    assert util_pct_or_null(used, avail) == exp
    assert util_pct(used, avail) == (0 if exp is None else exp)


def _row(**kw):
    base = dict(account="AC1", cash=100.0, avail_margin=58000.0, used_margin=42000.0,
                collateral=0.0)
    base.update(kw)
    return FundsRow(**base)


def test_row_carries_fields_and_existing_values_unchanged():
    r = _row()
    assert r.util_pct == 42.0 and r.util_pct_or_null == 42.0 and r.total_margin == 100000.0
    assert (r.cash, r.avail_margin, r.used_margin, r.live_cash, r.available_funds) == (
        100.0, 58000.0, 42000.0, 0.0, 58000.0)


def test_empty_capacity_null_vs_zero():
    r = _row(avail_margin=None, used_margin=None)
    assert r.util_pct == 0.0 and r.util_pct_or_null is None and r.total_margin == 0.0
    assert r.avail_margin is None  # missing-vs-zero preserved


def test_total_row_and_roundtrip():
    t = _funds_rebuild_total_row([_row(), _row(account="AC2", avail_margin=42000.0, used_margin=58000.0)])
    assert t.account == "TOTAL" and t.total_margin == 200000.0 and t.util_pct == 50.0
    back = msgspec.json.decode(msgspec.json.encode(t), type=FundsRow)
    assert back.util_pct == 50.0
    assert msgspec.structs.replace(t, account="X").util_pct == 50.0
