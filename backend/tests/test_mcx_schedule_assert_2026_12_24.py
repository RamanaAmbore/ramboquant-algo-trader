"""GAP-28: daily assertion on the MCX default schedule row."""
from datetime import date, time
from types import SimpleNamespace
from unittest.mock import patch

from backend.api.helpers import mcx_schedule_assert as a


def test_pure_checks():
    win = time(23, 55)
    assert a.mcx_row_problem(time(23, 55), time(0, 10), win) is None
    assert a.mcx_row_problem(time(23, 55), time(23, 55), win) is None
    assert "earlier than the resolved close" in a.mcx_row_problem(time(23, 30), time(23, 45), win)
    assert "before the resolved close" in a.mcx_row_problem(time(23, 55), time(23, 45), win)
    assert a.mcx_row_problem(None, None, win)


def test_check_reads_default_row_and_warns():
    row = SimpleNamespace(date=None, session_name="regular", close_time=time(23, 30), snapshot_time=None, source="operator")
    with patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date", return_value=[row]), \
         patch("backend.api.algo.derivatives.mcx_non_agri_close_time", return_value=time(23, 55)):
        assert "earlier than the resolved close" in a.check_mcx_schedule_row(date(2026, 12, 24))
    ok = SimpleNamespace(date=None, session_name="regular", close_time=time(23, 55), snapshot_time=None, source="system")
    with patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date", return_value=[ok]), \
         patch("backend.api.algo.derivatives.mcx_non_agri_close_time", return_value=time(23, 55)):
        assert a.check_mcx_schedule_row(date(2026, 12, 24)) is None


def test_wired_after_dst_sync():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "api/background_tasks/holiday_calendar.py").read_text()
    assert src.index("check_mcx_schedule_row()") > src.index("_sync_mcx_dst_close_time_coro()")
