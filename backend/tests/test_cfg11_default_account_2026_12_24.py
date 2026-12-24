"""CFG-11: no account literal as the orders.default_account call-site default."""
import pathlib
from backend.shared.helpers import settings as S

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_default_account_seed_blank_and_call_site_has_no_literal():
    assert [r for r in S.SEEDS if r[1] == "orders.default_account"][0][3] == ""
    src = (ROOT / "api/routes/orders.py").read_text()
    assert 'get_string("orders.default_account", "")' in src
    assert 'get_string("orders.default_account", "Z' not in src
