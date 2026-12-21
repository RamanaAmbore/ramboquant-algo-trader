"""Non-trading-day understated NAV carry-forward (2026-12-21) + repair-script
selection logic. Root cause: 16:00 weekend fallback + 10-min force grace wrote
a cash=0 UNDERSTATED row for Sat/Sun when no funds snapshot was cached."""
from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo import nav as nav_mod, nav_phases as phases

SAT, SUN, FRI = date(2026, 12, 19), date(2026, 12, 20), date(2026, 12, 18)

_UNDER = {
    "nav": 13538046.0, "cash_total": 0.0, "positions_mtm": -549152.0,
    "holdings_mtm": 16527756.0, "accounts": ["ZG0790"],
    "errors": ["UNDERSTATED: funds: no cached snapshot available"],
    "understated": ["UNDERSTATED: funds: no cached snapshot available"],
    "by_account": {},
}


def _session(scalars):
    s = AsyncMock()
    s.scalar = AsyncMock(side_effect=list(scalars))
    s.execute = AsyncMock()
    s.commit = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    return s


def _good_row():
    return SimpleNamespace(
        as_of_date=FRI, nav=19927091, cash_total=8292472, positions_mtm=1,
        holdings_mtm=2, accounts_snapshot=["ZG0790"], note=None)


def test_trading_day_helper_fails_open_and_reads_calendar():
    # empty schedule cache -> fail open (existing policy untouched)
    with patch("backend.api.helpers.exchange_clock._CACHE", []):
        assert phases._nav_target_is_trading_day(SAT) is True
    with patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=False):
        assert phases._nav_target_is_trading_day(SAT) is False


@pytest.mark.asyncio
async def test_weekend_understated_carries_forward_not_forced_write():
    sess = _session([None, _good_row()])
    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=dict(_UNDER))), \
         patch("backend.api.algo.nav_phases._nav_target_is_trading_day", return_value=False), \
         patch("backend.api.database.async_session", return_value=sess):
        res = await nav_mod.write_nav_snapshot(target_date=SAT, force=True)
    assert res["carried_forward"] is True and not res.get("skipped_write")
    assert res["nav"] == 19927091.0 and res["cash_total"] == 8292472.0
    sess.execute.assert_awaited_once()
    stmt = sess.execute.await_args.args[0]
    params = stmt.compile().params
    assert params["cash_total"] == 8292472 and params["nav"] == 19927091
    assert "carry-forward of 2026-12-18" in params["note"]
    assert not params["note"].startswith("errors:")
    sess.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_weekend_existing_row_is_never_touched():
    existing = _good_row()
    sess = _session([existing])
    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=dict(_UNDER))), \
         patch("backend.api.algo.nav_phases._nav_target_is_trading_day", return_value=False), \
         patch("backend.api.database.async_session", return_value=sess):
        res = await nav_mod.write_nav_snapshot(target_date=SAT)
    assert res["carried_forward"] is True
    sess.execute.assert_not_called()
    sess.commit.assert_not_called()


@pytest.mark.asyncio
async def test_weekend_without_good_prior_row_falls_back_to_old_policy():
    sess = _session([None, None])
    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=dict(_UNDER))), \
         patch("backend.api.algo.nav_phases._nav_target_is_trading_day", return_value=False), \
         patch("backend.api.database.async_session", return_value=sess):
        res = await nav_mod.write_nav_snapshot(target_date=SAT)  # unforced
    assert res["skipped_write"] is True


@pytest.mark.asyncio
async def test_trading_day_understated_policy_unchanged():
    sess = _session([])
    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=dict(_UNDER))), \
         patch("backend.api.algo.nav_phases._nav_target_is_trading_day", return_value=True), \
         patch("backend.api.database.async_session", return_value=sess):
        res = await nav_mod.write_nav_snapshot(target_date=FRI)
    assert res["skipped_write"] is True
    sess.execute.assert_not_called()


# ---- repair script selection logic ---------------------------------------
_spec = importlib.util.spec_from_file_location(
    "repair_nav", Path(__file__).resolve().parents[2] / "scripts" / "repair_nav_daily_weekend_2026_12_21.py")
repair = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(repair)


def _r(d, cash, note=None, nav=100.0):
    return dict(as_of_date=d, nav=nav, cash_total=cash, positions_mtm=0.0,
                holdings_mtm=0.0, accounts_snapshot=[], note=note)


def test_repair_selects_only_bad_nontrading_rows_and_chains():
    bad = "errors: UNDERSTATED: funds: no cached snapshot ava..."
    rows = [
        _r(date(2026, 12, 17), 5.0, nav=90.0),
        _r(FRI, 8.0, nav=200.0),
        _r(SAT, 0.0, bad, nav=1.0), _r(SUN, 0.0, bad, nav=1.0),
        _r(date(2026, 12, 21), 7.0, nav=210.0),
        _r(date(2026, 12, 22), 0.0, bad, nav=1.0),           # Tuesday: trading day
        _r(date(2026, 12, 15), 0.0, "manual note"),           # not matching
    ]
    plan = repair.plan_repairs(rows, repair.weekend_or_listed(set()))
    assert [e["target"]["as_of_date"] for e in plan] == [SAT, SUN, date(2026, 12, 22)]
    assert plan[0]["source"]["as_of_date"] == FRI and plan[0]["source"]["nav"] == 200.0
    assert plan[1]["source"]["nav"] == 200.0  # chains via repaired Saturday
    assert plan[2]["source"] is None and "trading day" in plan[2]["skip"]
    assert "carry-forward of 2026-12-18" in repair.carry_note(plan[0]["source"], bad)
    # idempotent: a repaired note no longer matches
    assert not repair.is_bad_note(repair.carry_note(plan[0]["source"], bad))


def test_repair_skips_when_no_good_source_and_listed_holiday():
    bad = "errors: UNDERSTATED: x"
    hol = date(2026, 11, 9)
    plan = repair.plan_repairs([_r(hol, 0.0, bad)], repair.weekend_or_listed({hol}))
    assert plan[0]["source"] is None and "no good" in plan[0]["skip"]
    tainted = [_r(FRI, 0.0, "errors: a | UNDERSTATED: b"), _r(SAT, 0.0, bad)]
    assert repair.plan_repairs(tainted, repair.weekend_or_listed(set()))[0]["source"] is None
