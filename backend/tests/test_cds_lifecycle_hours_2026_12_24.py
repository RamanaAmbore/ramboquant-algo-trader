"""GAP-17 (#25 Sprint 3): the cds lifecycle segment follows currency_hours."""
from datetime import time
from unittest.mock import patch

from backend.api.algo import market_lifecycle as ml

CFG = {
    "market_segments": {"equity": {"holiday_exchange": "NSE", "exchanges": ["NSE", "CDS"],
                                   "sessions": [{"start": "09:15", "end": "15:30"}]}},
    "currency_hours": {"sessions": [{"start": "09:00", "end": "17:00"}]},
}


def _segments(cfg):
    with patch.object(ml, "config", cfg):
        return ml._enumerate_exchanges()


def test_cds_uses_currency_window_not_equity():
    out = _segments(CFG)
    assert out["nse"]["hours_end"] == time(15, 30)
    assert out["cds"]["hours_start"] == time(9, 0)
    assert out["cds"]["hours_end"] == time(17, 0)
    assert out["cds"]["sessions"] == [{"start": time(9, 0), "end": time(17, 0)}]


def test_cds_falls_back_to_equity_without_currency_hours():
    cfg = {"market_segments": CFG["market_segments"]}
    out = _segments(cfg)
    assert out["cds"]["hours_end"] == time(15, 30)
