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


def test_hedge_guard_timeout_and_pulse_seed_come_from_cadence():
    from backend.api.algo import actions_live
    from backend.api.routes import orders_helpers
    from backend.shared.helpers import settings as S

    assert actions_live._AL_HEDGE_GUARD_TIMEOUT_S == cadence.HEDGE_GUARD_TIMEOUT_S == 8
    src = (API / "algo/actions_live.py").read_text()
    assert "HEDGE_GUARD_TIMEOUT_S as _AL_HEDGE_GUARD_TIMEOUT_S" in src
    # the order-book read keeps its own literal (orders module); pinned equal
    assert orders_helpers._BROKER_ORDERS_TIMEOUT == cadence.HEDGE_GUARD_TIMEOUT_S

    seeds = Path(S.__file__).read_text()
    assert '"int", STRATEGY_ANALYTICS_TTL_S * 1000,' in seeds
    assert next(r[3] for r in S.SEEDS if r[1] == "pulse.tick_interval_ms") == 5000
    from backend.shared.helpers import settings_seeds_extra as X
    assert '"int", SETTLED_OFFSET_MIN,' in Path(X.__file__).read_text()
