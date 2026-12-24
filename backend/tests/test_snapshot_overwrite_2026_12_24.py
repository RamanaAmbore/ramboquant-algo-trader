"""Sprint 1 of #25, group Snapshots, overwrite gaps (GAP-09, GAP-63, GAP-64, GAP-01, GAP-12, GAP-13).

Real-SQL (in-memory SQLite) tests against the production upsert statement."""
from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from datetime import date
from unittest.mock import patch

import pytest
from sqlalchemy import text

from backend.tests.test_daily_snapshot_upsert_coalesce import db_session, _base_row  # noqa: F401

SETTLED = json.dumps({"snapshot_extras": {"settled": True}})
INITIAL = json.dumps({"snapshot_extras": {"settled": False}})


def _upsert(session):
    import backend.api.algo.daily_snapshot as ds

    @asynccontextmanager
    async def _sess():
        yield session

    async def _go(rows, **kw):
        with patch.object(ds, "async_session", _sess):
            return await ds._upsert_rows(rows, **kw)
    return _go


async def _row(session, symbol="CRUDEOIL26AUGFUT"):
    r = await session.execute(text(
        "SELECT ltp, total_pnl, day_pnl, payload_json, captured_at FROM daily_book WHERE symbol=:s"),
        {"s": symbol})
    return r.fetchone()


@pytest.mark.asyncio
async def test_gap09_unsettled_write_does_not_clear_settled_or_regress_values(db_session):
    up = _upsert(db_session)
    await up([_base_row(ltp=100.0, total_pnl=50.0, day_pnl=5.0, payload_json=SETTLED)])
    time.sleep(0.01)
    await up([_base_row(ltp=90.0, total_pnl=-20.0, day_pnl=-9.0, payload_json=INITIAL)])
    ltp, tot, day, payload, _ = await _row(db_session)
    assert float(ltp) == 100.0 and float(tot) == 50.0 and float(day) == 5.0
    assert json.loads(payload)["snapshot_extras"]["settled"] is True


@pytest.mark.asyncio
async def test_gap09_settled_write_still_replaces_unsettled(db_session):
    up = _upsert(db_session)
    await up([_base_row(ltp=100.0, total_pnl=50.0, payload_json=INITIAL)])
    time.sleep(0.01)
    await up([_base_row(ltp=101.0, total_pnl=60.0, payload_json=SETTLED)])
    ltp, tot, _d, payload, _ = await _row(db_session)
    assert float(ltp) == 101.0 and float(tot) == 60.0
    assert json.loads(payload)["snapshot_extras"]["settled"] is True


@pytest.mark.asyncio
async def test_gap09_earlier_batch_never_regresses_a_settled_row(db_session):
    from datetime import datetime, timezone
    up = _upsert(db_session)
    late = datetime(2026, 8, 14, 10, 15, tzinfo=timezone.utc)
    early = datetime(2026, 8, 14, 10, 0, tzinfo=timezone.utc)
    await up([_base_row(ltp=100.0, total_pnl=50.0, payload_json=SETTLED)], captured_at=late)
    await up([_base_row(ltp=95.0, total_pnl=10.0, payload_json=SETTLED)], captured_at=early)
    ltp, tot, _d, _p, cap = await _row(db_session)
    assert float(ltp) == 100.0 and float(tot) == 50.0
    assert str(cap).startswith("2026-08-14 10:15")


@pytest.mark.asyncio
async def test_gap64_null_ltp_write_does_not_replace_total_pnl(db_session):
    """15:30 nse:close writes MCX rows with ltp NULL (still open): total_pnl must
    stay in step with ltp, not jump to the 15:30 value."""
    up = _upsert(db_session)
    await up([_base_row(ltp=100.0, total_pnl=50.0, payload_json=INITIAL)])
    time.sleep(0.01)
    await up([_base_row(ltp=None, total_pnl=70.0, payload_json=INITIAL)])
    ltp, tot, *_ = await _row(db_session)
    assert float(ltp) == 100.0 and float(tot) == 50.0


@pytest.mark.asyncio
async def test_gap63_skipped_rows_stay_in_the_latest_batch(db_session):
    up = _upsert(db_session)
    await up([_base_row(symbol="A", ltp=10.0), _base_row(symbol="B", ltp=20.0)])
    time.sleep(0.01)
    await up([_base_row(symbol="A", ltp=11.0)])  # B skipped by the zero-payload guard
    a = await _row(db_session, "A")
    b = await _row(db_session, "B")
    assert a[4] == b[4], "every row of the account/kind batch must share captured_at"
    assert float(b[0]) == 20.0  # value preserved, only the stamp advances


@pytest.mark.asyncio
async def test_gap63_other_kinds_and_accounts_untouched(db_session):
    up = _upsert(db_session)
    await up([_base_row(symbol="H", kind="holdings"), _base_row(symbol="O", account="ZX9999")])
    before = [await _row(db_session, "H"), await _row(db_session, "O")]
    time.sleep(0.01)
    await up([_base_row(symbol="A")])
    after = [await _row(db_session, "H"), await _row(db_session, "O")]
    assert [b[4] for b in before] == [a[4] for a in after]
