"""GAP-39 visitor_log idempotent count; (GAP-41 / GAP-50 appended below)."""
import asyncio
from datetime import date, datetime
from unittest.mock import MagicMock, patch


def test_visitor_upsert_is_idempotent_set_not_add():
    from backend.scripts import visitor_report as vr
    captured = {}

    class _Sess:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def execute(self, stmt): captured["stmt"] = stmt
        async def commit(self): pass

    rec = MagicMock(count=7, cf_country="IN", first_dt=datetime(2026, 12, 24, 1), last_dt=datetime(2026, 12, 24, 2),
                    last_path="/x", user_agent="ua")
    with patch("backend.api.database.async_session", lambda: _Sess()):
        asyncio.run(vr._upsert_records({"1.2.3.4": rec}, date(2026, 12, 24), {}))
    from sqlalchemy.dialects import postgresql
    sql = str(captured["stmt"].compile(dialect=postgresql.dialect()))
    set_part = sql.split("DO UPDATE SET")[1]
    assert "greatest(visitor_log.request_count" in set_part.lower().replace("greatest (", "greatest(")
    assert "visitor_log.request_count + " not in set_part


def test_forming_bar_is_not_persisted():
    from backend.api.persistence.intraday_forming import drop_forming_bars, interval_minutes
    assert interval_minutes("30minute") == 30 and interval_minutes("day") == 0
    now = datetime(2026, 12, 24, 5, 40, tzinfo=__import__("datetime").timezone.utc)
    bars = [{"bar_ts": "2026-12-24T05:00:00+00:00"}, {"bar_ts": "2026-12-24T05:30:00+00:00"}]
    assert drop_forming_bars(bars, "30minute", now) == bars[:1]
    assert drop_forming_bars(bars, "day", now) == bars


def test_enqueue_persist_skips_forming_bar():
    from backend.api.persistence import intraday_store as st, write_queue
    now = datetime.now(__import__("datetime").timezone.utc)
    done = {"bar_ts": (now - __import__("datetime").timedelta(hours=2)).isoformat()}
    forming = {"bar_ts": now.isoformat()}
    with patch.object(write_queue, "enqueue_disk"), patch.object(write_queue, "enqueue_db") as db:
        st.IntradayStore()._enqueue_persist(("S", "NSE", "2026-12-24", "30minute"), (0.0, [done, forming]))
    assert db.call_args[0][0]["bars"] == [done]


def test_broker_issue_day_basis_is_explicit_ist():
    from backend.api.helpers.broker_issue_query import AGGREGATE_SQL
    assert "AT TIME ZONE 'Asia/Kolkata'" in AGGREGATE_SQL
    assert "event_ts::date" not in AGGREGATE_SQL


def test_ops_tasks_uses_the_shared_query():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "api/background_tasks/ops_tasks.py").read_text()
    assert "AGGREGATE_SQL" in src and "event_ts::date" not in src
