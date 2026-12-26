"""#82 DRV-25: one F&O exchange default; behaviour of str(x or "NFO") preserved."""
import pytest

from backend.shared.exchanges import DEFAULT_FO_EXCHANGE, exch_or_default


@pytest.mark.parametrize("v,out", [(None, "NFO"), ("", "NFO"), ("MCX", "MCX"), ("nse", "nse"), (0, "NFO")])
def test_matches_legacy_expression(v, out):
    assert exch_or_default(v) == out == str(v or "NFO")


def test_default_constant():
    assert DEFAULT_FO_EXCHANGE == "NFO"


def test_no_stray_str_or_nfo_in_converted_modules():
    import re, pathlib
    root = pathlib.Path(__file__).resolve().parents[2]
    pat = re.compile(r"""str\([^()]* or ['"]NFO['"]\)""")
    for rel in ["api/algo/actions_paper.py",
                "api/algo/spread_check.py", "api/routes/orders_postback.py", "api/algo/order_poll.py"]:
        assert not pat.search((root / "backend" / rel).read_text()), rel
