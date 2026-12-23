"""Zero-skip ratchet: a default-run test never skips or xfails.

Tests that need a live service belong in backend/tests/live/ (not collected by
default; see backend/tests/live/__init__.py). Everywhere else a skip/xfail hides
a missing fixture or a stale test, so the AST scan below fails on any
`pytest.skip(...)`, `pytest.importorskip(...)`, `pytest.xfail(...)`,
`@pytest.mark.skip/skipif/xfail` or `pytest.param(..., marks=skip...)` call.
"""
from __future__ import annotations

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parent
_BANNED = {"skip", "skipif", "xfail", "importorskip"}


def _offences(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in _BANNED:
            base = node.value
            is_pytest = (isinstance(base, ast.Name) and base.id == "pytest") or (
                isinstance(base, ast.Attribute) and base.attr == "mark"
            )
            if is_pytest:
                out.append(f"{path.relative_to(TESTS)}:{node.lineno} {node.attr}")
    return out


def test_default_run_has_no_skip_or_xfail_markers():
    offences: list[str] = []
    for path in sorted(TESTS.rglob("*.py")):
        if "live" in path.relative_to(TESTS).parts[:1] or path.name == Path(__file__).name:
            continue
        offences.extend(_offences(path))
    assert not offences, (
        "default-run tests must not skip/xfail (move live-service tests to "
        "backend/tests/live/):\n  " + "\n  ".join(offences)
    )


def test_live_tests_are_not_collected_by_default():
    live = TESTS / "live"
    assert live.is_dir()
    stray = [p.name for p in live.glob("test_*.py")]
    assert not stray, f"files in live/ must be named live_*.py so they are not collected: {stray}"
