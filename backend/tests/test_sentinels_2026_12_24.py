"""Sprint 4 restart sentinels (GAP-65, GAP-11, GAP-76, #25)."""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.background_tasks import session_cycle as sc
from backend.api.background_tasks.snapshot_sentinels import sentinel_conditions

IST = timezone(timedelta(hours=5, minutes=30))


def _ist(y, m, d, hh, mm, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=IST)


# ---- GAP-65: the probe stamps the SESSION date and dedups on it ----------

@pytest.mark.asyncio
async def test_gap65_post_midnight_mcx_probe_stamps_session_date_once():
    sess = SimpleNamespace(gate="MCX", session_name="close")
    fire = AsyncMock(return_value=True)
    sc._snapshot_fired_today.update({"NON-MCX": None, "MCX": None})
    for ts in (_ist(2026, 11, 21, 0, 10), _ist(2026, 11, 21, 0, 10, 30)):
        with patch.object(sc, "timestamp_indian", return_value=ts), \
             patch.object(sc.exchange_clock, "sessions_with_snapshot_time_now", return_value=[sess]), \
             patch.object(sc, "trigger_close_snapshot", new=fire):
            await sc._snapshot_probe_nse_mcx()
    assert fire.await_count == 1                       # 00:10:30 is deduped, not re-fired
    assert sc._snapshot_fired_today["MCX"] == date(2026, 11, 20)  # session D, not D+1
    # the 08:00 prev-close guard asks about D+1 and must NOT see the MCX sentinel
    with patch("backend.api.database.async_session", side_effect=RuntimeError("no db")):
        assert await sc._pcf_eod_already_fired_today(date(2026, 11, 21)) is False
    sc._snapshot_fired_today.update({"NON-MCX": None, "MCX": None})


# ---- GAP-11 / GAP-76: the sentinel conditions, run on SQLite -------------

def _count(cond, params, rows):
    db = sqlite3.connect(":memory:")
    db.execute("create table daily_book (kind text, exchange text, ltp real, captured_at text)")
    db.executemany("insert into daily_book values (?,?,?,?)", rows)
    p = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in params.items()}
    return db.execute(f"select count(*) from daily_book where {cond}", p).fetchone()[0]


_NSE_B = _ist(2026, 12, 24, 15, 30)
_MCX_B = _ist(2026, 12, 24, 23, 30)


def _conds(nse=_NSE_B, mcx=_MCX_B):
    return sentinel_conditions(mcx, nse, "s", "e")


def _row(kind, exch, ltp, at):
    return (kind, exch, ltp, at.isoformat())


def test_gap11_midsession_holdings_row_does_not_satisfy_non_mcx():
    non, _, p = _conds()
    mid = _row("holdings", None, 100.0, _ist(2026, 12, 24, 11, 0))
    post = _row("holdings", None, 100.0, _ist(2026, 12, 24, 15, 50))
    assert _count(non, p, [mid]) == 0
    assert _count(non, p, [mid, post]) == 1
    nse_pos = _row("positions", "NFO", 5.0, _ist(2026, 12, 24, 15, 45))
    assert _count(non, p, [nse_pos]) == 1


def test_gap11_unknown_nse_boundary_keeps_broad_condition():
    non, _, p = sentinel_conditions(_MCX_B, None, "s", "e")
    assert _count(non, p, [_row("holdings", None, 1.0, _ist(2026, 12, 24, 11, 0))]) == 1


def test_gap76_no_mcx_positions_still_seeds_mcx_from_post_close_batch():
    _, mcx, p = _conds()
    batch = _row("holdings", None, 100.0, _ist(2026, 12, 24, 23, 50))
    assert _count(mcx, p, [batch]) == 1
    assert _count(mcx, p, [_row("holdings", None, 100.0, _ist(2026, 12, 24, 16, 0))]) == 0
    # the original MCX-position rule is intact (ltp>0 AND at/after close)
    assert _count(mcx, p, [_row("positions", "MCX", 0.0, _ist(2026, 12, 24, 22, 0))]) == 0
    assert _count(mcx, p, [_row("positions", "MCX", 9.0, _ist(2026, 12, 24, 23, 40))]) == 1


def test_gap76_unknown_mcx_boundary_falls_back_to_mcx_positions_only():
    _, mcx, p = sentinel_conditions(None, _NSE_B, "s", "e")
    assert _count(mcx, p, [_row("holdings", None, 1.0, _ist(2026, 12, 24, 23, 50))]) == 0
    assert _count(mcx, p, [_row("positions", "MCX", 1.0, _ist(2026, 12, 24, 10, 0))]) == 1
