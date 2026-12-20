"""A5: `_pnl_gap_active_months` counts qty changes, first appearance after
check_start, and expiry-disappearance as activity."""
from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

import pytest

from backend.api.background import _pnl_gap_active_months


class _Sess:
    def __init__(self, rows):
        self._rows = rows

    async def execute(self, _stmt):
        r = MagicMock()
        r.all.return_value = self._rows
        return r


async def _run(rows, start=date(2026, 6, 1), end=date(2026, 9, 30)):
    return await _pnl_gap_active_months(_Sess(rows), ["A"], start, end)


@pytest.mark.asyncio
async def test_qty_change_counts():
    rows = [("A", "X", "NFO", date(2026, 6, 1), 50), ("A", "X", "NFO", date(2026, 7, 3), 0)]
    assert (2026, 7) in (await _run(rows))[("A", "equity")]


@pytest.mark.asyncio
async def test_carried_unchanged_not_active_in_middle_months():
    rows = [("A", "X", "NFO", date(2026, 6, 1), 50), ("A", "X", "NFO", date(2026, 7, 1), 50),
            ("A", "X", "NFO", date(2026, 9, 30), 50)]
    assert await _run(rows) == {}


@pytest.mark.asyncio
async def test_monthly_contract_open_to_expiry_each_month():
    # Each month opens a new contract and holds it to expiry: no qty change
    # ever, only first appearance + disappearance.
    rows = [
        ("A", "CRUDEOIL26JULFUT", "MCX", date(2026, 7, 6), 10), ("A", "CRUDEOIL26JULFUT", "MCX", date(2026, 7, 28), 10),
        ("A", "CRUDEOIL26AUGFUT", "MCX", date(2026, 8, 5), 10), ("A", "CRUDEOIL26AUGFUT", "MCX", date(2026, 8, 27), 10),
    ]
    months = (await _run(rows))[("A", "commodity")]
    assert {(2026, 7), (2026, 8)} <= months


@pytest.mark.asyncio
async def test_first_row_on_check_start_not_counted_as_open():
    rows = [("A", "X", "NFO", date(2026, 6, 1), 50), ("A", "X", "NFO", date(2026, 9, 30), 50)]
    assert await _run(rows) == {}


@pytest.mark.asyncio
async def test_first_appearance_zero_qty_ignored():
    rows = [("A", "X", "NFO", date(2026, 7, 2), 0)]
    assert await _run(rows) == {}


@pytest.mark.asyncio
async def test_disappearance_without_in_window_expiry_not_counted():
    rows = [("A", "CRUDEOIL26DECFUT", "MCX", date(2026, 6, 1), 10),
            ("A", "CRUDEOIL26DECFUT", "MCX", date(2026, 7, 1), 10)]
    assert await _run(rows) == {}
