"""GAP-78: a gate name is never used as a holiday-feed / market_holidays key."""
from unittest.mock import patch

from backend.brokers import broker_apis
from backend.brokers.holiday_feed_key import holiday_feed_key


def test_alias_mapping():
    assert holiday_feed_key("NON-MCX") == "NSE"
    assert holiday_feed_key("non-mcx") == "NSE"
    assert holiday_feed_key("MCX") == "MCX"
    assert holiday_feed_key("NSE") == "NSE"


def test_cold_fetch_under_gate_name_uses_nse_key_everywhere():
    seen = {}
    broker_apis._HOLIDAY_CACHE.clear()
    with patch.object(broker_apis, "_read_market_holidays_sync", return_value=set()), \
         patch.object(broker_apis, "_fetch_holidays_from_nse", side_effect=lambda e: seen.setdefault("nse", e) and {1}), \
         patch.object(broker_apis, "_trigger_holidays_store_populate", side_effect=lambda e, h: seen.setdefault("store", e)), \
         patch.object(broker_apis, "_upsert_market_holidays_async", side_effect=lambda e, h, source="": seen.setdefault("db", e)), \
         patch.dict("backend.api.persistence.holidays_store._MEM_CACHE", {}, clear=True):
        broker_apis.fetch_holidays("NON-MCX")
    assert seen.get("nse") == "NSE" and seen.get("db") == "NSE" and seen.get("store") == "NSE"
    assert "NON-MCX" not in broker_apis._HOLIDAY_CACHE
