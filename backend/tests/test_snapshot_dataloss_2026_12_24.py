"""Sprint 1 of #25, group Snapshots, data-loss gaps (GAP-04, GAP-72, GAP-44, GAP-03)."""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from unittest.mock import AsyncMock, patch

import backend.api.algo.daily_snapshot as ds

ACC = "ZX0001"
D = date(2026, 12, 23)
NOW = datetime(2026, 12, 23, 15, 45)


def _run(raw, market_open=True):
    with patch.object(ds, "_delete_orphan_positions", new=AsyncMock(return_value=3)) as p1, \
         patch.object(ds, "_delete_prior_orphan_positions", new=AsyncMock(return_value=0)) as p2, \
         patch.object(ds, "_write_confirmed_empty_marker", new=AsyncMock()):
        asyncio.run(ds._prune_and_mark_positions(ACC, D, raw, [], market_open, NOW))
    return p1, p2


def test_gap04_ambiguous_reply_never_prunes():
    """None/{}/no-net reply is coerced to [] by the fetch; prune must not run on it."""
    p1, p2 = _run({"positions": [], "positions_confirmed": False})
    p1.assert_not_awaited()
    p2.assert_not_awaited()


def test_gap04_confirmed_empty_still_prunes():
    p1, p2 = _run({"positions": [], "positions_confirmed": True})
    p1.assert_awaited_once()
    p2.assert_awaited_once()


# ── GAP-72: late lifecycle close replay must not prune ─────────────────────

def _drive_close(replay: bool, event="close"):
    from backend.api.algo import market_lifecycle_handlers as mlh
    from backend.api.algo.market_lifecycle import market_lifecycle as lc
    lc._reset_for_test()
    if replay:
        lc._replay_close.add("nse")
    snap = AsyncMock(return_value={"accounts": [ACC], "errors": []})
    spark = AsyncMock(return_value={"symbols": 0})
    with patch("backend.api.algo.daily_snapshot.snapshot_daily_book", snap), \
         patch("backend.api.algo.daily_snapshot.snapshot_sparkline", spark):
        asyncio.run(mlh._snapshot_close("nse", event))
    lc._reset_for_test()
    return snap


def test_gap72_replay_close_passes_market_open_false():
    snap = _drive_close(replay=True)
    assert snap.call_args.kwargs["market_open"] is False


def test_gap72_live_close_keeps_market_open_true():
    snap = _drive_close(replay=False)
    assert snap.call_args.kwargs["market_open"] is True


def test_gap72_hydrate_marks_open_pending_as_replay():
    from backend.api.algo.market_lifecycle import MarketLifecycle
    lc = MarketLifecycle()
    assert lc.is_replay_close("NSE") is False
    lc._replay_close.add("nse")
    assert lc.is_replay_close("NSE") is True


# ── GAP-44: empty own_groups must not wipe the Dhan derived rows ───────────
import pytest
from backend.tests.test_dhan_derived_pnl import (  # noqa: E402,F401  (fixtures)
    derived_engine, derived_session_factory, _insert_pnl_derived, _DH6847_MASKED,
)


@pytest.mark.asyncio
async def test_gap44_empty_groups_keep_existing_derived_rows(derived_session_factory):
    from sqlalchemy import text as _t
    from backend.api.algo import pnl_history as m
    async with derived_session_factory() as session:
        await _insert_pnl_derived(session)
        await session.commit()
    async with derived_session_factory() as session:
        n = await m.write_dhan_derived_pnl_rows(session, _DH6847_MASKED, [])
    assert n == 0
    async with derived_session_factory() as session:
        rows = (await session.execute(_t("SELECT account FROM broker_pnl_history"))).all()
    assert [r[0] for r in rows] == [_DH6847_MASKED]


# ── GAP-03: a failed close snapshot is never success, never "done" ─────────
import logging
from unittest.mock import MagicMock


def test_gap03_fetch_failures_are_surfaced_not_swallowed():
    from backend.api.algo.daily_snapshot_fetch import _fetch_account_data
    broker = MagicMock()
    broker.holdings.side_effect = RuntimeError("conn down")
    broker.positions.side_effect = RuntimeError("conn down")
    out = _fetch_account_data(broker, ACC, D)
    assert len(out["fetch_errors"]) == 2
    assert out["positions_confirmed"] is False


def test_gap03_clean_fetch_has_no_errors():
    from backend.api.algo.daily_snapshot_fetch import _fetch_account_data
    broker = MagicMock()
    broker.holdings.return_value = []
    broker.positions.return_value = {"net": []}
    assert _fetch_account_data(broker, ACC, D)["fetch_errors"] == []


def test_gap03_snapshot_daily_book_reports_fetch_errors():
    raw = {"holdings": [], "positions": None, "trades": [], "funds": [],
           "positions_confirmed": False,
           "fetch_errors": [f"[{ACC}] positions fetch failed: boom"]}
    loop = MagicMock()

    async def _run_in_exec(*a, **k):
        return raw
    loop.run_in_executor = lambda *a, **k: _run_in_exec()
    broker = MagicMock()
    broker.account = ACC
    conns = MagicMock()
    conns.conn = {ACC: MagicMock()}
    with patch.object(ds, "_get_connections", return_value=conns), \
         patch("backend.brokers.registry.all_brokers", return_value=[broker]), \
         patch("asyncio.get_running_loop", return_value=loop), \
         patch.object(ds, "_upsert_rows", new=AsyncMock(return_value=0)):
        res = asyncio.run(ds.snapshot_daily_book(target_date=D))
    assert any("positions fetch failed" in e for e in res["errors"])


def _fire(result=None, exc=None):
    from backend.api.background_tasks import session_cycle as sc
    from backend.api.algo import snapshot_failure_alert as sfa
    sfa._attempts.clear()
    snap = AsyncMock(return_value=result, side_effect=exc)
    alerts = []
    with patch("backend.api.algo.daily_snapshot.snapshot_daily_book", snap), \
         patch.object(sfa, "emit_snapshot_failure_alert",
                      side_effect=lambda *a, **k: alerts.append((a, k))):
        outs = [asyncio.run(sc._snapshot_fire("nse-close")) for _ in range(3)]
    return outs, alerts


def test_gap03_per_account_errors_retry_then_give_up_with_alerts():
    res = {"accounts": [], "holdings_rows": 0, "positions_rows": 0,
           "trades_rows": 0, "errors": ["x"]}
    outs, alerts = _fire(result=res)
    assert outs == [False, False, True]          # bounded retry, then stop
    assert [k["final"] for _, k in alerts] == [False, False, True]


def test_gap03_raised_exception_is_not_marked_done_first_time():
    outs, alerts = _fire(exc=RuntimeError("db down"))
    assert outs[0] is False and outs[-1] is True
    assert len(alerts) == 3


def test_gap03_alert_record_is_tagged(caplog):
    from backend.api.algo import snapshot_failure_alert as sfa
    seen = []
    with patch.object(sfa.logger, "critical",
                      side_effect=lambda *a, **k: seen.append(k)):
        sfa.emit_snapshot_failure_alert("nse-close", ["[ZX0001] boom"], final=False)
    extra = seen[0]["extra"]
    assert extra["alert_event"] == "close_snapshot_failed"
    assert "alert" in extra["tags"]


def test_gap03_lifecycle_handler_alerts_on_errors():
    from backend.api.algo import market_lifecycle_handlers as mlh
    snap = AsyncMock(return_value={"accounts": [], "errors": ["bad"]})
    spark = AsyncMock(return_value={"symbols": 0})
    with patch("backend.api.algo.daily_snapshot.snapshot_daily_book", snap), \
         patch("backend.api.algo.daily_snapshot.snapshot_sparkline", spark), \
         patch("backend.api.algo.snapshot_failure_alert.report_failure") as rf:
        asyncio.run(mlh._snapshot_close("nse", "close"))
    rf.assert_called_once()
