"""#145: through the market cycle, a strategy holding an MCX lot is polled from
15:45 until the MCX close and gets exactly one row, dated that day (winter: the
close is 23:55 and the task's window ends at midnight)."""
from __future__ import annotations

from datetime import time as dtime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.background_tasks import post_market as pm
from backend.tests.test_market_cycle_snapshots_2026_12_29 import run
from backend.tests.test_market_cycle_snapshots_characterisation_2026_12_29 import (  # noqa: F401
    WMON, WTUE, at, world)

pytestmark = pytest.mark.asyncio


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return self

    def all(self):
        return self.rows


def _session(world, written):
    class _S:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def execute(self, stmt, *a, **k):
            text = str(stmt)
            if text.lstrip().upper().startswith("INSERT"):
                written.append((world.now, stmt.compile().params["as_of_date"]))
            if "strategy_lots" in text:
                return _Rows([("MCX",)])
            if "strategy_snapshots" in text:
                return _Rows([(1,) for _ in written[:1]])
            return _Rows([SimpleNamespace(id=1, slug="s1", is_active=True)])

        async def commit(self):
            pass
    return _S()


async def test_one_row_dated_the_day_is_written_after_the_mcx_close(world):
    written: list = []
    mid = lambda e, o, now=None: world.now.date() == WMON and world.now.time() < dtime(23, 55)
    with patch("backend.api.database.async_session", lambda: _session(world, written)), \
            patch("backend.api.helpers.segment_cfg.snapshot_mid_session", mid), \
            patch.object(pm, "_strategy_snapshot_notional_by_id", AsyncMock(return_value={})), \
            patch.object(pm, "_strategy_snapshot_algo_pnl_fallback_by_id",
                         AsyncMock(return_value={})), \
            patch("backend.api.algo.lot_ledger.compute_strategy_pnl",
                  AsyncMock(return_value={"open_lots_count": 1, "realised_pnl": 0.0})), \
            patch("backend.api.algo.lot_ledger.compute_unrealised_marked_to_ltp",
                  AsyncMock(return_value=5.0)):
        await run(world, ("strategy_snapshot",), at(WMON, 15, 40), at(WTUE, 0, 30))
    assert len(written) == 1, written
    stamp, as_of = written[0]
    assert as_of == WMON and at(WMON, 23, 55) <= stamp < at(WTUE, 0, 0)
