#!/usr/bin/env python3
"""Assertion-count guard for spec fixes: a fix must not reduce the number of expect( calls or tests in a spec.
  assertion_guard.py --base REF --head REF [--worktree DIR] [--justified FILE.json]
Exit 1 and print offenders when any frontend/e2e/*.spec.js dropped assertions/tests (or was deleted without
an entry in the justified-deletes JSON: {"frontend/e2e/x.spec.js": "why it is a duplicate of y.spec.js"})."""
import argparse, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hyglib import core  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--base", required=True); ap.add_argument("--head", default="HEAD")
ap.add_argument("--worktree", default=str(core.REPO)); ap.add_argument("--justified")
a = ap.parse_args()
g = lambda *x: subprocess.run(["git", "-C", a.worktree, *x], capture_output=True, text=True)
just = core.read_json(a.justified, {}) if a.justified else {}
bad = []
for f in g("diff", "--name-only", f"{a.base}..{a.head}", "--", "frontend/e2e").stdout.split():
    if not f.endswith(".spec.js"):
        continue
    b, h = g("show", f"{a.base}:{f}"), g("show", f"{a.head}:{f}")
    if b.returncode != 0:
        continue  # new spec
    ok, why = core.assertion_guard(b.stdout, h.stdout if h.returncode == 0 else None, bool(just.get(f)))
    print(("ok  " if ok else "FAIL"), f, "-", why)
    if not ok:
        bad.append(f)
sys.exit(1 if bad else 0)
