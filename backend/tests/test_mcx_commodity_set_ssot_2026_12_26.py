"""#94 CFG-14: hedge-proxy regression window reads the one MCX commodity set."""
import pytest

from backend.api.routes import hedge_proxies as hp


def test_no_local_commodity_set():
    assert not hasattr(hp, "_MCX_COMMODITY_ROOTS")


@pytest.mark.parametrize("root", ["GOLD", "crudeoil", "NICKEL", "MENTHAOIL", "COTTON", "GOLDMINI"])
def test_commodity_targets_use_short_window(root):
    assert hp._regression_window_config(root, 60) == (30, 12, 8)


@pytest.mark.parametrize("root", ["NIFTY", "RELIANCE"])
def test_equity_target_keeps_full_window(root):
    assert hp._regression_window_config(root, 60) == (60, 20, 15)
