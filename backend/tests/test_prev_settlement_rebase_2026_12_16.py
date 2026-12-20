"""Cross-session Day P&L baseline (2026-12-16 Fable audit MUST-FIX #1).

`daily_book.total_pnl` includes the realised amount of the day it was written,
but Kite's next-day `pnl` drops it, so `pnl - prev_settlement_pnl` was wrong
the session AFTER any realised component. The baseline is now re-derived as
`pnl - decomposed_day_pnl` (live path) / `total - (pc - avg) x oq` (snapshot
path) for carried rows with a resolved baseline.
"""
import json
from datetime import datetime, timezone

import pandas as pd
import pytest

from backend.api.algo.pnl_math import baseline_diff_day_pnl_with_fallback
from backend.api.routes import positions as pos
from backend.api.routes.positions_helpers import build_row_from_snapshot_raw


def _frame(**kw):
    base = dict(account="T#####1", tradingsymbol="GOLDM26DEC128000PE", quantity=-10,
                overnight_quantity=-10, day_buy_quantity=0, day_sell_quantity=0,
                day_buy_value=0.0, day_sell_value=0.0, last_price=5082.5, prev_close=3556.5,
                pnl=-12805.0, prev_settlement_pnl=-6510.0, product="NRML")
    base.update(kw)
    return pd.DataFrame([base])


def _day(df):
    r = df.iloc[0]
    return baseline_diff_day_pnl_with_fallback(0.0, float(r["pnl"]), float(r["pnl"]), float(r["prev_settlement_pnl"]))


class TestLivePathRebase:
    def test_day_after_realised_matches_ledger_fixture_from_audit(self):
        # T (Dec 15): oq -40, bought 30 back -> pnl -6,510 booked into daily_book.
        # T+1 (Dec 16): oq -10, ltp 5082.5, Kite pnl -12,805 (realised dropped).
        df = _frame()
        assert _day(df) == pytest.approx(-6295.0)            # the bug: baseline-diff before the fix
        assert pos._rebase_prev_settlement_pnl_from_decomposition(df) == 1
        assert _day(df) == pytest.approx(-15260.0)           # truth: oq x (ltp - pc)

    def test_weekend_zero_trade_row_is_the_pure_mark_move(self):
        # GOLDM26DEC127000PE Dec-4 -> Dec-6 shape: no trade, writer day_pnl -660, old diff -36,205
        df = _frame(quantity=-80, overnight_quantity=-80, last_price=6158.25, prev_close=6150.0,
                    pnl=-136205.0, prev_settlement_pnl=-100000.0)
        assert _day(df) == pytest.approx(-36205.0)
        pos._rebase_prev_settlement_pnl_from_decomposition(df)
        assert _day(df) == pytest.approx(-660.0)

    def test_partial_close_day_two_sessions(self):
        # day 2 has its own partial close: oq -10, bought 4 @ 5000 -> qty -6
        df = _frame(quantity=-6, day_buy_quantity=4, day_buy_value=4 * 5000.0,
                    pnl=-9000.0, prev_settlement_pnl=-6510.0)
        pos._rebase_prev_settlement_pnl_from_decomposition(df)
        truth = -10 * (5082.5 - 3556.5) + (4 * 5082.5 - 4 * 5000.0)     # oq(ltp-pc) + bq*ltp - bv
        assert _day(df) == pytest.approx(truth)

    def test_no_op_cases(self):
        for kw in (dict(overnight_quantity=0), dict(prev_close=0.0), dict(prev_settlement_pnl=None),
                   dict(last_price=0.0)):
            df = _frame(**kw)
            before = df["prev_settlement_pnl"].copy()
            assert pos._rebase_prev_settlement_pnl_from_decomposition(df) == 0
            assert df["prev_settlement_pnl"].equals(before) or df["prev_settlement_pnl"].isna().all()

    def test_holdings_baseline_is_left_alone(self):
        df = _frame()
        n = pos._rebase_prev_settlement_pnl_from_decomposition(
            df, {("T#####1", "GOLDM26DEC128000PE"): "holdings"})
        assert n == 0 and df.iloc[0]["prev_settlement_pnl"] == -6510.0

    def test_missing_decomposition_columns_is_a_no_op(self):
        df = _frame().drop(columns=["day_buy_value"])
        assert pos._rebase_prev_settlement_pnl_from_decomposition(df) == 0


class TestSnapshotPathRebase:
    def _raw(self, **kw):
        d = dict(qty=-10, avg=3802.0, ltp=5082.5, day_pnl=None, total=-12805.0, oq=-10, pc=3556.5, psp=-6510.0)
        d.update(kw)
        payload = json.dumps({"overnight_quantity": d["oq"], "product": "NRML"})
        return ("T#####1", "GOLDM26DEC128000PE", "MCX", d["qty"], d["avg"], d["ltp"], d["day_pnl"],
                d["total"], payload, datetime(2026, 12, 16, 18, 41, tzinfo=timezone.utc), d["pc"],
                None, d["psp"])

    def test_day_after_realised(self):
        row = build_row_from_snapshot_raw(self._raw())
        day = row.pnl - row.prev_settlement_pnl
        assert day == pytest.approx(-15260.0)

    def test_new_position_untouched(self):
        row = build_row_from_snapshot_raw(self._raw(oq=0, psp=None, qty=-10))
        assert row.prev_settlement_pnl is None
