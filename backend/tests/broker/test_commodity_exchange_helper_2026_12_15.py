"""Kite adapter commodity-exchange checks go through the registry helper."""
from backend.brokers.adapters import kite
from backend.shared.exchanges import is_commodity_exchange


def test_kite_uses_registry_helper():
    assert kite.is_commodity_exchange is is_commodity_exchange


def test_reverse_translate_applies_to_mcx_and_nco_only():
    import inspect
    src = inspect.getsource(kite)
    assert '("MCX", "NCO")' not in src
    assert is_commodity_exchange("NCO") and not is_commodity_exchange("NFO")
