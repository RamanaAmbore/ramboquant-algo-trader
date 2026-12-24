"""#25 OBS-04(a): `_positions_snapshot` must stamp `as_of` with the newest
`captured_at` of the rows it serves, not `raw_rows[0]` (an arbitrary row in
(account, symbol) order, possibly an older expiry-frozen row unioned in)."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _row(account, symbol, captured_at):
    return (account, symbol, "MCX", -1, Decimal("100"), Decimal("90"), Decimal("1"),
            Decimal("10"), "{}", captured_at, None, None, None)


@pytest.mark.asyncio
async def test_as_of_is_newest_captured_at_not_first_row():
    older = datetime(2026, 12, 15, 18, 41, tzinfo=timezone.utc)
    newer = datetime(2026, 12, 23, 18, 26, tzinfo=timezone.utc)
    rows = [_row("AAA111", "GOLD26DECFROZEN", older), _row("ZZZ999", "GOLD27FEBFUT", newer)]
    res = MagicMock()
    res.all = MagicMock(return_value=rows)
    sess = MagicMock()
    sess.__aenter__ = AsyncMock(return_value=sess)
    sess.__aexit__ = AsyncMock(return_value=False)
    sess.execute = AsyncMock(return_value=res)
    with patch("backend.api.database.async_session", return_value=sess), patch(
        "backend.api.routes.positions._union_and_filter_expiry_frozen_rows",
        AsyncMock(side_effect=lambda r, n, *a: r),
    ):
        from backend.api.routes.positions import _positions_snapshot
        resp = await _positions_snapshot()
    assert resp is not None
    assert datetime.fromisoformat(resp.as_of) == newer
