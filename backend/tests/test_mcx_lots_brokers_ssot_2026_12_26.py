"""#97 CFG-17: one MCX lots-convention broker set."""
import pytest

from backend.api.routes import orders_helpers as oh, orders_parse as op


def test_single_set():
    assert op._MCX_LOTS_CONVENTION_BROKERS is oh._MCX_LOTS_CONVENTION_BROKERS
    assert oh._MCX_LOTS_CONVENTION_BROKERS == {"zerodha_kite", "kite", "dhan"}


@pytest.mark.parametrize("b,conv", [("kite", True), ("dhan", True), ("groww", False), ("paper", False), ("", False)])
def test_postback_convention_unchanged_for_short_ids(b, conv, monkeypatch):
    monkeypatch.setattr("backend.brokers.adapters.kite._LOT_INDEX", {("MCX", "GOLDM26DECFUT"): 10})
    out = op._mcx_postback_qty_to_contracts("MCX", "GOLDM26DECFUT", 2, b)
    assert out == (20 if conv else 2)


def test_non_mcx_never_converted():
    assert op._mcx_postback_qty_to_contracts("NFO", "X", 3, "kite") == 3
