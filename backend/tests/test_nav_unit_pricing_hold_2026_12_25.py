"""GAP-62 (forced write replaces only [INTERIM], keeps ESTIMATED tag) and
GAP-06 (unit pricing holds at the last final NAV row), #25 Sprint 5."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.algo.nav_unit_pricing import (
    is_final_note, pick_final_nav, resolve_unit_firm_nav,
)

_SNAP = {
    "nav": 5000.0, "cash_total": 5000.0, "positions_mtm": 0.0, "holdings_mtm": 0.0,
    "accounts": ["AC1"], "errors": ["UNDERSTATED: margins: AC1 fetch failed"],
    "understated": ["UNDERSTATED: margins: AC1 fetch failed"], "by_account": {},
}


def _session(existing_note):
    s = AsyncMock()
    s.execute = AsyncMock(return_value=MagicMock())
    s.scalar = AsyncMock(return_value=existing_note)
    s.commit = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    return s


async def _forced(existing_note):
    from backend.api.algo.nav import write_nav_snapshot
    s = _session(existing_note)
    with patch("backend.api.algo.nav.compute_firm_nav", new=AsyncMock(return_value=_SNAP)), \
         patch("backend.api.database.async_session", return_value=s):
        r = await write_nav_snapshot(target_date=date(2026, 12, 22), force=True, kind="final")
    return r, s


@pytest.mark.asyncio
async def test_forced_write_replaces_interim_row_and_tags_estimated():
    r, s = await _forced("x [INTERIM]")
    assert "skipped_write" not in r
    note = s.execute.call_args[0][0].compile().params["note"]
    assert "ESTIMATED:" in note and "FORCED" in note


@pytest.mark.asyncio
@pytest.mark.parametrize("note", ["", "errors: x", "ESTIMATED: stale batch", "UNDERSTATED leg"])
async def test_forced_write_never_replaces_non_interim_row(note):
    r, s = await _forced(note)
    assert r["skipped_write"] is True
    s.commit.assert_not_awaited()


def test_final_note_classification():
    assert is_final_note(None) and is_final_note("errors: x")
    assert not is_final_note("a [INTERIM]") and not is_final_note("ESTIMATED: b")


def test_pick_final_nav_skips_interim_and_estimated():
    rows = [SimpleNamespace(nav=3.0, note="[INTERIM]"),
            SimpleNamespace(nav=2.0, note="ESTIMATED: s"),
            SimpleNamespace(nav=1.0, note=None)]
    assert pick_final_nav(rows) == 1.0
    assert pick_final_nav(rows[:2]) is None


@pytest.mark.asyncio
async def test_unit_nav_live_when_clean():
    with patch("backend.api.algo.nav.compute_firm_nav",
               new=AsyncMock(return_value={"nav": 10.0, "errors": []})):
        assert await resolve_unit_firm_nav([SimpleNamespace(nav=1.0, note=None)]) == 10.0


@pytest.mark.asyncio
async def test_unit_nav_holds_last_final_when_live_estimated():
    rows = [SimpleNamespace(nav=9.0, note="x [INTERIM]"), SimpleNamespace(nav=7.0, note=None)]
    with patch("backend.api.algo.nav.compute_firm_nav",
               new=AsyncMock(return_value={"nav": 10.0, "errors": ["ESTIMATED: stale"]})):
        assert await resolve_unit_firm_nav(rows) == 7.0


@pytest.mark.asyncio
async def test_unit_nav_holds_on_compute_failure_and_widens_lookback():
    rows = [SimpleNamespace(nav=9.0, note="[INTERIM]")]
    older = [SimpleNamespace(nav=9.0, note="[INTERIM]"), SimpleNamespace(nav=6.0, note="")]
    sess = AsyncMock()
    res = MagicMock(); res.scalars.return_value.all.return_value = older
    sess.execute = AsyncMock(return_value=res)
    sess.__aenter__ = AsyncMock(return_value=sess); sess.__aexit__ = AsyncMock(return_value=False)
    with patch("backend.api.algo.nav.compute_firm_nav", new=AsyncMock(side_effect=RuntimeError)), \
         patch("backend.api.database.async_session", return_value=sess):
        assert await resolve_unit_firm_nav(rows) == 6.0


@pytest.mark.asyncio
async def test_route_helpers_delegate():
    from backend.api.routes import investor, nav
    rows = [SimpleNamespace(nav=4.0, note=None)]
    with patch("backend.api.algo.nav_unit_pricing.resolve_unit_firm_nav",
               new=AsyncMock(return_value=4.0)) as m:
        assert await nav._resolve_live_firm_nav(rows) == 4.0
        assert await investor._live_firm_nav_with_fallback(rows) == 4.0
    assert m.await_count == 2
