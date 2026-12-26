"""#75 (DRV-18) characterisation of the prev_close override pipeline.

Four paths, pinned as they are. Their heuristics differ and are NOT unified:
live positions (epsilon-gated patch list), live holdings (all matched rows,
recompute on every prev_close > 0, cold-LTP guard), snapshot holdings
(`_resolve_previous_close` corruption repair), snapshot positions (stored
value as is). Only the row-match + write step is shared
(`backend/api/helpers/settlement_close.apply_settlement_close`).
"""
import asyncio
import inspect
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.helpers.settlement_close import apply_settlement_close
from backend.api.routes import holdings as hol
from backend.api.routes import positions_snapshot_close as psc
from backend.api.routes import positions_snapshot_rows as psr

IST = ZoneInfo("Asia/Kolkata")
CUTOFF = datetime(2026, 12, 23, 8, 0, tzinfo=IST)
AT = datetime(2026, 12, 22, 15, 45, tzinfo=IST)
ACC = "ZZ0001"

# symbol, qty, last_price, broker prev_close, day_change, day_change_val, day_change_percentage
ROWS = [
    ("LIVE",      10, 110.0, 105.0,   5.0, 50.0, 1.0),
    ("NOLTP",     10,   0.0, 105.0,   5.0, 50.0, 1.0),   # missing ltp
    ("NULLPC",     4, 110.0, None,    0.0,  0.0, 0.0),   # null prev_close
    ("ZEROPC",     4, 110.0, 0.0,     0.0,  7.0, 0.0),   # zero prev_close
    ("UNMATCHED",  5, 110.0, 108.0,   1.0,  3.0, 1.0),   # no daily_book row
    ("SAME",       5, 110.0, 100.003, 1.0,  3.0, 1.0),   # within epsilon of the snapshot
    ("ZEROSNAP",   5, 110.0, 108.0,   1.0,  3.0, 1.0),   # daily_book ltp 0
]
DB = [(ACC, "LIVE", 100.0, AT), (ACC, "NOLTP", 100.0, AT), (ACC, "NULLPC", 100.0, AT),
      (ACC, "ZEROPC", 100.0, AT), (ACC, "SAME", 100.0, AT), (ACC, "ZEROSNAP", 0.0, AT),
      (ACC, "GONE", 50.0, AT)]
OUT = ["tradingsymbol", "prev_close", "day_change", "day_change_val", "day_change_percentage"]


def _frame(with_prev_close=True):
    df = pd.DataFrame([
        dict(account=ACC, tradingsymbol=s, exchange="NSE", quantity=q, average_price=90.0,
             last_price=l, prev_close=pc, day_change=dc, day_change_val=dcv,
             day_change_percentage=pct, pnl=0.0)
        for s, q, l, pc, dc, dcv, pct in ROWS
    ])
    return df if with_prev_close else df.drop(columns=["prev_close"])


def _run_holdings(df, db_rows, fail=False):
    res = MagicMock()
    res.all.return_value = db_rows
    s = AsyncMock()
    s.execute = AsyncMock(side_effect=RuntimeError("db down") if fail else None, return_value=res)
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    with patch("backend.api.database.async_session", return_value=s), \
         patch("backend.api.helpers.exchange_clock.settlement_cutoff_for",
               new=AsyncMock(return_value=CUTOFF)), \
         patch("backend.api.helpers.session_bound.flag_stale_close", return_value=[]) as flag:
        asyncio.run(hol._override_stale_close_for_holdings(df))
    return df, flag


def _records(df):
    return [tuple(r[c] for c in OUT) for r in df[OUT].to_dict("records")]


# ── live holdings ──────────────────────────────────────────────────────────

def test_holdings_live_table():
    df, flag = _run_holdings(_frame(), DB)
    assert _records(df) == [
        ("LIVE",      100.0, 10.0, 100.0, 10.0),
        ("NOLTP",     100.0,  5.0,  50.0,  5.0),   # cold ltp keeps the existing day change value
        ("NULLPC",    100.0, 10.0,  40.0, 10.0),
        ("ZEROPC",    100.0, 10.0,  40.0, 10.0),
        ("UNMATCHED", 108.0,  2.0,  10.0, 1.8518518518518516),  # recomputed off the broker close
        ("SAME",      100.0, 10.0,  50.0, 10.0),
        ("ZEROSNAP",  108.0,  2.0,  10.0, 1.8518518518518516),  # a 0 snapshot is no snapshot
    ]
    # every matched row is handed to the stale-batch flagger, epsilon or not
    assert flag.call_args.kwargs["only"] == [0, 1, 2, 3, 5]
    assert list(df.columns) == list(_frame().columns)


def test_holdings_live_without_broker_prev_close_column():
    df, _ = _run_holdings(_frame(with_prev_close=False), DB)
    assert _records(df) == [
        ("LIVE",      100.0, 10.0, 100.0, 10.0),
        ("NOLTP",     100.0,  5.0,  50.0,  5.0),
        ("NULLPC",    100.0, 10.0,  40.0, 10.0),
        ("ZEROPC",    100.0, 10.0,  40.0, 10.0),
        ("UNMATCHED",   0.0,  1.0,   3.0,  1.0),   # untouched: prev_close 0, broker day change kept
        ("SAME",      100.0, 10.0,  50.0, 10.0),
        ("ZEROSNAP",    0.0,  1.0,   3.0,  1.0),
    ]


@pytest.mark.parametrize("db_rows,fail", [(DB, True), ([], False)], ids=["db_failure", "empty_snapshot"])
def test_holdings_live_leaves_frame_untouched(db_rows, fail):
    before = _frame(with_prev_close=False)
    df, flag = _run_holdings(_frame(with_prev_close=False), db_rows, fail=fail)
    pd.testing.assert_frame_equal(df, before)   # no prev_close column is invented
    assert not flag.called


# ── live positions ─────────────────────────────────────────────────────────

SNAP = {(ACC, "LIVE"): 100.0, (ACC, "NOLTP"): 100.0, (ACC, "NULLPC"): 100.0,
        (ACC, "ZEROPC"): 100.0, (ACC, "SAME"): 100.0, (ACC, "ZEROSNAP"): 0.0}


def test_positions_live_patch_table():
    df = _frame()
    patched = psc._patch_close_from_snapshot_map(df, SNAP)
    # prev_close is written on every matched row (a 0.0 map entry included:
    # the positions map is not filtered for > 0 in Python) ...
    assert df["prev_close"].tolist() == [100.0, 100.0, 100.0, 100.0, 108.0, 100.0, 0.0]
    # ... but only rows that moved by more than 0.005 are reported for recompute.
    assert patched == [0, 1, 2, 3, 6]
    # nothing else is touched by this step
    assert df["day_change_val"].tolist() == [50.0, 50.0, 0.0, 7.0, 3.0, 3.0, 3.0]


@pytest.mark.parametrize("current,snap,is_changed", [
    (None, 100.0, True), (float("nan"), 100.0, True), (0.0, 100.0, True),
    (100.0, 100.0, False), (100.005, 100.0, False), (99.99, 100.0, True),
    ("abc", 100.0, True), (0.0, 0.0, False), (100.0, float("nan"), True),
])
def test_shared_step_matched_vs_changed(current, snap, is_changed):
    df = pd.DataFrame([dict(account=ACC, tradingsymbol="X", prev_close=current)], dtype=object)
    legacy = df.copy()
    matched, changed = apply_settlement_close(df, {(ACC, "X"): snap})
    assert matched == [0] and changed == ([0] if is_changed else [])
    assert psc._patch_close_from_snapshot_map(legacy, {(ACC, "X"): snap}) == changed
    pd.testing.assert_frame_equal(df, legacy)
    assert apply_settlement_close(df, {(ACC, "OTHER"): 1.0}) == ([], [])


# ── snapshot paths ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("pc,ltp,backup,prev_ltp,expected", [
    (100.0, 110.0, 0.0, None, 100.0),      # healthy
    (0.0, 110.0, 105.0, 104.0, 105.0),     # null/zero -> backup
    (0.0, 110.0, 0.0, 104.0, 104.0),       # null/zero, no backup -> prior batch ltp
    (0.0, 110.0, 0.0, None, 0.0),          # nothing to fall back to
    (110.0, 110.0, 105.0, 104.0, 105.0),   # pc == ltp reads as corruption
    (110.005, 110.0, 110.0, 104.0, 104.0), # backup equal to ltp is skipped
    (110.0, 110.0, 0.0, None, 110.0),      # corrupt, no fallback -> unchanged
    (110.0, 0.0, 105.0, 104.0, 110.0),     # missing ltp: no corruption test possible
    (0.0, 0.0, 105.0, None, 105.0),
])
def test_holdings_snapshot_corruption_heuristic(pc, ltp, backup, prev_ltp, expected):
    assert psr._resolve_previous_close(pc, ltp, backup, prev_ltp) == expected


def test_snapshot_paths_keep_their_own_heuristics():
    assert "_resolve_previous_close(" in inspect.getsource(hol._build_holding_row_from_snapshot)
    # positions snapshot rows take the stored prev_close as is (ltp == prev_close is valid at open)
    assert "_resolve_previous_close(" not in inspect.getsource(psr.build_row_from_snapshot_raw)


def test_live_copies_share_only_the_write_step():
    assert "apply_settlement_close(" in inspect.getsource(psc._patch_close_from_snapshot_map)
    src = inspect.getsource(hol._override_stale_close_for_holdings)
    assert "apply_settlement_close(" in src
    assert "ltp AS ref_close" in src and "COALESCE" not in src and "kind = 'holdings'" in src
    assert "kind = 'positions'" in inspect.getsource(psc._fetch_snapshot_close_map)
