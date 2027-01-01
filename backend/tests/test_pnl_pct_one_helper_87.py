"""#87 (DRV-30): lifetime P&L % comes from one helper. Each caller keeps what
its inline formula gave without a basis: null in the broker summary (the agent
feed, #38), 0 on paper rows and recomputed rows. One difference: non-zero P&L
on a zero basis in the summary was inf and is now null."""
from pathlib import Path

import pandas as pd
import pytest

from backend.api.algo import pnl_math
from backend.api.algo.paper_positions import apply_paper_pnl
from backend.api.background_tasks.broker_fetch import _bg_holdings_add_pct

API = Path(__file__).resolve().parents[1] / "api"


def test_paper_rows_keep_their_values():
    raw = pd.DataFrame({
        "tradingsymbol": ["LONG", "SHORT", "CLOSED", "NOAVG"],
        "last_price": [110.0, 90.0, 50.0, 5.0],
        "average_price": [100.0, 100.0, 40.0, 0.0],
        "quantity": [10, -5, 0, 3],
        "realised": [0.0, 0.0, 70.0, 0.0],
    })
    apply_paper_pnl(raw)
    # a closed row and a zero average have no basis: 0, never inf
    assert raw["pnl_percentage"].tolist() == pytest.approx([10.0, 10.0, 0.0, 0.0])


def test_holdings_summary_and_total_rows():
    frame = pd.DataFrame({
        "account": ["A1", "A2", "A3", "TOTAL"],
        "inv_val": [1000.0, 0.0, 0.0, 1000.0],
        "pnl": [50.0, 0.0, 7.0, 57.0],
    })
    _bg_holdings_add_pct(frame)
    assert frame["pnl_percentage"].tolist() == pytest.approx(
        [5.0, float("nan"), float("nan"), 5.7], nan_ok=True)


def test_recompute_row_percentages_uses_the_same_rule():
    df = pd.DataFrame({"pnl": [20.0, 5.0, float("nan")], "average_price": [10.0, 0.0, 10.0],
                       "pnl_percentage": [1.0, 1.0, 1.0]})
    pnl_math._recompute_pnl_pct(df, df.index, pd.Series([4, 4, -4]))
    assert df["pnl_percentage"].tolist() == pytest.approx([50.0, 0.0, 0.0])


@pytest.mark.parametrize("path", ["background_tasks/broker_fetch.py", "algo/paper_positions.py"])
def test_no_inline_copy_is_left(path):
    src = (API / path).read_text()
    assert "pnl_pct_series(" in src
    assert "['inv_val'] * 100" not in src and "(_avg * _qty).abs().replace" not in src
