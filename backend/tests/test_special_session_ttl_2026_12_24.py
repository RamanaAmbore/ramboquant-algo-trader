"""GAP-26 (#25 Sprint 3): a special session added after the first resolve of
the day becomes visible within the TTL, or at once via invalidate()."""
import time
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from backend.brokers import broker_apis as ba
from backend.brokers import special_session_ttl as ttl
from backend.api.background_tasks import market_status as ms

TODAY = date(2026, 12, 24)
ROW = {"date": TODAY, "start": None, "end": None, "reason": "muhurat"}


@pytest.fixture(autouse=True)
def _clean():
    ba._SPECIAL_SESSION_CACHE.clear(); ttl._STAMPS.clear()
    yield
    ba._SPECIAL_SESSION_CACHE.clear(); ttl._STAMPS.clear()
    ttl._STATUS_AT = 0.0


def test_unstamped_entry_is_fresh_and_stamped_entry_expires():
    assert ttl.fresh("NSE", (TODAY, []), TODAY)
    ttl.put(ba._SPECIAL_SESSION_CACHE, "NSE", TODAY, [])
    assert ttl.fresh("NSE", ba._SPECIAL_SESSION_CACHE["NSE"], TODAY)
    ttl._STAMPS["NSE"] = time.monotonic() - ttl.TTL_S - 1
    assert not ttl.fresh("NSE", ba._SPECIAL_SESSION_CACHE["NSE"], TODAY)
    assert not ttl.fresh("NSE", (date(2026, 12, 23), []), TODAY)


@pytest.mark.asyncio
async def test_late_added_session_seen_after_ttl_async():
    with patch("backend.shared.helpers.date_time_utils.timestamp_indian") as ti, \
         patch.object(ba, "_read_special_sessions_async", AsyncMock(side_effect=[[], [ROW]])):
        ti.return_value.date.return_value = TODAY
        assert await ba.fetch_special_sessions_async("NSE") == []
        assert await ba.fetch_special_sessions_async("NSE") == []  # cached
        ttl._STAMPS["NSE"] = time.monotonic() - ttl.TTL_S - 1
        assert await ba.fetch_special_sessions_async("NSE") == [ROW]


@pytest.mark.asyncio
async def test_invalidate_clears_both_caches():
    ttl.put(ba._SPECIAL_SESSION_CACHE, "NSE", TODAY, [])
    ttl.put(ba._SPECIAL_SESSION_CACHE, "MCX", TODAY, [])
    ms._MARKET_STATUS_CACHE_DATE = TODAY
    assert ttl.invalidate("NSE") == 1
    assert "NSE" not in ba._SPECIAL_SESSION_CACHE and "MCX" in ba._SPECIAL_SESSION_CACHE
    assert ms._MARKET_STATUS_CACHE_DATE is None


def test_status_cache_expiry():
    assert ttl.status_fresh()          # never stamped -> fresh (legacy/test seeding)
    ttl.status_stamp()
    assert ttl.status_fresh()
    ttl._STATUS_AT = time.monotonic() - ttl.TTL_S - 1
    assert not ttl.status_fresh()
