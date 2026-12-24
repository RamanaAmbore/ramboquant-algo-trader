"""Sprint 4 NAV write policy (GAP-61, GAP-62, GAP-06, #25)."""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import nav as nav_mod, nav_write_policy as pol
from backend.api.helpers.post_market_markers import NAV_KEY

IST = datetime.fromisoformat("2026-12-24T20:00:00+05:30").tzinfo
D = date(2026, 12, 24)


def _session(scalar):
    s = AsyncMock()
    s.scalar = AsyncMock(return_value=scalar)
    s.execute = AsyncMock()
    s.commit = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    return s


_CLEAN = {"nav": 1.0, "cash_total": 1.0, "positions_mtm": 1.0, "holdings_mtm": 1.0,
          "accounts": ["A"], "errors": [], "understated": [], "by_account": {}}
_UNDER = {**_CLEAN, "errors": ["UNDERSTATED: funds"], "understated": ["UNDERSTATED: funds"]}


def test_tag_and_classification():
    assert pol.tag_note(None, "interim") == "[INTERIM]"
    assert pol.tag_note("errors: x", "interim") == "errors: x [INTERIM]"
    assert pol.tag_note("errors: x", "final") == "errors: x"
    assert pol.is_replaceable("a [INTERIM]") and pol.is_replaceable("errors: ESTIMATED: h")
    assert pol.is_replaceable("x UNDERSTATED y") and pol.is_replaceable("carry-forward of")
    assert not pol.is_replaceable(None) and not pol.is_replaceable("")
    assert pol.is_estimated("errors: ESTIMATED: h") and not pol.is_estimated(None)


def test_protected_final_matrix():
    assert pol.protected_final(True, "", True)          # clean final, marker set
    assert not pol.protected_final(False, "", True)     # marker unset
    assert not pol.protected_final(True, "", False)     # no row yet
    assert not pol.protected_final(True, "x [INTERIM]", True)
    assert not pol.protected_final(True, "UNDERSTATED", True)


@pytest.mark.asyncio
async def test_gate_final_and_unmarked_never_touch_db():
    with patch("backend.api.helpers.post_market_markers.marker_is", return_value=True), \
         patch("backend.api.database.async_session", side_effect=AssertionError("db")):
        assert await pol.gate_write(D, "final") is None
    with patch("backend.api.helpers.post_market_markers.marker_is", return_value=False), \
         patch("backend.api.database.async_session", side_effect=AssertionError("db")):
        assert await pol.gate_write(D, "interim") is None


@pytest.mark.asyncio
async def test_gate_refuses_interim_over_clean_final_but_not_over_interim():
    with patch("backend.api.helpers.post_market_markers.marker_is", return_value=True), \
         patch("backend.api.database.async_session", return_value=_session("")):
        res = await pol.gate_write(D, "interim")
    assert res == {"skipped_write": True, "protected_final": True}
    with patch("backend.api.helpers.post_market_markers.marker_is", return_value=True), \
         patch("backend.api.database.async_session", return_value=_session("x [INTERIM]")):
        assert await pol.gate_write(D, "interim") is None
    with patch("backend.api.helpers.post_market_markers.marker_is", return_value=True), \
         patch("backend.api.database.async_session", return_value=_session(None)):
        assert await pol.gate_write(D, "interim") is None  # no row yet


@pytest.mark.asyncio
async def test_write_nav_snapshot_interim_is_refused_over_final_and_final_is_not():
    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=dict(_CLEAN))), \
         patch("backend.api.helpers.post_market_markers.marker_is", return_value=True), \
         patch("backend.api.database.async_session", return_value=_session("")):
        res = await nav_mod.write_nav_snapshot(target_date=D)
    assert res["skipped_write"] and res["protected_final"]
    sess = _session("")
    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=dict(_CLEAN))), \
         patch("backend.api.helpers.post_market_markers.marker_is", return_value=True), \
         patch("backend.api.database.async_session", return_value=sess):
        res = await nav_mod.write_nav_snapshot(target_date=D, kind="final")
    assert not res.get("skipped_write")
    assert "[INTERIM]" not in (sess.execute.await_args.args[0].compile().params["note"] or "")


@pytest.mark.asyncio
async def test_interim_write_is_tagged():
    sess = _session(None)
    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=dict(_CLEAN))), \
         patch("backend.api.helpers.post_market_markers.marker_is", return_value=False), \
         patch("backend.api.database.async_session", return_value=sess):
        await nav_mod.write_nav_snapshot(target_date=D)
    assert "[INTERIM]" in sess.execute.await_args.args[0].compile().params["note"]


@pytest.mark.asyncio
async def test_gap62_forced_write_replaces_interim_but_not_a_final_row():
    sess = _session("x [INTERIM]")
    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=dict(_UNDER))), \
         patch("backend.api.algo.nav_phases._nav_target_is_trading_day", return_value=True), \
         patch("backend.api.database.async_session", return_value=sess):
        res = await nav_mod.write_nav_snapshot(target_date=D, force=True, kind="final")
    assert not res.get("skipped_write")
    sess.execute.assert_awaited()
    sess2 = _session("")
    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=dict(_UNDER))), \
         patch("backend.api.algo.nav_phases._nav_target_is_trading_day", return_value=True), \
         patch("backend.api.database.async_session", return_value=sess2):
        res = await nav_mod.write_nav_snapshot(target_date=D, force=True, kind="final")
    assert res["skipped_write"]
    sess2.execute.assert_not_called()


def test_gap06_baseline_staleness():
    now = datetime.fromisoformat("2026-12-24T20:00:00+05:30")
    always = lambda d: True
    assert pol.baseline_staleness("2026-12-24T10:20:00+00:00", now, always) is None   # 15:50 IST today
    assert pol.baseline_staleness("2026-12-22T10:20:00+00:00", now, always) == date(2026, 12, 22)
    assert pol.baseline_staleness("", now, always) is None
    assert pol.baseline_staleness("garbage", now, always) is None
    # today is a holiday: the last trading session is the 23rd, so a 23rd batch is fresh
    hol = lambda d: d != date(2026, 12, 24)
    assert pol.baseline_staleness("2026-12-23T10:20:00+00:00", now, hol) is None
    assert pol.baseline_staleness("2026-12-22T10:20:00+00:00", now, hol) == date(2026, 12, 22)


def test_gap06_error_is_estimated_not_understated():
    now = datetime.fromisoformat("2026-12-24T20:00:00+05:30")
    with patch("backend.api.helpers.exchange_clock.is_trading_day_today", return_value=True):
        msg = pol.stale_baseline_error("holdings", "2026-12-22T10:20:00+00:00", now)
        assert msg.startswith("ESTIMATED:") and "UNDERSTATED" not in msg
        assert pol.stale_baseline_error("holdings", "2026-12-24T10:20:00+00:00", now) is None


@pytest.mark.asyncio
async def test_gap06_holdings_stale_batch_is_flagged_but_still_counted():
    snap = SimpleNamespace(rows=[SimpleNamespace(cur_val=100.0, account="A")],
                           as_of="2026-12-20T10:20:00+00:00")
    errors: list[str] = []
    with patch("backend.api.routes.holdings._holdings_snapshot", new=AsyncMock(return_value=snap)), \
         patch("backend.api.algo.nav_write_policy.baseline_staleness", return_value=date(2026, 12, 18)):
        total = await nav_mod._fetch_holdings_from_snapshot([], errors)
    assert total == 100.0
    assert len(errors) == 1 and errors[0].startswith("ESTIMATED:")


def test_row_flag_from_note():
    from backend.api.routes.nav import _to_row
    r = SimpleNamespace(as_of_date=D, nav=1, cash_total=1, positions_mtm=1, holdings_mtm=1,
                        accounts_snapshot=[], note="errors: ESTIMATED: h")
    assert _to_row(r).price_estimated is True
    r.note = None
    assert _to_row(r).price_estimated is False
