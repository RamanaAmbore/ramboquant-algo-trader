"""CFG-06: RAMBOQ_USE_CONN_SERVICE is parsed by one helper everywhere."""
import pathlib
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("val,exp", [
    ("1", True), ("true", True), ("TRUE", True), (" Yes ", True), ("on", True),
    ("0", False), ("false", False), ("", False), ("no", False), ("off", False),
])
def test_helper_parses(monkeypatch, val, exp):
    from backend.shared.env_flags import conn_service_enabled
    monkeypatch.setenv("RAMBOQ_USE_CONN_SERVICE", val)
    assert conn_service_enabled() is exp


def test_helper_unset(monkeypatch):
    from backend.shared.env_flags import conn_service_enabled
    monkeypatch.delenv("RAMBOQ_USE_CONN_SERVICE", raising=False)
    assert conn_service_enabled() is False


def test_no_site_reads_env_directly():
    import re
    pat = re.compile(r"(environ\.get|getenv)\(\s*[\"']RAMBOQ_USE_CONN_SERVICE")
    offenders = []
    for p in ROOT.rglob("*.py"):
        if "tests" in p.relative_to(ROOT).parts or p.name == "env_flags.py":
            continue
        if pat.search(p.read_text()):
            offenders.append(str(p.relative_to(ROOT)))
    assert offenders == []
