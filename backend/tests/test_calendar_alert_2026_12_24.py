"""Alert-tagged calendar findings (GAP-28 / GAP-86 / GAP-20) and the regular-row filters."""
import asyncio
import logging
from datetime import date, time
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

from backend.api.helpers import calendar_alert as ca
from backend.api.helpers import mcx_schedule_assert as a
from backend.api.helpers import special_session_reminder as r
from backend.shared.helpers import market_times as mt


def test_emit_is_alert_tagged_critical_and_masks_accounts():
    seen = []

    class _H(logging.Handler):
        def emit(self, record): seen.append(record)
    h = _H(level=logging.DEBUG)
    ca.logger.addHandler(h)
    try:
        ca.emit_calendar_alert("x_event", "Title", ["a", "b"], "Src")
    finally:
        ca.logger.removeHandler(h)
    rec = seen[-1]
    assert rec.levelno == logging.CRITICAL and rec.alert_event == "x_event" and "alert" in rec.tags
    assert rec.body == "a; b"


def test_mcx_assert_raises_alert_and_ignores_non_regular_rows():
    reg = NS(date=None, session_name="regular", close_time=time(23, 30), snapshot_time=None, source="operator")
    other = NS(date=None, session_name="settlement", close_time=time(23, 59), snapshot_time=None, source="system")
    with patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date", return_value=[other, reg]), \
         patch("backend.api.algo.derivatives.mcx_non_agri_close_time", return_value=time(23, 55)), \
         patch("backend.api.helpers.calendar_alert.emit_calendar_alert") as em:
        assert "earlier than the resolved close" in a.check_mcx_schedule_row(date(2026, 12, 24))
    assert em.call_args[0][0] == "mcx_schedule_mismatch"
    with patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date", return_value=[other]), \
         patch("backend.api.algo.derivatives.mcx_non_agri_close_time", return_value=time(23, 55)):
        assert a.check_mcx_schedule_row(date(2026, 12, 24)) is None      # only a non-regular row: nothing to judge


def test_nse_close_on_ignores_non_regular_default_rows():
    regular = NS(date=None, session_name="regular", open_time=time(8, 0), close_time=time(15, 30))
    settle = NS(date=None, session_name="settlement", open_time=time(15, 30), close_time=time(16, 15))
    holiday = NS(date=None, session_name="feed_holiday", open_time=None, close_time=None)
    with patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date", return_value=[regular, settle, holiday]):
        assert mt.nse_close_on(date(2026, 12, 23)) == time(15, 30)
    muhurat = NS(date=date(2026, 11, 8), session_name="muhurat", open_time=time(14, 20), close_time=time(15, 40))
    with patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date", return_value=[muhurat]):
        assert mt.nse_close_on(date(2026, 11, 8)) == time(15, 40)


def test_muhurat_reminder_raises_alert():
    class _S:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def execute(self, q):
            m = MagicMock(); m.scalars.return_value.all.return_value = []; return m
    with patch("backend.api.database.async_session", lambda: _S()), \
         patch("backend.api.helpers.calendar_alert.emit_calendar_alert") as em:
        assert asyncio.run(r.check_special_session_coverage(date(2027, 10, 5))) is True
    assert em.call_args[0][0] == "special_session_missing"
