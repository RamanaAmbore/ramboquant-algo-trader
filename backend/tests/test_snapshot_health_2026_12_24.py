"""GAP-20: post-close snapshot health (missing batch, prev_close ~ ltp)."""
import asyncio
from datetime import date
from unittest.mock import patch

from backend.api.algo import snapshot_health as sh


def test_missing_batch_for_expected_account_is_flagged():
    exp = [("AC1", "NFO"), ("AC2", "NFO"), ("AC3", "MCX")]
    today = [("AC1", "NFO", 3, 0)]
    f = sh.evaluate("NON-MCX", today, exp)
    assert f == ["no positions batch for account AC2 (NON-MCX) in today's session"]
    assert sh.evaluate("MCX", today, exp)[0].startswith("no positions batch for account AC3")


def test_flat_ratio_needs_min_rows_and_threshold():
    assert sh.evaluate("NON-MCX", [("A", "NFO", 4, 4)], []) == []          # too few rows
    assert sh.evaluate("NON-MCX", [("A", "NFO", 10, 2)], []) == []         # ratio low
    f = sh.evaluate("NON-MCX", [("A", "NFO", 10, 9)], [])
    assert len(f) == 1 and "prev_close == ltp" in f[0]


def test_handler_alerts_once_and_never_raises():
    async def fake_load(d):
        return [("A", "NFO", 10, 10)], []
    with patch.object(sh, "_load", fake_load), \
         patch("backend.api.algo.snapshot_failure_alert.emit_snapshot_failure_alert") as em:
        out = asyncio.run(sh.check_close_snapshot("nse"))
    assert out and em.call_count == 1 and em.call_args[0][0] == "nse:health"

    async def boom(d):
        raise RuntimeError("db down")
    with patch.object(sh, "_load", boom):
        assert asyncio.run(sh.check_close_snapshot("nse")) == []
    assert asyncio.run(sh.check_close_snapshot("cds")) == []


def test_registered_on_close_settled_for_nse_and_mcx():
    from backend.api.algo import market_lifecycle_handlers as h
    from backend.api.algo.market_lifecycle import market_lifecycle
    h._reset_for_test()
    with patch.object(market_lifecycle, "register") as reg:
        h.register_default_handlers()
    names = {(c.args[0], c.args[1].__name__) for c in reg.call_args_list}
    assert ("nse:close_settled", "check_close_snapshot") in names
    assert ("mcx:close_settled", "check_close_snapshot") in names
    h._reset_for_test()
