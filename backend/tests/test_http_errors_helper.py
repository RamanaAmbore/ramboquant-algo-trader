import pathlib
import re

from litestar.exceptions import HTTPException

from backend.api.helpers.http_errors import GENERIC_DETAIL, internal_http_error


def test_helper_hides_exception_text_and_keeps_status():
    exc = internal_http_error(RuntimeError("SELECT secret FROM t -- ZG0790"), context="t")
    assert isinstance(exc, HTTPException)
    assert exc.status_code == 500 and exc.detail == GENERIC_DETAIL
    assert "ZG0790" not in str(exc.detail)
    e2 = internal_http_error(ValueError("x"), status_code=502, detail="Ledger fetch failed")
    assert e2.status_code == 502 and e2.detail == "Ledger fetch failed"


def test_no_route_leaks_raw_exception_in_5xx_detail():
    root = pathlib.Path(__file__).resolve().parents[1] / "api" / "routes"
    pat = re.compile(r"status_code=(500|502|503)[^)]*detail=(str\(|f[\"'][^\"']*\{(e|exc)\b)")
    bad = []
    for p in root.glob("*.py"):
        for i, line in enumerate(p.read_text().splitlines(), 1):
            if pat.search(line):
                bad.append(f"{p.name}:{i}")
    assert not bad, bad


def test_holdings_route_uses_helper():
    import inspect
    import backend.api.routes.holdings as h
    assert 'internal_http_error(e, context="holdings")' in inspect.getsource(h)
