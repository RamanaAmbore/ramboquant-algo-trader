#!/usr/bin/env python3
"""File-size ratchet (push-time and tighten-stage).
  ratchets.py check [PATH...]        changed-files-only check (paths from argv, else from --ranges)
  ratchets.py check --ranges A..B    paths changed in the given git ranges
  ratchets.py --update               shrink-only regeneration (refuses to raise); --bootstrap adds unlisted files once
Allow-list: scripts/hygiene/file_size_allowlist.json  {"files": {path: recorded_lines}}  (files >= 300 lines)."""
import subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hyglib import core  # noqa: E402

ROOT = core.REPO
ALLOW = Path(__file__).resolve().parent / "file_size_allowlist.json"
MIN_RECORD = 300


def tracked():
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "*.py", "*.svelte"], capture_output=True, text=True).stdout.split()
    return [f for f in out if "/generated/" not in f and (ROOT / f).is_file()]


def lines(p, rev="HEAD"):
    """Line count of the COMMITTED blob (not the working tree: other sessions may have uncommitted edits)."""
    r = subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:{p}"], capture_output=True, text=True, errors="replace")
    return r.stdout.count("\n") + 1 if r.returncode == 0 else 0


def load():
    return (core.read_json(ALLOW, {}) or {}).get("files", {})


def main(argv):
    cfg = core.DEFAULTS["budgets"]["file_size"]
    if "--update" in argv:
        cur = {f: lines(f) for f in tracked()}
        cur = {f: n for f, n in cur.items() if n >= MIN_RECORD}
        allow = load()
        boot = "--bootstrap" in argv or not allow
        new = {}
        for f, n in cur.items():
            if f in allow:
                new[f] = min(n, allow[f])   # shrink-only: a grown file keeps its old cap (and keeps failing the check)
            elif boot:
                new[f] = n
        core.write_json(ALLOW, {"files": new})
        print(f"file_size_allowlist: {len(new)} files recorded")
        return 0
    cur = {}
    for p in [a for a in argv[1:] if not a.startswith("--") and a != "check"]:
        cur[p] = lines(p, "HEAD")
    if "--ranges" in argv:
        for r in argv[argv.index("--ranges") + 1:]:
            tip = r.split("..")[-1]
            for p in subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", "--diff-filter=AM", r], capture_output=True, text=True).stdout.split():
                cur[p] = lines(p, tip)
    cur = {p: n for p, n in cur.items() if p.endswith((".py", ".svelte")) and n and "/generated/" not in p}
    bad = core.file_size_check(cur, load(), cfg["new_py_max_lines"], cfg["new_svelte_max_lines"])
    for b in bad:
        print("file-size ratchet:", b)
    if bad:
        print("  (split the file or shrink it; the allow-list may only go down: scripts/hygiene/ratchets.py --update)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
