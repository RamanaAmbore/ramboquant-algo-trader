"""#39 (DRV-06): one session anchor. Every 08:00 session cutoff derives from
`session_anchor` / `session_date_of` / `session_anchor_sql`, which read
market_times.SESSION_RESET. Characterises the pre-refactor outputs."""
from datetime import date, datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[2]


def test_module_exports():
    from backend.shared.helpers import session_anchor as sa
    from backend.api.algo import expiry_freeze as ef
    assert ef.session_date_of is sa.session_date_of


def test_session_date_of_boundaries():
    from backend.shared.helpers.session_anchor import session_date_of
    assert session_date_of(datetime(2026, 12, 24, 7, 59, tzinfo=IST)) == date(2026, 12, 23)
    assert session_date_of(datetime(2026, 12, 24, 8, 0, tzinfo=IST)) == date(2026, 12, 24)
    assert session_date_of(datetime(2026, 12, 25, 0, 20, tzinfo=IST)) == date(2026, 12, 24)
    # naive input is treated as UTC (legacy behaviour)
    assert session_date_of(datetime(2026, 12, 24, 3, 0)) == date(2026, 12, 24)  # 08:30 IST


def test_session_anchor_matches_legacy_inline_forms():
    from backend.shared.helpers.session_anchor import session_anchor
    ref = datetime(2026, 12, 25, 0, 20, tzinfo=IST)
    assert session_anchor(ref) == datetime(2026, 12, 24, 8, 0, tzinfo=IST)
    # the old positions_snapshot_close form: replace(hour=8), minus a day if future
    now = datetime(2026, 12, 24, 5, 0, tzinfo=IST)
    legacy = now.replace(hour=8, minute=0, second=0, microsecond=0)
    if legacy > now:
        from datetime import timedelta
        legacy -= timedelta(days=1)
    assert session_anchor(now) == legacy
    assert session_anchor(now).tzinfo is not None


def test_sql_literal_unchanged_and_derived():
    from backend.shared.helpers.session_anchor import session_anchor_sql
    from backend.api.routes import positions
    assert positions._SESSION_ANCHOR_CUTOFF_TS_SQL == session_anchor_sql()
    assert session_anchor_sql() == (
        "(date_trunc('day', (captured_at AT TIME ZONE 'Asia/Kolkata') - INTERVAL '8 hours')"
        " + INTERVAL '8 hours') AT TIME ZONE 'Asia/Kolkata'"
    )


def test_model_cutoff_uses_the_anchor():
    from backend.api.routes.positions_model_pnl import _model_session_boundary_cutoff
    ref = datetime(2026, 12, 24, 20, 0, tzinfo=IST)
    assert _model_session_boundary_cutoff(ref) == datetime(2026, 12, 24, 8, 0, tzinfo=IST)


def test_no_inline_0800_cutoff_left_in_migrated_modules():
    for rel in ("backend/api/routes/positions_snapshot_close.py",
                "backend/api/routes/positions_model_pnl.py"):
        src = "\n".join(l for l in (ROOT / rel).read_text().splitlines()
                        if not l.lstrip().startswith("#"))
        assert "hour=8" not in src and "time(8, 0)" not in src, rel
