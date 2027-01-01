#!/usr/bin/env python3
"""Change-time run of the four standing checks, for anyone: reports only what YOUR change adds.

  python3 scripts/hygiene/standing_check.py [--base REF] [--head REF]

Default base: merge-base of HEAD with origin/dev (else origin/main). Default head: the working tree, uncommitted
and untracked files included. Exit 1 when something new is found, 0 otherwise, 2 when no base can be resolved.
No nightly run, no .claude state and no tools/hygiene install needed: Python 3 + git (node for the frontend
rules). Both trees are scanned and compared, so pre-existing debt is never reported."""
from __future__ import annotations

import argparse
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hyglib import core, scan, standing  # noqa: E402

CHECKS = {**standing.CHECKS, "ssot": scan.check_ssot}
# Left to the scan report: too noisy at change time (generic names such as a per-module table).
SCAN_ONLY = ("constant-name-with-different-values",)
# Printed but never blocking: deliberate test hooks (reset_*) look exactly like this.
ADVISORY = ("referenced-only-by-tests",)
_SKIP = (".png", ".jpg", ".jpeg", ".pdf", ".ico", ".woff", ".woff2", ".webp", ".gif", ".zip")


def _git(root, *args, data=None):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, input=data, check=True).stdout


class Tree:
    """The ctx the checks read: a git ref, or the working tree when ref is None."""

    def __init__(self, root, ref=None):
        self.root, self.ref, self.tool_errors, self._blobs = Path(root), ref, [], {}
        if ref is None:
            names = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0")
            self._files = [f for f in names if f and (self.root / f).is_file()]
        else:
            self._files = self._load(ref)

    def _load(self, ref):
        rows = [r.split("\t", 1) for r in _git(self.root, "ls-tree", "-r", "-z", ref).decode().split("\0") if r]
        want = [(meta.split()[2], path) for meta, path in rows
                if meta.split()[1] == "blob" and meta.split()[0] != "120000" and not path.lower().endswith(_SKIP)]
        raw = _git(self.root, "cat-file", "--batch", data="".join(f"{s}\n" for s, _ in want).encode())
        pos = 0
        for _, path in want:
            end = raw.index(b"\n", pos)
            size = int(raw[pos:end].split()[2])
            self._blobs[path] = raw[end + 1:end + 1 + size].decode(errors="replace")
            pos = end + size + 2
        return list(self._blobs)

    def files(self, *suffixes, under=()):
        return [f for f in self._files if f.endswith(suffixes or ("",)) and (not under or f.startswith(tuple(under)))]

    def read(self, rel):
        if self.ref is not None:
            return self._blobs.get(rel, "")
        try:
            return (self.root / rel).read_text(errors="replace")
        except OSError:
            return ""


def findings_of(ctx):
    out = []
    for fn in CHECKS.values():
        out += fn(ctx)
    return [f for f in out if f["rule"] not in SCAN_ONLY]


def _by_name(f):
    """Findings whose snippet IS the identity (a symbol or constant name). The others quote a source line or a body
    digest, which an ordinary edit of existing debt changes: those are compared by count per file and rule."""
    return f["check"] == "stale_symbols" or f["rule"].startswith("constant-")


def _grown(extra, grown):
    """`grown` more hits than before among `extra` unmatched lines. With more candidates than that, some are old
    lines that were edited and nothing can say which: name them all, count only the growth."""
    if len(extra) <= grown:
        return extra
    lines = " | ".join(f"{f['line']}: {f['snippet'][:60]}" if f["line"] else f["snippet"][:60] for f in extra)
    return [{**extra[0], "n": grown, "line": None, "snippet": f"{grown} more, among: {lines}"}]


def new_findings(before, after):
    """What `after` has beyond `before`, per (check, file, rule): editing a line that already carries debt is not
    new, one more hit is."""
    old, cur = defaultdict(Counter), defaultdict(list)
    for f in before:
        old[(f["check"], f["file"], f["rule"])][core.norm_snippet(f["snippet"])] += f["n"]
    for f in after:
        cur[(f["check"], f["file"], f["rule"])].append(f)
    out = []
    for key, fs in cur.items():
        have = Counter(old[key])
        extra = []
        for f in fs:
            snippet = core.norm_snippet(f["snippet"])
            take = min(have[snippet], f["n"])
            have[snippet] -= take
            if f["n"] > take:
                extra.append({**f, "n": f["n"] - take})
        grown = sum(f["n"] for f in fs) - sum(old[key].values())
        if _by_name(fs[0]):
            out += extra
        elif key[0] == "ssot":  # one finding per file carrying a count
            out += [{**fs[0], "n": grown}] if grown > 0 else []
        elif grown > 0:  # n=1 per occurrence
            out += _grown(extra, grown)
    return out


def run(root, base, head=None):
    """(new findings, tool errors). A file moved unchanged is not new: both sides see it under one name."""
    a, b = Tree(root, base), Tree(root, head)
    before, after = findings_of(a), findings_of(b)
    renames = _git(root, "diff", "--name-status", "-z", "-M", base, *([head] if head else [])).decode().split("\0")
    moved, i = {}, 0
    while i < len(renames) - 1:
        if renames[i].startswith("R"):
            moved[renames[i + 1]] = renames[i + 2]
            i += 3
        else:
            i += 2
    before = [{**f, "file": moved.get(f["file"], f["file"])} for f in before]
    return new_findings(before, after), sorted(set(a.tool_errors + b.tool_errors))


def default_base(root, head="HEAD"):
    for ref in ("origin/dev", "origin/main"):
        try:
            return _git(root, "merge-base", ref, head).decode().strip()
        except subprocess.CalledProcessError:
            continue
    return None


def main(argv=None, root=core.REPO):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base")
    ap.add_argument("--head")
    a = ap.parse_args(argv)
    base = a.base or default_base(root, a.head or "HEAD")
    if not base:
        print("standing checks: no base found, pass --base <ref>")
        return 2
    try:
        new, errors = run(root, base, a.head)
    except subprocess.CalledProcessError as e:
        print(f"standing checks: git failed: {e.stderr.decode(errors='replace').strip()[:200]}")
        return 2
    for e in errors:
        print(f"standing checks: warning: {e}")
    for f in sorted(new, key=lambda f: (standing.topic_of(f), f["file"])):
        where = f"{f['file']}:{f['line']}" if f["line"] else f["file"]
        note = " (advisory)" if f["rule"] in ADVISORY else ""
        print(f"[{standing.TOPICS[standing.topic_of(f)]}] {f['rule']}{note} {where}  {f['snippet'][:400]}")
    blocking = sum(f["n"] for f in new if f["rule"] not in ADVISORY)
    advisory = sum(f["n"] for f in new) - blocking
    print(f"standing checks: {blocking} new finding(s), {advisory} advisory, vs {base[:12]}")
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
