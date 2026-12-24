"""#38 (DRV-07) characterization: pins TODAY's behaviour of two holdings Day %
denominators so a later unification is a visible, deliberate change.

summarise_holdings divides by cur_val; _bg_holdings_add_pct divides by the
opening value (cur_val - day_change_val). For the same rows they disagree.
Unifying changes a displayed number, so it needs an operator formula choice
(see the decision comment on #38). Synthetic numbers only."""
import pandas as pd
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


def test_summarise_holdings_uses_cur_val_denominator():
    out = summarise_holdings(_rows(), pd.DataFrame({"account": ["A1"]}))
    tot = out[out["account"] == "TOTAL"].iloc[0]
    assert tot["day_change_percentage"] == pytest.approx(60.0 / 1160.0 * 100)


def test_bg_add_pct_uses_opening_value_denominator():
    df = _rows()
    _bg_holdings_add_pct(df)
    assert df["day_change_percentage"].iloc[0] == pytest.approx(50.0 / 1000.0 * 100)
    assert df["day_change_percentage"].iloc[1] == pytest.approx(10.0 / 100.0 * 100)


def test_the_two_variants_disagree_today():
    a = summarise_holdings(_rows(), pd.DataFrame({"account": ["A1"]}))
    a = a[a["account"] == "TOTAL"].iloc[0]["day_change_percentage"]
    b = _rows()
    _bg_holdings_add_pct(b)
    open_total = (b["cur_val"] - b["day_change_val"]).sum()
    assert a != pytest.approx(b["day_change_val"].sum() / open_total * 100)
