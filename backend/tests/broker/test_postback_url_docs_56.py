"""#56: the postback URL written in each adapter matches the registered route."""

from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("broker", ["dhan", "groww"])
def test_documented_postback_url_matches_route(broker):
    adapter = (_ROOT / "brokers" / "adapters" / f"{broker}_normalizers.py").read_text()
    routes = (_ROOT / "api" / "routes" / "orders.py").read_text()
    assert f"https://ramboq.com/api/orders/{broker}_postback" in adapter
    assert f'@post("/{broker}_postback"' in routes
    assert f"{broker}_postback_token" in adapter
