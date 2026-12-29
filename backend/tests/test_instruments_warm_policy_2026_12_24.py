"""GAP-53: skip a redundant startup instruments warm when today's dump is cached."""
from __future__ import annotations

import time
from types import SimpleNamespace

from backend.api.persistence.instruments_warm_policy import warm_fresh

TODAY = "2026-12-24"


def _entry(count=10, cycle=TODAY, ttl=100.0):
    return (time.monotonic() + ttl, SimpleNamespace(count=count, cycle_date=cycle))


def test_fresh_entry_skips_the_warm():
    assert warm_fresh(_entry(), TODAY) is True


def test_missing_expired_empty_or_yesterdays_entry_still_warms():
    assert warm_fresh(None, TODAY) is False
    assert warm_fresh(_entry(ttl=-1.0), TODAY) is False
    assert warm_fresh(_entry(count=0), TODAY) is False
    assert warm_fresh(_entry(cycle="2026-12-23"), TODAY) is False


def test_startup_warm_is_gated_and_daily_warm_is_not():
    import inspect
    from backend.api.algo import market_cycle_session
    from backend.api.background_tasks import data_refresh
    src = inspect.getsource(data_refresh._task_instruments)
    assert "_instruments_warm_fresh(_store.get(\"instruments\"))" in src
    # the 08:00 task downloads whatever the cache holds: no freshness gate
    daily = inspect.getsource(market_cycle_session)
    assert "_warm_instruments" in daily and "_instruments_warm_fresh" not in daily
