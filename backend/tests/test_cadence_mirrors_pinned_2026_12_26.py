"""#99: poll intervals / TTLs that are mirrored only by comments are pinned
here, so changing one number fails this test until its mirrors (comments,
frontend poll cadence, seeded setting) are updated on purpose.

Read-only on strict-mode modules (positions / orders): constants are imported,
never edited."""
from backend.shared.helpers import settings as S


def _seed(key):
    return next(r[3] for r in S.SEEDS if r[1] == key)


def test_positions_cache_ttl_is_30s():
    from backend.api.routes import positions
    assert positions._TTL == 30


def test_orders_cache_ttl_is_15s():
    from backend.api.routes import orders
    assert orders._ORDERS_TTL == 15


def test_strategy_analytics_ttl_matches_the_pulse_tick_cadence():
    """Comment in options.py: 'matches frontend poll cadence' (5 s)."""
    from backend.api.routes import options
    assert options._STRATEGY_ANALYTICS_CACHE_TTL * 1000 == _seed("pulse.tick_interval_ms")


def test_settled_offset_and_summary_offsets_are_15():
    from backend.api.algo import market_lifecycle as ml
    assert ml._DEFAULT_SETTLED_OFFSET_MIN == _seed("market_lifecycle.settled_offset_min") == 15
    assert _seed("performance.open_summary_offset_min") == _seed("performance.close_summary_offset_min") == 15


def test_backstop_poll_seed_is_one_minute():
    assert _seed("polling.slow_ms") == 60000
