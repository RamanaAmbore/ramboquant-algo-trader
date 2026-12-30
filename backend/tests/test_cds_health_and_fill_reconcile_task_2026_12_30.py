"""#131: the CDS close has a health check; the fill reconcile is a market cycle task."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import market_cycle as mc
from backend.api.algo import market_cycle_pnl
from backend.api.algo import snapshot_health as sh
from backend.api.algo import trade_fill_reconcile as rec


def test_currency_findings():
    assert sh.evaluate_currency(0, 0, 0) == []
    assert sh.evaluate_currency(2, 0, 0) == []
    assert "no close price" in sh.evaluate_currency(2, 0, 1)[0]
    assert "prev_close == ltp" in sh.evaluate_currency(5, 5, 0)[0]


def test_cds_close_check_reads_only_currency_rows_and_alerts():
    assert "exchange IN ('CDS', 'BCD')" in sh._CDS_SQL and "qty <> 0" in sh._CDS_SQL
    with patch.object(sh, "_load_currency", AsyncMock(return_value=(3, 0, 3))), \
         patch.object(sh, "_load", AsyncMock(side_effect=AssertionError("NSE read"))), \
         patch("backend.api.helpers.calendar_alert.emit_calendar_alert") as em:
        assert asyncio.run(sh.check_close_snapshot("cds"))
    assert em.call_args[0][3] == "Close snapshot (cds)"


def test_fill_reconcile_task_declaration():
    t = mc.engine().cycle.tasks["trade_fill_reconcile"]
    assert t.run is market_cycle_pnl.trade_fill_reconcile
    assert (t.stage, t.days, t.catchup.name, t.after, t.needs, t.prod_only) == (
        "0800-all-open", "every_day", "always", ("pnl_kite",), (), True)
    assert t.catchup.interval_s == 1800 and not hasattr(rec, "_task_trade_fill_reconcile")


@pytest.mark.parametrize("pending, raises", [(False, False), (True, True)])
def test_task_fails_while_work_is_still_due(pending, raises):
    run = mc.engine().cycle.tasks["trade_fill_reconcile"].run
    with patch.object(rec, "reconcile_if_due", AsyncMock(return_value=None)) as due, \
         patch.object(rec, "reconcile_pending", AsyncMock(return_value=pending)):
        if raises:
            with pytest.raises(RuntimeError):
                asyncio.run(run(None))
        else:
            asyncio.run(run(None))
    due.assert_awaited_once()
