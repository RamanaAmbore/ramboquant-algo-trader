"""GAP-66 / GAP-74: CDS/BCD pre-open pin follows currency_hours (09:00);
gate-less exchanges (BCD, NCO) get an EOD ltp from their own session config."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

IST = timezone(timedelta(hours=5, minutes=30))
CFG = {
    "market_segments": {
        "equity": {"holiday_exchange": "NSE", "exchanges": ["NSE", "BSE", "NFO", "BFO", "CDS", "BCD"],
                   "sessions": [{"start": "09:15", "end": "15:30"}],
                   "hours_start": "09:15", "hours_end": "15:30"},
        "commodity": {"holiday_exchange": "MCX", "exchanges": ["MCX", "NCO"],
                      "sessions": [{"start": "09:00", "end": "23:30"}],
                      "hours_start": "09:00", "hours_end": "23:30", "evening_open_on_holidays": True},
    },
    "currency_hours": {"holiday_exchange": "NSE", "sessions": [{"start": "09:00", "end": "17:00"}],
                       "hours_start": "09:00", "hours_end": "17:00"},
}


def _gate(ex):
    return None if ex.upper() in ("BCD", "NCO") else "NON-MCX"  # siblings are gated


def test_segment_cfg_currency_vs_equity():
    from backend.api.helpers.segment_cfg import segment_cfg_for_exchange
    with patch("backend.shared.helpers.utils.config", CFG):
        assert segment_cfg_for_exchange("CDS")["hours_start"] == "09:00"
        assert segment_cfg_for_exchange("BCD")["hours_start"] == "09:00"
        assert segment_cfg_for_exchange("NFO")["hours_start"] == "09:15"
        assert segment_cfg_for_exchange("NCO")["holiday_exchange"] == "MCX"
        assert segment_cfg_for_exchange("ZZZ") is None


def test_currency_not_pinned_at_0905_equity_still_pinned():
    from backend.api.helpers import snapshot_gate as sg
    now = datetime(2026, 12, 23, 9, 5, tzinfo=IST)  # Wednesday
    with patch("backend.shared.helpers.utils.config", CFG), \
         patch("backend.shared.helpers.date_time_utils._segment_is_open",
               side_effect=lambda cfg, n: cfg.get("hours_start") == "09:00"):
        assert sg.is_segment_pending_open("CDS", now) is False
        assert sg.is_segment_pending_open("BCD", now) is False
        assert sg.is_segment_pending_open("NFO", now) is True


def test_gateless_exchange_gets_final_ltp_after_session():
    from backend.api.helpers import segment_cfg as sc
    with patch("backend.shared.helpers.utils.config", CFG), \
         patch("backend.api.helpers.exchange_clock._CACHE", [object()]), \
         patch("backend.api.helpers.exchange_clock._exchange_to_gate", side_effect=_gate), \
         patch("backend.api.helpers.exchange_clock.is_exchange_open", return_value=True), \
         patch("backend.shared.helpers.date_time_utils._segment_is_open", return_value=False):
        assert sc.snapshot_mid_session("BCD", True) is False   # was True -> NULL ltp
        assert sc.snapshot_mid_session("NCO", False) is False
    with patch("backend.shared.helpers.utils.config", CFG), \
         patch("backend.api.helpers.exchange_clock._CACHE", [object()]), \
         patch("backend.api.helpers.exchange_clock._exchange_to_gate", side_effect=_gate), \
         patch("backend.shared.helpers.date_time_utils._segment_is_open", return_value=True):
        assert sc.snapshot_mid_session("BCD", True) is True


def test_gated_exchange_keeps_schedule_answer():
    from backend.api.helpers import segment_cfg as sc
    with patch("backend.api.helpers.exchange_clock._CACHE", [object()]), \
         patch("backend.api.helpers.exchange_clock._exchange_to_gate", return_value="NON-MCX"), \
         patch("backend.api.helpers.exchange_clock.is_exchange_open", return_value=True):
        assert sc.snapshot_mid_session("NFO", True) is True


def test_partial_cache_keeps_schedule_answer():
    from backend.api.helpers import segment_cfg as sc
    with patch("backend.shared.helpers.utils.config", CFG), \
         patch("backend.api.helpers.exchange_clock._CACHE", [object()]), \
         patch("backend.api.helpers.exchange_clock._exchange_to_gate", return_value=None), \
         patch("backend.api.helpers.exchange_clock.is_exchange_open", return_value=True), \
         patch("backend.shared.helpers.date_time_utils._segment_is_open", return_value=False):
        assert sc.snapshot_mid_session("BCD", True) is True   # no gated sibling: cache untrusted
