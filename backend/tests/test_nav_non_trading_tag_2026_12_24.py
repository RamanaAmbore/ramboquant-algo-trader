"""GAP-32 (#25): weekend/holiday NAV rows are kept but tagged as carry-forward
so they never read as a real close (note column, no schema change)."""
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import nav as nav_mod
from backend.api.algo.nav_note_tags import NON_TRADING_TAG, tag_non_trading_note

SAT, MON = date(2026, 12, 19), date(2026, 12, 21)
CLEAN = {"nav": 100.0, "cash_total": 60.0, "positions_mtm": 10.0, "holdings_mtm": 30.0,
         "accounts": ["A1"], "errors": [], "understated": [], "by_account": {}}


def test_tag_only_on_non_trading_day():
    with patch("backend.api.algo.nav_phases._nav_target_is_trading_day", return_value=False):
        assert tag_non_trading_note(SAT, None) == NON_TRADING_TAG
        assert tag_non_trading_note(SAT, "errors: x").startswith(NON_TRADING_TAG)
        # already a carry-forward note: unchanged (idempotent)
        n = "carry-forward of 2026-12-18 NAV (non-trading day; ...)"
        assert tag_non_trading_note(SAT, n) == n
    with patch("backend.api.algo.nav_phases._nav_target_is_trading_day", return_value=True):
        assert tag_non_trading_note(MON, None) is None


def test_tag_never_trips_the_understated_source_filter():
    assert "UNDERSTATED" not in NON_TRADING_TAG


@pytest.mark.parametrize("trading,expect_tag", [(False, True), (True, False)])
@pytest.mark.asyncio
async def test_clean_write_note(trading, expect_tag):
    sess = AsyncMock()
    sess.execute = AsyncMock()
    sess.commit = AsyncMock()
    sess.__aenter__ = AsyncMock(return_value=sess)
    sess.__aexit__ = AsyncMock(return_value=False)
    with patch.object(nav_mod, "compute_firm_nav", new=AsyncMock(return_value=dict(CLEAN))), \
         patch("backend.api.algo.nav_phases._nav_target_is_trading_day", return_value=trading), \
         patch("backend.api.database.async_session", return_value=sess):
        await nav_mod.write_nav_snapshot(target_date=SAT, kind="final")
    note = sess.execute.await_args.args[0].compile().params["note"]
    assert (note == NON_TRADING_TAG) if expect_tag else note is None
