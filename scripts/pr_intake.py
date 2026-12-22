#!/usr/bin/env python3
"""PR intake: LOCAL-ONLY, read-only triage of open PRs against `workshop`.

Subcommands: scan | probe <n> | decide <n> <verdict> --note ... | check | status.
GitHub is only ever read (gh pr list/view/diff). PR text (titles, authors, branches, diffs) is untrusted data:
sanitised, never interpolated into a shell (argv lists only). State lives in .claude/pr_intake/ (git-ignored).
Guide: docs/guides/PR_INTAKE.md
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BASE = "workshop"
SCHEMA = 1
VERDICTS = ("applied", "declined", "deferred", "already-addressed")
GH_TIMEOUT, GIT_TIMEOUT, PYTEST_TIMEOUT = 30, 60, 300
MAX_FILES, MAX_READ = 500, 1_000_000
STALE_PROBE_SECS = 2 * 3600
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b.")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,199}$")
SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")
TESTFILE_RE = re.compile(r"^backend/tests/[A-Za-z0-9_/\-]*test_[A-Za-z0-9_\-]+\.py$")
SENSITIVE_ENV = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|SSH_AUTH|AWS_|^GH_|^GITHUB_", re.I)
SECRET_TEXT_RE = re.compile(r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})")
ALLOWED_GH = {("pr", "list"), ("pr", "view"), ("pr", "diff")}


def sanitize(text, limit: int = 200) -> str:
    """Strip ANSI + control chars, mask token-shaped strings, cap length. Data only, never executed."""
    s = CTRL_RE.sub(" ", ANSI_RE.sub("", str(text if text is not None else "")))
    return SECRET_TEXT_RE.sub("[masked]", s)[:limit].strip()


def valid_ref(ref: str) -> bool:
    return bool(REF_RE.match(ref or "")) and ".." not in ref and not ref.endswith((".lock", "/"))


def as_pr_number(v) -> int:
    n = int(str(v))  # raises ValueError on junk
    if n <= 0:
        raise ValueError("PR number must be positive")
    return n


def classify_error(rc: int, err: str) -> str:
    e = (err or "").lower()
    if rc == 124:
        return "timeout"
    if rc == 127:
        return "unavailable"
    if re.search(r"rate limit|secondary rate|abuse|429", e):
        return "rate-limit"
    if re.search(r"could not resolve|connection (refused|reset|timed)|network|timed out|no route|tls|eof|temporar", e):
        return "offline"
    if re.search(r"401|403|bad credentials|authentication|auth login|not logged|permission denied", e):
        return "auth"
    if re.search(r"404|not found|couldn't find remote ref|unknown revision|bad object|not a valid", e):
        return "not-found"
    if re.search(r"\b50[0-9]\b|server error|bad gateway|unavailable", e):
        return "server"
    return "error"


TRANSIENT = {"timeout", "offline", "rate-limit", "server"}


def real_runner(argv, timeout, env=None, cwd=None):
    """(rc, stdout, stderr). Never shell=True; timeouts -> 124; missing binary -> 127. Output capped."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd, errors="replace")
        return p.returncode, p.stdout[:MAX_READ * 4], p.stderr[:20000]
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except FileNotFoundError:
        return 127, "", "not installed"
    except OSError as e:
        return 126, "", str(e)


def classify_files(files: list) -> dict:
    return {"tests": [f for f in files if "/tests/" in f or f.startswith("frontend/e2e/") or ".test." in f or ".spec." in f],
            "backend_tests": [f for f in files if TESTFILE_RE.match(f)],
            "frontend_only": bool(files) and all(f.startswith("frontend/") for f in files)}


class LockTimeout(Exception):
    pass


class Intake:
    def __init__(self, repo=REPO, runner=real_runner, sleep=time.sleep, now=None, tmp_root=None, lock_timeout=30.0):
        self.repo = Path(repo)
        self.dir = self.repo / ".claude" / "pr_intake"
        self.run = runner
        self.sleep = sleep
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self.tmp_root = Path(tmp_root or tempfile.gettempdir())
        self.lock_timeout = lock_timeout
        self.calls: list[list[str]] = []
        self.errors: list[str] = []

    # ---------------------------------------------------------------- process layer
    def call(self, argv, timeout, retries=1, env=None, cwd=None):
        """Returns (rc, out, err, kind). One retry with backoff on transient errors. Records argv."""
        if argv[0] == "gh" and tuple(argv[1:3]) not in ALLOWED_GH:
            raise PermissionError(f"gh subcommand not allowed (read-only): {argv[1:3]}")
        rc = out = err = kind = None
        for attempt in range(retries + 1):
            self.calls.append(list(argv))
            rc, out, err = self.run(argv, timeout, env=env, cwd=cwd or self.repo)
            kind = None if rc == 0 else classify_error(rc, err)
            if kind not in TRANSIENT or attempt == retries:
                break
            self.sleep(2 * (attempt + 1))
        return rc, out, err, kind

    def gh(self, args, retries=1):
        return self.call(["gh", *args], GH_TIMEOUT, retries)

    def git(self, args, timeout=GIT_TIMEOUT, retries=0, cwd=None):
        return self.call(["git", *args], timeout, retries, cwd=cwd)

    # ---------------------------------------------------------------- state layer
    @contextlib.contextmanager
    def lock(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.dir / "state.lock", os.O_CREAT | os.O_RDWR, 0o600)
        deadline = time.monotonic() + self.lock_timeout
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise LockTimeout("state lock busy")
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)

    def write_atomic(self, path: Path, data) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        with open(tmp, "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    def read_json(self, path: Path, default, *, backup_corrupt=False):
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            return default
        except (ValueError, OSError):
            if backup_corrupt:
                bak = path.with_name(f"{path.name}.corrupt-{self.now().strftime('%Y%m%dT%H%M%S')}")
                with contextlib.suppress(OSError):
                    os.replace(path, bak)
                print(f"WARNING: {path.name} was corrupt; moved to {bak.name}, starting empty", file=sys.stderr)
            return default
        if not isinstance(data, dict):
            return self.read_json_bad(path, default, backup_corrupt)
        return data

    def read_json_bad(self, path, default, backup_corrupt):
        if backup_corrupt:
            with contextlib.suppress(OSError):
                os.replace(path, path.with_name(f"{path.name}.corrupt-{self.now().strftime('%Y%m%dT%H%M%S')}"))
            print(f"WARNING: {path.name} unexpected shape; backed up, starting empty", file=sys.stderr)
        return default

    def load_state(self) -> dict:
        st = self.read_json(self.dir / "state.json", None, backup_corrupt=True)
        empty = {"schema": SCHEMA, "decisions": {}}
        if st is None:
            return empty
        if st.get("schema") != SCHEMA or not isinstance(st.get("decisions"), dict):
            with contextlib.suppress(OSError):
                os.replace(self.dir / "state.json", self.dir / f"state.json.corrupt-{self.now().strftime('%Y%m%dT%H%M%S')}")
            print("WARNING: state.json has unknown schema; backed up, starting empty", file=sys.stderr)
            return empty
        return st

    def log_run(self, cmd: str, counts: dict, errors: list, started: float) -> None:
        line = json.dumps({"ts": self.now().isoformat(timespec="seconds"), "cmd": cmd, "counts": counts,
                           "errors": [sanitize(e, 160) for e in errors][:10],
                           "secs": round(time.monotonic() - started, 1)}, sort_keys=True)
        with contextlib.suppress(OSError):
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.dir / "runs.log", "a") as f:
                f.write(line + "\n")

    # ---------------------------------------------------------------- scan
    def list_prs(self):
        fields = "number,title,author,headRefName,headRefOid,updatedAt,isDraft,isCrossRepository,baseRefName"
        rc, out, err, kind = self.gh(["pr", "list", "--state", "open", "--base", BASE, "--limit", "100", "--json", fields])
        if rc != 0:
            return None, kind or "error", sanitize(err, 200)
        try:
            data = json.loads(out)
            assert isinstance(data, list)
        except (ValueError, AssertionError):
            return None, "error", "unparseable gh output"
        return data, None, ""

    def normalize(self, raw: dict):
        """Untrusted dict -> clean record, or None if unusable / not for the base branch."""
        try:
            n = as_pr_number(raw.get("number"))
        except (ValueError, TypeError):
            return None
        if raw.get("baseRefName", BASE) != BASE:
            return None
        sha = str(raw.get("headRefOid") or "")
        author = raw.get("author") or {}
        return {"number": n, "title": sanitize(raw.get("title")), "author": sanitize(author.get("login") if isinstance(author, dict) else author, 60),
                "branch": sanitize(raw.get("headRefName"), 120), "head": sha if SHA_RE.match(sha) else "",
                "updated": sanitize(raw.get("updatedAt"), 40), "draft": bool(raw.get("isDraft")), "fork": bool(raw.get("isCrossRepository"))}

    def local_sha(self, ref: str) -> str:
        rc, out, _, _ = self.git(["rev-parse", "--verify", "-q", ref])
        return out.strip() if rc == 0 else ""

    def fetch_pr(self, n: int, head: str):
        ref = f"refs/pr/{n}"
        if head and self.local_sha(ref) == head:
            return None  # unchanged: skip refetch
        rc, _, err, kind = self.git(["fetch", "--quiet", "origin", f"+pull/{n}/head:{ref}"], retries=1)
        return None if rc == 0 else f"fetch {kind}: {sanitize(err, 120)}"

    def lines(self, argv_git, cap=MAX_FILES):
        rc, out, err, kind = self.git(argv_git)
        if rc != 0:
            raise RuntimeError(f"{argv_git[0]} {kind}")
        return out.splitlines()[:cap]

    def diff_files(self, mb: str, ref: str):
        files, binary = [], []
        for ln in self.lines(["diff", "--numstat", mb, ref]):
            parts = ln.split("\t", 2)
            if len(parts) == 3:
                files.append(sanitize(parts[2], 200))
                if parts[0] == "-":
                    binary.append(files[-1])
        return files, binary

    def analyze(self, n: int) -> dict:
        ref = f"refs/pr/{n}"
        rc, out, _, _ = self.git(["merge-base", BASE, ref])
        mb = out.strip()
        if rc != 0 or not SHA_RE.match(mb):
            raise RuntimeError("head unreachable or no merge-base")
        files, binary = self.diff_files(mb, ref)
        ahead = int(self.lines(["rev-list", "--count", f"{BASE}..{ref}"])[0])
        behind = int(self.lines(["rev-list", "--count", f"{ref}..{BASE}"])[0])
        cherry = self.lines(["cherry", BASE, ref], cap=2000)
        rc, _, _, _ = self.git(["merge-tree", "--write-tree", BASE, ref], retries=0)
        return {"merge_base": mb, "files": files, "files_capped": len(files) >= MAX_FILES, "binary": binary,
                "ahead": ahead, "behind": behind, "clean_merge": rc == 0,
                "patches_present": sum(1 for c in cherry if c.startswith("-")), "patches_total": len(cherry),
                "already_in_base": bool(cherry) and all(c.startswith("-") for c in cherry),
                **classify_files(files)}

    def scan_one(self, rec: dict, prev: dict) -> dict:
        """Isolated per-PR work: any failure is recorded against this PR only."""
        n = rec["number"]
        out = dict(rec, error=None)
        try:
            if not rec["head"]:
                raise RuntimeError("no head sha reported")
            ferr = self.fetch_pr(n, rec["head"])
            if ferr:
                raise RuntimeError(ferr)
            out.update(self.analyze(n))
        except (RuntimeError, ValueError, PermissionError, OSError) as e:
            out["error"] = sanitize(e, 200)
            self.errors.append(f"PR #{n}: {out['error']}")
            old = prev.get(str(n))
            if old and old.get("head") == rec["head"]:
                out = dict(old, error=out["error"], stale=True)
        return out

    def cmd_scan(self) -> int:
        t0 = time.monotonic()
        self.errors = []
        with contextlib.suppress(OSError):
            self.sweep_stale()
        raw, kind, detail = self.list_prs()
        if raw is None:
            msg = f"scan failed ({kind}): {detail}"
            print(f"WARNING: PR intake {msg}; keeping last successful scan (fail-open)", file=sys.stderr)
            self.note_failure(msg)
            self.log_run("scan", {"ok": 0}, [msg], t0)
            return 0
        recs = [r for r in (self.normalize(x) for x in raw) if r]
        prev = (self.read_json(self.dir / "prs.json", {}) or {}).get("prs", {})
        prs = {str(r["number"]): self.scan_one(r, prev) for r in recs}
        data = {"schema": SCHEMA, "generated_at": self.now().isoformat(timespec="seconds"), "prs": prs}
        try:
            with self.lock():
                self.write_atomic(self.dir / "prs.json", data)
                self.write_atomic(self.dir / "last_scan_error.json", {})
                self.write_report(data)
        except (LockTimeout, OSError) as e:
            self.errors.append(f"state write: {e}")
        self.log_run("scan", {"prs": len(prs), "errors": len(self.errors)}, self.errors, t0)
        print(f"PR intake scan: {len(prs)} open PR(s), {len(self.errors)} per-PR error(s)")
        return 0

    def note_failure(self, msg: str) -> None:
        with contextlib.suppress(OSError, LockTimeout):
            with self.lock():
                self.write_atomic(self.dir / "last_scan_error.json", {"at": self.now().isoformat(timespec="seconds"), "error": msg})

    def write_report(self, data: dict) -> None:
        stamp = data["generated_at"]
        out = [f"# PR intake report", f"Generated {stamp} (fresh scan, not from cache). Verdicts are placeholders until `decide`.", ""]
        for n, p in sorted(data["prs"].items(), key=lambda kv: int(kv[0])):
            out += [f"## PR #{n}: {p['title']}",
                    f"- author: {p['author']}  branch: {p['branch']}  head: {p['head'][:10]}  updated: {p['updated']}"
                    + ("  DRAFT (not blocking)" if p["draft"] else "") + ("  FORK" if p["fork"] else "")]
            if p.get("error"):
                out.append(f"- ERROR: {p['error']}" + ("  (showing previous analysis)" if p.get("stale") else ""))
            if "ahead" in p:
                out += [f"- ahead {p['ahead']} / behind {p['behind']} {BASE}; clean merge: {p['clean_merge']}",
                        f"- patches already in {BASE}: {p['patches_present']}/{p['patches_total']}"
                        + ("  ALL PRESENT" if p["already_in_base"] else ""),
                        f"- files ({len(p['files'])}{'+' if p['files_capped'] else ''}); tests changed: {len(p['tests'])}; binary: {len(p['binary'])}"]
                out += [f"  - {f}" for f in p["files"][:60]]
            out += ["- verdict: _pending operator review_", ""]
        path = self.dir / f"report-{stamp[:10]}.md"
        path.write_text("\n".join(out))

    # ---------------------------------------------------------------- decide / check / status
    def cmd_decide(self, n: int, verdict: str, note: str) -> int:
        if verdict not in VERDICTS:
            print(f"verdict must be one of {', '.join(VERDICTS)}", file=sys.stderr)
            return 2
        prs = (self.read_json(self.dir / "prs.json", {}) or {}).get("prs", {})
        head = (prs.get(str(n)) or {}).get("head") or self.local_sha(f"refs/pr/{n}")
        if not head:
            print(f"PR #{n} unknown: run `scan` first", file=sys.stderr)
            return 2
        entry = {"verdict": verdict, "note": sanitize(note, 500), "at": self.now().isoformat(timespec="seconds"), "head": head}
        with self.lock():
            st = self.load_state()
            st["decisions"][f"{n}@{head}"] = entry
            self.write_atomic(self.dir / "state.json", st)
            with open(self.dir / "decisions.log", "a") as f:
                f.write(json.dumps(dict(entry, pr=n), sort_keys=True) + "\n")
        print(f"recorded PR #{n} {verdict} @ {head[:10]}")
        return 0

    def snapshot(self):
        """(prs dict, generated_at datetime|None). Falls back to the last successful scan."""
        data = self.read_json(self.dir / "prs.json", None)
        if not data or "prs" not in data:
            return None, None
        try:
            return data["prs"], dt.datetime.fromisoformat(data["generated_at"])
        except (KeyError, ValueError):
            return data["prs"], None

    def undecided(self, prs: dict) -> list:
        dec = self.load_state()["decisions"]
        return [p for p in prs.values() if not p.get("draft") and f"{p['number']}@{p['head']}" not in dec]

    def cmd_check(self) -> int:
        prs, at = self.snapshot()
        if prs is None:
            print("WARNING: PR intake has no prior scan (offline or never run); not blocking. Run `scan` when online.", file=sys.stderr)
            return 0
        err = self.read_json(self.dir / "last_scan_error.json", {}) or {}
        age = f"{int((self.now() - at).total_seconds() // 60)} min old" if at else "age unknown"
        if err.get("error"):
            print(f"WARNING: last scan failed ({err['error']}); using cached scan, {age}", file=sys.stderr)
        todo = self.undecided(prs)
        print(f"undecided: {len(todo)}  (scan {age})")
        for p in todo:
            print(f"  #{p['number']} {p['title']} [{p['author']}] behind {p.get('behind', '?')}")
        return 3 if todo else 0

    def cmd_status(self) -> int:
        prs, at = self.snapshot()
        if prs is None:
            print("no scan yet")
            return 0
        dec = self.load_state()["decisions"]
        for p in sorted(prs.values(), key=lambda x: x["number"]):
            d = dec.get(f"{p['number']}@{p['head']}")
            tag = d["verdict"] if d else ("DRAFT" if p.get("draft") else "UNDECIDED")
            print(f"#{p['number']:<5} {tag:<18} {p['author']:<14} behind {p.get('behind', '?'):<5} {p['title']}"
                  + (f"  [error: {p['error']}]" if p.get("error") else ""))
        return 0

    # ---------------------------------------------------------------- probe
    def sweep_stale(self) -> None:
        cutoff = time.time() - STALE_PROBE_SECS
        for d in glob.glob(str(self.tmp_root / "pr_probe_*")):
            with contextlib.suppress(OSError):
                if os.path.getmtime(d) < cutoff:
                    self.git(["worktree", "remove", "--force", d])
                    shutil.rmtree(d, ignore_errors=True)
        self.git(["worktree", "prune"])

    def probe_env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if not SENSITIVE_ENV.search(k)}
        env.update(PYTEST_RUNNING="1", GIT_TERMINAL_PROMPT="0")
        return env

    def cmd_probe(self, n: int) -> int:
        prs = (self.read_json(self.dir / "prs.json", {}) or {}).get("prs", {})
        p = prs.get(str(n))
        ref = f"refs/pr/{n}"
        if not p or not self.local_sha(ref):
            print(f"PR #{n} not scanned (or head unreachable): run `scan`", file=sys.stderr)
            return 2
        lines = [f"# Probe PR #{n} @ {p['head'][:10]} ({self.now().isoformat(timespec='seconds')})"]
        tests = [f for f in p.get("backend_tests", []) if TESTFILE_RE.match(f)]
        lines += self.probe_tests(n, ref, p, tests) if tests else [self.no_backend_note(p)]
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / f"probe-{n}.md").write_text("\n".join(lines) + "\n")
        print("\n".join(lines))
        return 0

    @staticmethod
    def no_backend_note(p: dict) -> str:
        fe = [f for f in p.get("tests", []) if f.startswith("frontend/")]
        return "no backend test files in this PR" + (f"; frontend tests listed, needs manual probe: {fe}" if fe else "")

    def probe_tests(self, n, ref, p, tests) -> list:
        wt = Path(tempfile.mkdtemp(prefix="pr_probe_", dir=self.tmp_root))
        added = False
        try:
            rc, _, err, kind = self.git(["worktree", "add", "--detach", str(wt / "w"), BASE])
            added = rc == 0
            if not added:
                return [f"worktree failed ({kind}): {sanitize(err, 160)}"]
            w = wt / "w"
            venv = self.repo / "venv"
            if venv.exists():
                os.symlink(venv, w / "venv")  # ONLY venv; never secrets
            rc, _, err, kind = self.git(["checkout", ref, "--", *tests], cwd=w)
            if rc != 0:
                return [f"checkout of PR test files failed ({kind}): {sanitize(err, 160)}"]
            return [self.run_one_test(w, t) for t in tests]
        finally:
            if added:
                self.git(["worktree", "remove", "--force", str(wt / "w")])
            shutil.rmtree(wt, ignore_errors=True)
            self.git(["worktree", "prune"])

    def run_one_test(self, w: Path, t: str) -> str:
        py = w / "venv" / "bin" / "pytest"
        rc, out, err, kind = self.call([str(py), "-q", "--tb=line", "-p", "no:cacheprovider", t], PYTEST_TIMEOUT, 0,
                                       env=self.probe_env(), cwd=w)
        tail = sanitize((out.strip().splitlines() or [err])[-1], 160)
        if rc == 0:
            return f"- PASS {t}: {tail} (already addressed on our tree)"
        return f"- FAIL {t}: rc={rc} {kind or ''} {tail} (bug probably still present, or PR needs porting)"


def main(argv=None, intake=None) -> int:
    ap = argparse.ArgumentParser(prog="pr_intake")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("scan", "check", "status"):
        sub.add_parser(c)
    sub.add_parser("probe").add_argument("n")
    d = sub.add_parser("decide")
    d.add_argument("n")
    d.add_argument("verdict")
    d.add_argument("--note", default="")
    a = ap.parse_args(argv)
    it = intake or Intake()
    try:
        if a.cmd == "scan":
            return it.cmd_scan()
        if a.cmd == "check":
            return it.cmd_check()
        if a.cmd == "status":
            return it.cmd_status()
        n = as_pr_number(a.n)
        return it.cmd_probe(n) if a.cmd == "probe" else it.cmd_decide(n, a.verdict, a.note)
    except ValueError as e:
        print(f"bad argument: {sanitize(e)}", file=sys.stderr)
        return 2
    except LockTimeout:
        print("WARNING: PR intake state lock busy; try again", file=sys.stderr)
        return 0 if a.cmd in ("scan", "check") else 2


if __name__ == "__main__":
    sys.exit(main())
