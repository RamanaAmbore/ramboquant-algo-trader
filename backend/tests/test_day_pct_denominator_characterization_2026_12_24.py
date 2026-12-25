"""#38 (DRV-07): Day % uses ONE denominator, the opening value (prev_close x qty =
cur_val - day_change_val), and is null (NaN here, null on the wire) rather than 0
when that value is zero. Day P&L AMOUNTS are unchanged. Synthetic numbers only."""
import math

import pandas as pd
import polars as pl
import pytest

from backend.shared.helpers.summarise import summarise_holdings
from backend.api.background_tasks.broker_fetch import _bg_holdings_add_pct


def _rows():
    return pd.DataFrame({
        "account": ["A1", "A1"],
        "inv_val": [900.0, 100.0],
        "cur_val": [1050.0, 110.0],
        "pnl": [150.0, 10.0],
        "day_change_val": [50.0, 10.0],
    })


def test_summarise_holdings_uses_opening_value_denominator():
    out = summarise_holdings(_rows(), pd.DataFrame({"account": ["A1"]}))
    tot = out[out["account"] == "TOTAL"].iloc[0]
    assert tot["day_change_val"] == 60.0  # amount unchanged
    assert tot["day_change_percentage"] == pytest.approx(60.0 / 1100.0 * 100)


def test_bg_add_pct_uses_opening_value_denominator():
    df = _rows()
    _bg_holdings_add_pct(df)
    assert df["day_change_percentage"].iloc[0] == pytest.approx(50.0 / 1000.0 * 100)
    assert df["day_change_percentage"].iloc[1] == pytest.approx(10.0 / 100.0 * 100)


def test_the_two_variants_now_agree():
    a = summarise_holdings(_rows(), pd.DataFrame({"account": ["A1"]}))
    a = a[a["account"] == "TOTAL"].iloc[0]["day_change_percentage"]
    b = _rows()
    _bg_holdings_add_pct(b)
    open_total = (b["cur_val"] - b["day_change_val"]).sum()
    assert a == pytest.approx(b["day_change_val"].sum() / open_total * 100)


def test_zero_opening_value_is_null_not_zero():
    z = pd.DataFrame({"account": ["A1"], "inv_val": [0.0], "cur_val": [100.0],
                      "pnl": [0.0], "day_change_val": [100.0]})  # opened today
    out = summarise_holdings(z, pd.DataFrame({"account": ["A1"]}))
    assert all(math.isnan(v) for v in out["day_change_percentage"])
    _bg_holdings_add_pct(z)
    assert math.isnan(z["day_change_percentage"].iloc[0])


def test_polars_summary_null_pct_but_zero_filled_amounts():
    from backend.api.routes.holdings import _compute_summary_df
    df = pl.DataFrame({"account": ["A1"], "inv_val": [0.0], "cur_val": [100.0],
                       "pnl": [0.0], "day_change_val": [100.0]})
    out = _compute_summary_df(df)
    assert out["day_change_percentage"].to_list() == [None, None]
    assert out["pnl_percentage"].to_list() == [0.0, 0.0]  # other pcts keep the 0 fill


def test_holding_row_builders_keep_null_pct():
    from backend.api.routes.holdings import _build_summary_rows
    df = pl.DataFrame({"account": ["A1"], "inv_val": [1.0], "cur_val": [1.0], "pnl": [0.0],
                       "pnl_percentage": [0.0], "day_change_val": [0.0],
                       "day_change_percentage": [None]}, schema_overrides={"day_change_percentage": pl.Float64})
    rows = _build_summary_rows(df)
    assert rows[0].day_change_percentage is None
