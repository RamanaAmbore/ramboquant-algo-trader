"""#187: equity and commodity funds rows are separate daily_book rows."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import text

from backend.api.algo.daily_snapshot_rows import _funds_rows, drop_legacy_funds_row, funds_symbol
from backend.tests.test_pnl_range_period_end_187 import _Session


def test_funds_segments_get_their_own_row():
    rows = _funds_rows("A", date(2026, 12, 29),
                       [{"segment_label": "equity", "net": 1}, {"segment_label": "commodity", "net": 2}])
    assert [r["symbol"] for r in rows] == ["__seg__", "__seg__commodity"]
    assert funds_symbol("equity") == "__seg__"


@pytest.mark.asyncio
async def test_backfill_drops_only_the_legacy_row_of_its_own_segment():
    s = _Session()
    s.add("2026-12-01", "funds", "__seg__", 1, 0, segment="commodity")
    s.add("2026-12-02", "funds", "__seg__", 1, 0, segment="equity")
    for day, seg in (("2026-12-01", "commodity"), ("2026-12-02", "commodity"),
                     ("2026-12-02", "equity")):
        await drop_legacy_funds_row(s, {"date": day, "account": "A", "segment": seg})
    left = (await s.execute(text("SELECT segment FROM daily_book"))).fetchall()
    assert [r[0] for r in left] == ["equity"]
