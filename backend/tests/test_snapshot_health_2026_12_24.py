"""GAP-20: post-close snapshot health (missing account batch, prev_close ~ ltp)."""
import asyncio
from unittest.mock import patch

from backend.api.algo import snapshot_health as sh


def test_account_with_no_rows_at_all_is_flagged():
    f = sh.evaluate("NON-MCX", [], present_accounts=["AC1"], expected_accounts=["AC1", "AC2"])
    assert f == ["no snapshot rows at all for account AC2 in today's session"]


def test_flattened_segment_is_not_a_missing_batch():
    # AC1 held MCX positions last week, flattened them, and now only has NFO rows
    # (or just the confirmed-empty marker): present at the account level -> no finding.
    flat_rows = [("AC1", "NFO", 3, 0)]
    assert sh.evaluate("MCX", flat_rows, present_accounts=["AC1"], expected_accounts=["AC1"]) == []
    assert sh.evaluate("NON-MCX", [], present_accounts=["AC1"], expected_accounts=["AC1"]) == []


def test_flat_ratio_needs_min_rows_and_threshold():
    assert sh.evaluate("NON-MCX", [("A", "NFO", 4, 4)], ["A"], ["A"]) == []          # too few rows
    assert sh.evaluate("NON-MCX", [("A", "NFO", 10, 2)], ["A"], ["A"]) == []         # ratio low
    f = sh.evaluate("NON-MCX", [("A", "NFO", 10, 9)], ["A"], ["A"])
    assert len(f) == 1 and "prev_close == ltp" in f[0]
    assert sh.evaluate("MCX", [("A", "NFO", 10, 10)], ["A"], ["A"]) == []            # other gate


def test_presence_sql_covers_every_snapshot_kind_not_just_positions():
    for q in (sh._PRESENT_SQL, sh._EXPECTED_SQL):
        assert "positions_empty" in q and "holdings" in q and "funds" in q


def test_handler_alerts_with_own_wording_and_never_raises():
    async def fake_load(d):
        return [("A", "NFO", 10, 10)], ["A"], ["A"]
    with patch.object(sh, "_load", fake_load), \
         patch("backend.api.helpers.calendar_alert.emit_calendar_alert") as em:
        out = asyncio.run(sh.check_close_snapshot("nse"))
    assert out and em.call_count == 1
    assert em.call_args[0][0] == "close_snapshot_health" and "failed" not in em.call_args[0][1].lower()

    async def boom(d):
        raise RuntimeError("db down")
    with patch.object(sh, "_load", boom):
        assert asyncio.run(sh.check_close_snapshot("nse")) == []


def test_runs_after_the_nse_and_mcx_settled_snapshots():
    from backend.api.algo import market_cycle as mc
    tasks = mc.engine().cycle.tasks
    keys = ("snapshot_health_nse", "snapshot_health_mcx", "snapshot_health_cds")
    assert [(tasks[k].stage, tasks[k].days) for k in keys] == [
        ("1530-nse-close", "nse_open"), ("2330-mcx-close", "mcx_open"),
        ("1700-cds-close", "cds_open")]
