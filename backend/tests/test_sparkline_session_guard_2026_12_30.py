"""#187: a sparkline series ends at the symbol's own newest completed session: with the
stored session price when the daily bars stop earlier, else it is not written."""
from __future__ import annotations

import json
from datetime import date
from unittest.mock import AsyncMock

import pytest

from backend.api.algo import daily_snapshot as ds
from backend.tests.price_snapshot_world import FRI, SAT, THU, at, world  # noqa: F401

pytestmark = pytest.mark.asyncio


async def test_a_series_ending_before_its_session_is_not_written(world, monkeypatch):
    from backend.api.algo import symbol_resolver
    from backend.api.persistence import ohlcv_store
    ends = {"FRESH": FRI, "STALE": THU, "GOLDFUT": THU}

    async def bars(sym, exch, **kw):
        return [{"date": ends[sym], "close": 10.0}]
    world.now = at(FRI, 16)               # NSE's session is Friday; MCX's is still Thursday
    written: list = []

    async def upsert(rows):
        written.extend(rows)
        return len(rows)
    from backend.api.persistence import price_snapshot_store as store
    await store.write({("NSE", "STORED"): 12.0}, FRI, settled=True)
    ends["STORED"] = THU
    monkeypatch.setattr(ds, "timestamp_indian", lambda: world.now)
    monkeypatch.setattr(ds, "_sparkline_universe_symbols", AsyncMock(
        return_value=[("FRESH", "NSE"), ("STALE", "NSE"), ("STORED", "NSE"), ("GOLDFUT", "MCX")]))
    monkeypatch.setattr(symbol_resolver, "resolve_virtual_roots",
                        AsyncMock(side_effect=lambda u: u))
    monkeypatch.setattr(ohlcv_store, "get_or_fetch_daily", bars)
    monkeypatch.setattr(ds, "_upsert_rows", upsert)

    await ds.snapshot_sparkline(settled=True)
    by_symbol = {r["symbol"]: r for r in written}
    assert sorted(by_symbol) == ["FRESH", "GOLDFUT", "STORED"]
    assert by_symbol["STORED"]["ltp"] == 12.0
    assert json.loads(by_symbol["STORED"]["payload_json"])["points"][-1]["t"] == str(FRI)

    written.clear()
    world.now = at(SAT, 1)                # after MCX closed: Thursday's bar is now old
    await ds.snapshot_sparkline(settled=True, target_date=date(2026, 12, 18))
    assert sorted(r["symbol"] for r in written) == ["FRESH", "STORED"]
