"""#99: the mirrored poll intervals / TTLs come from one module."""
from pathlib import Path

import pytest

from backend.shared.helpers import cadence

API = Path(__file__).resolve().parents[1] / "api"

USES = [
    ("routes/positions.py", "POSITIONS_TTL_S as _TTL"),
    ("routes/holdings.py", "HOLDINGS_TTL_S as _TTL"),
    ("routes/funds.py", "FUNDS_TTL_S as _TTL"),
    ("routes/orders_helpers.py", "ORDERS_TTL_S as _ORDERS_TTL"),
    ("routes/options.py", "STRATEGY_ANALYTICS_TTL_S as _STRATEGY_ANALYTICS_CACHE_TTL"),
    ("algo/market_lifecycle.py", "SETTLED_OFFSET_MIN as _DEFAULT_SETTLED_OFFSET_MIN"),
    ("algo/trade_fill_context.py", "POSITIONS_TTL_S as _POSITIONS_TTL_S"),
    ("algo/trade_fill_derived.py", "ORDERS_TTL_S as _ORDERS_TTL_S"),
]


@pytest.mark.parametrize("path, imported", USES)
def test_consumer_imports_the_shared_value(path, imported):
    assert f"from backend.shared.helpers.cadence import {imported}" in (API / path).read_text()


def test_values_are_unchanged():
    assert (cadence.POSITIONS_TTL_S, cadence.HOLDINGS_TTL_S, cadence.FUNDS_TTL_S,
            cadence.ORDERS_TTL_S, cadence.STRATEGY_ANALYTICS_TTL_S,
            cadence.SETTLED_OFFSET_MIN) == (30, 30, 30, 15, 5, 15)
