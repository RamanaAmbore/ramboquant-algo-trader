"""GAP-82: read-path hour literals resolve through market_times / exchange_clock."""
from datetime import date, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.shared.helpers import market_times as mt

ROOT = Path(__file__).resolve().parents[1]


def test_nse_close_on_uses_schedule_row_then_fallback():
    early = SimpleNamespace(date=date(2026, 11, 8), session_name="early", open_time=time(9, 15), close_time=time(13, 0))
    with patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date", return_value=[early]):
        assert mt.nse_close_on(date(2026, 11, 8)) == time(13, 0)
    with patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date", return_value=[]):
        assert mt.nse_close_on(date(2026, 12, 23)) == time(15, 30)
    with patch("backend.api.helpers.exchange_clock._effective_gate_rows_for_date", side_effect=RuntimeError):
        assert mt.nse_close_on(date(2026, 12, 23)) == mt.NSE_CLOSE


def test_read_path_files_have_no_bare_time_calls():
    for rel in ("api/routes/positions.py", "api/routes/positions_model_pnl.py", "api/helpers/snapshot_gate.py"):
        src = (ROOT / rel).read_text()
        code = [l for l in src.splitlines() if not l.lstrip().startswith("#")]
        assert not [l for l in code if "_time(8, 0)" in l or "_time(15, 30)" in l or "_dtime(17, 0)" in l
                    or "_dtime(15, 30)" in l], rel


def test_session_reset_is_the_named_constant():
    assert mt.SESSION_RESET == time(8, 0)
    src = (ROOT / "api/routes/positions_model_pnl.py").read_text()
    # one direct import plus the shared session_anchor helper (#39, DRV-06): no literal 08:00
    assert src.count("SESSION_RESET as _RESET") + src.count("session_anchor") >= 2
