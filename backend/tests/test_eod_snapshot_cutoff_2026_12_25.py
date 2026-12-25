"""#39: one EOD snapshot cutoff shared by holdings and positions (pure move of the
two weekday-aware copies; values unchanged)."""
from datetime import datetime
from zoneinfo import ZoneInfo

from backend.shared.helpers.session_anchor import eod_snapshot_cutoff

IST = ZoneInfo("Asia/Kolkata")


def _c(y, m, d, h=15, mi=45):
    return eod_snapshot_cutoff(datetime(y, m, d, h, mi, tzinfo=IST))


def test_weekdays_tomorrow_midnight():
    for d in (21, 22, 23, 24, 25):  # Mon..Fri Dec 2026
        assert _c(2026, 12, d) == datetime(2026, 12, d + 1, 0, 0, tzinfo=IST)


def test_saturday_and_sunday_use_saturday_0200():
    assert _c(2026, 12, 26) == datetime(2026, 12, 26, 2, 0, tzinfo=IST)
    assert _c(2026, 12, 27) == datetime(2026, 12, 26, 2, 0, tzinfo=IST)


def test_routes_use_shared_helper():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2] / "backend/api/routes"
    for f in ("holdings.py", "positions.py"):
        src = (root / f).read_text()
        assert "eod_snapshot_cutoff" in src
        assert "_weekday == 5" not in src
