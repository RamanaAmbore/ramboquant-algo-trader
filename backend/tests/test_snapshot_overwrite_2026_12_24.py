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


# ── GAP-01 / GAP-12: a late replay never rewrites a final (settled) EOD row ─
from datetime import datetime as _dt
from unittest.mock import AsyncMock, MagicMock

SD = date(2026, 8, 14)


@pytest.mark.asyncio
async def test_settled_gates_reads_real_rows_by_exchange(db_session):
    from backend.api.algo import snapshot_replay_guard as g
    up = _upsert(db_session)
    await up([_base_row(date=SD, symbol="NIFTY26AUGFUT", exchange="NFO", payload_json=SETTLED),
              _base_row(date=SD, symbol="CRUDEOIL26AUGFUT", exchange="MCX", payload_json=INITIAL)])

    @asynccontextmanager
    async def _sess():
        yield db_session
    with patch.object(g, "async_session", _sess):
        assert await g.settled_gates(SD) == {"NON-MCX"}
        assert await g.settled_gates(date(2026, 8, 13)) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp, pending", [("10:15", True), ("10:30", False)])  # 15:45 / 16:00 IST
async def test_fo_final_pending_reads_real_rows(db_session, stamp, pending):
    from sqlalchemy import text
    from backend.api.algo import snapshot_replay_guard as g
    await _upsert(db_session)([_base_row(date=SD, symbol="NIFTY26AUGFUT", exchange="NFO",
                                         payload_json=SETTLED)])
    await db_session.execute(text("UPDATE daily_book SET captured_at = :c"),
                             {"c": _dt.fromisoformat(f"{SD}T{stamp}:00+00:00")})

    @asynccontextmanager
    async def _sess():
        yield db_session
    with patch.object(g, "async_session", _sess), \
         patch.object(g, "close_time_for_exchange", return_value=(15, 45)):
        assert await g.fo_final_pending(SD) is pending
        assert await g.fo_final_pending(date(2026, 8, 13)) is False


@pytest.mark.asyncio
async def test_settled_gates_fails_open_on_db_error():
    from backend.api.algo import snapshot_replay_guard as g

    def _boom():
        raise RuntimeError("db down")
    with patch.object(g, "async_session", _boom):
        assert await g.settled_gates(SD) == set()


def _handler_run(replay, gates):
    from backend.api.algo import market_lifecycle_handlers as mlh
    from backend.api.algo.market_lifecycle import market_lifecycle as lc
    lc._reset_for_test()
    if replay:
        lc._replay_close.add("nse")
    snap = AsyncMock(return_value={"accounts": [], "errors": []})
    nav = AsyncMock(return_value={"nav": 1})
    mov = AsyncMock(return_value=0)

    async def _go():
        await mlh._snapshot_close("nse", "close")
        await mlh._snapshot_nav("nse", "close")
        await mlh._snapshot_movers("nse", "close")
    with patch("backend.api.algo.daily_snapshot.snapshot_daily_book", snap), \
         patch("backend.api.algo.daily_snapshot.snapshot_sparkline", AsyncMock(return_value={})), \
         patch("backend.api.algo.nav.write_nav_snapshot", nav), \
         patch("backend.api.routes.watchlist._force_movers_snapshot", mov), \
         patch("backend.api.algo.snapshot_replay_guard.settled_gates",
               AsyncMock(return_value=gates)):
        import asyncio
        asyncio.run(_go())
    lc._reset_for_test()
    return snap, nav, mov


def test_gap01_replay_with_settled_row_skips_snapshot_nav_and_movers():
    snap, nav, mov = _handler_run(replay=True, gates={"NON-MCX"})
    snap.assert_not_awaited()
    nav.assert_not_awaited()
    mov.assert_not_awaited()


def test_gap01_replay_without_settled_row_runs_and_nav_gets_session_date():
    snap, nav, _ = _handler_run(replay=True, gates=set())
    snap.assert_awaited_once()
    assert nav.call_args.kwargs["target_date"] is not None


def test_gap01_live_close_is_unaffected():
    snap, nav, mov = _handler_run(replay=False, gates={"NON-MCX"})
    snap.assert_awaited_once()
    assert nav.call_args.kwargs["target_date"] is None
    mov.assert_awaited_once()


def _startup(settled, sentinels=None):
    import asyncio
    from zoneinfo import ZoneInfo
    from backend.api.background_tasks import session_cycle as sc
    now = _dt(2026, 8, 14, 7, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    fire = AsyncMock(return_value=True)
    saved = dict(sc._snapshot_fired_today)
    sc._snapshot_fired_today.clear()
    sc._snapshot_fired_today.update(sentinels or {})
    try:
        with patch.object(sc, "is_trading_day_today", return_value=True), \
             patch.object(sc.exchange_clock, "is_exchange_open", return_value=False), \
             patch("backend.api.background_tasks.startup_snapshot_guard.schedule_cold",
                   AsyncMock(return_value=False)), \
             patch.object(sc, "_snapshot_fire", fire), \
             patch("backend.api.algo.snapshot_replay_guard.settled_gates",
                   AsyncMock(return_value=settled)):
            asyncio.run(sc._ds_startup_snapshot(now))
    finally:
        sc._snapshot_fired_today.clear()
        sc._snapshot_fired_today.update(saved)
    return fire


def test_gap12_startup_snapshot_skipped_when_both_gates_settled():
    _startup({"NON-MCX", "MCX"}).assert_not_awaited()


def test_gap12_startup_snapshot_still_heals_a_missing_gate():
    _startup({"NON-MCX"}).assert_awaited_once()
