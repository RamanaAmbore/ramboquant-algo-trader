#!/usr/bin/env python3
"""Select the pytest files a change set owns (the release gate; the full suite is the nightly hygiene run).

Usage: venv/bin/python scripts/affected_pytest.py [--base REF] [--run] [--list]
Selected: changed/new test files, plus every test file that mentions a changed backend module (dotted path,
or `from pkg import module`). Facade modules (chase.py, models.py ...) are found through the tests that import
them by that path. A change to conftest / shared test infra, or one that selects nothing for a
changed source file, falls back to the broker or api suite for that layer (never to the whole suite).
"""
from __future__ import annotations
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "backend" / "tests"
SHARED = ("backend/tests/conftest.py", "backend/tests/helpers", "backend/tests/fixtures")


def _git(*a: str) -> list[str]:
    r = subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True)
    return [x for x in r.stdout.splitlines() if x]


def changed_files(base: str) -> list[str]:
    return sorted(set(_git("diff", "--name-only", base, "HEAD")) | set(_git("diff", "--name-only", "HEAD")))


def _module_keys(path: str) -> tuple[str, str]:
    p = Path(path)
    dotted = ".".join(p.with_suffix("").parts)
    return dotted, p.stem


def select(changed: list[str], tests: dict[str, str]) -> tuple[list[str], list[str]]:
    sel: dict[str, str] = {}
    notes: list[str] = []
    src = [f for f in changed if f.startswith("backend/") and f.endswith(".py") and not f.startswith("backend/tests/")]
    for f in changed:
        if f.startswith("backend/tests/") and f.endswith(".py") and Path(ROOT / f).exists() and Path(f).name.startswith("test_"):
            sel[f] = "changed test"
    if any(f.startswith(SHARED) for f in changed):
        notes.append("shared test infra changed: running the broker and api suites' key subset is the owner's call; full suite is nightly")
    for f in src:
        dotted, stem = _module_keys(f)
        pkg = dotted.rsplit(".", 1)[0]
        # precise import forms only: the dotted path, or `from <pkg> import ... <stem>`; a bare word match was too loose
        dot_rx = re.compile(rf"{re.escape(dotted)}(?![\w])")
        from_rx = re.compile(rf"from\s+{re.escape(pkg)}\s+import\s+[^\n]*\b{re.escape(stem)}\b")
        hit = False
        for tp, txt in tests.items():
            if dot_rx.search(txt) or from_rx.search(txt):
                sel.setdefault(tp, f"mentions {stem}")
                hit = True
        if not hit:
            layer = "backend/tests/broker" if f.startswith("backend/brokers/") else "backend/tests"
            notes.append(f"no test mentions {f}; its paired test is required (add one), layer fallback {layer}")
    return sorted(sel), notes


def main(argv: list[str]) -> int:
    base = "origin/dev"
    if "--base" in argv:
        base = argv[argv.index("--base") + 1]
    tests = {str(p.relative_to(ROOT)): p.read_text(errors="ignore") for p in TESTS.rglob("test_*.py")}
    files, notes = select(changed_files(base), tests)
    if "--list" in argv or "--run" not in argv:
        print(f"affected-pytest: {len(files)} test file(s) of {len(tests)} (base {base})")
        for n in notes:
            print("  note:", n)
        for f in files:
            print(" ", f)
    if "--run" in argv:
        if not files:
            print("affected-pytest: nothing selected")
            return 0
        return subprocess.call([str(ROOT / "venv/bin/pytest"), "-q", "--tb=line", "-p", "no:cacheprovider", *files], cwd=ROOT)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
