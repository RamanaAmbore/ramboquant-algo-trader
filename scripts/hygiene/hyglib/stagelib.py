"""Stage implementations. Each stage_* takes a Stage context and returns a result dict
{stage,status,duration,counts,findings_new,...}. Stage scripts in scripts/hygiene/stages/ are thin wrappers
so every stage is independently runnable:  python scripts/hygiene/stages/scan.py [--dry-run]."""
from __future__ import annotations

import base64
import datetime as _dt
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import core, scan, similar, standing

REPO = core.REPO
HYG = REPO / ".claude" / ".hygiene"
SCRIPTS = REPO / "scripts" / "hygiene"
APP_VENV = REPO / "venv" / "bin"
TMP = Path(os.environ.get("TMPDIR", "/tmp"))
DEAD_PROXY = "http://127.0.0.1:9"


class Stage:
    def __init__(self, name, dry=False):
        self.name = name
        self.dry = dry
        self.root = Path(os.environ.get("HYGIENE_ROOT", REPO))
        self.hyg = Path(os.environ.get("HYGIENE_DIR", HYG))
        self.date = os.environ.get("HYGIENE_DATE") or core.ist_date()
        self.force = os.environ.get("HYGIENE_FORCE") == "1"
        self.cfg = core.load_config(SCRIPTS / "hygiene.yaml")
        self.dir = self.hyg / self.date
        self.t0 = time.time()
        self.sink = []

    # ---- state helpers
    @property
    def state(self):
        return core.read_json(core.state_path(self.hyg, self.date), {}) or {}

    def set_state(self, **kv):
        st = self.state or core.new_state(self.date)
        st.update(kv)
        core.write_json(core.state_path(self.hyg, self.date), st)

    def result(self, status, counts=None, findings_new=0, **extra):
        return {"stage": self.name, "status": status, "duration": round(time.time() - self.t0), "counts": counts or {},
                "findings_new": findings_new, **extra}

    def sh(self, cmd, timeout=600, cwd=None, env=None, retries=2):
        e = dict(os.environ, **(env or {}))
        e.setdefault("CI", "1")
        return core.run_cmd(cmd, timeout, retries=retries, cwd=cwd or self.root, env=e)[:3]

    # ---- children tracking (so the EXIT trap kills only what we started)
    def spawn(self, cmd, cwd, env, logfile):
        self.dir.mkdir(parents=True, exist_ok=True)
        lf = open(logfile, "w")
        p = subprocess.Popen(cmd, cwd=cwd, env=dict(os.environ, **env), stdout=lf, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True)
        with open(self.dir / "children.pids", "a") as f:
            f.write(f"{p.pid}\n")
        return p

    def kill(self, p):
        try:
            os.killpg(p.pid, signal.SIGTERM)   # start_new_session=True => pgid == pid, even after the leader exits
            time.sleep(1)
            os.killpg(p.pid, signal.SIGKILL)
        except Exception:
            pass

    # ---- worktree
    @property
    def branch(self):
        return f"hygiene/{self.date}"

    def wt(self):
        w = self.state.get("worktree")
        if w and Path(w).exists():
            return Path(w)
        d = Path(tempfile.mkdtemp(prefix=f"hygiene_wt_{self.date}_", dir=TMP)).resolve() / "wt"
        g = ["git", "-C", str(self.root)]
        exists = subprocess.run(g + ["rev-parse", "--verify", "-q", self.branch], capture_output=True).returncode == 0
        cmd = g + ["worktree", "add", str(d), self.branch] if exists else g + ["worktree", "add", "-b", self.branch, str(d), "workshop"]
        rc, _, err = self.sh(cmd, 120)
        if rc != 0:
            raise RuntimeError(f"worktree add failed: {err[-200:]}")
        nm = self.root / "frontend" / "node_modules"
        if nm.exists() and not (d / "frontend" / "node_modules").exists():
            os.symlink(nm, d / "frontend" / "node_modules")
        auth = self.root / "frontend/e2e/.auth"
        if auth.exists():
            shutil.copytree(auth, d / "frontend/e2e/.auth", dirs_exist_ok=True)
        sec = self.root / "backend/config/secrets.yaml"  # needed by pytest only; gitignored; deleted on cleanup
        if sec.exists():
            shutil.copy(sec, d / "backend/config/secrets.yaml")
        self.set_state(worktree=str(d), branch=self.branch)
        return d


def remove_worktree(root, state):
    w = state.get("worktree")
    if not w:
        return
    sec = Path(w) / "backend/config/secrets.yaml"
    sec.unlink(missing_ok=True)
    subprocess.run(["git", "-C", str(root), "worktree", "remove", "--force", w], capture_output=True)
    shutil.rmtree(Path(w).parent, ignore_errors=True)
    subprocess.run(["git", "-C", str(root), "worktree", "prune"], capture_output=True)
    b = state.get("branch")
    if b:  # drop the branch when it carries no commits
        ahead = subprocess.run(["git", "-C", str(root), "rev-list", "--count", f"workshop..{b}"], capture_output=True, text=True).stdout.strip()
        if ahead == "0":
            subprocess.run(["git", "-C", str(root), "branch", "-D", b], capture_output=True)


# ============================================================ 0 preflight
def stage_preflight(s):
    notes, status = [], "ok"
    free = shutil.disk_usage(s.root).free / 1e9
    if free < s.cfg["schedule"]["min_free_gb"]:
        return s.result("failed", reason=f"disk {free:.1f}GB < {s.cfg['schedule']['min_free_gb']}GB")
    for tool, path in {"app-venv-python": APP_VENV / "python", "node": shutil.which("node"), "git": shutil.which("git"),
                       "ruff": scan.PYBIN / "ruff", "vulture": scan.PYBIN / "vulture", "jscpd": scan.NODEBIN / "jscpd",
                       "knip": scan.NODEBIN / "knip"}.items():
        if not path or not Path(path).exists():
            notes.append(f"missing tool: {tool}")
            status = "failed" if tool in ("node", "git", "app-venv-python") else "degraded"
    # A sandbox hooks path in the shared repo config blocks every push from the main checkout (#46): repair it, loudly.
    hp = subprocess.run(["git", "-C", str(s.root), "config", "--local", "--get", "core.hooksPath"], capture_output=True, text=True).stdout.strip()
    if hp and Path(hp).resolve() == (SCRIPTS / "hooks").resolve():
        subprocess.run(["git", "-C", str(s.root), "config", "--local", "--unset", "core.hooksPath"], capture_output=True)
        notes.append("repaired: core.hooksPath pointed at the sandbox hooks in the shared git config (#46)")
        status = "degraded" if status == "ok" else status
    # orphans from a previous crashed run: only pids WE recorded, and only if their command still mentions hygiene
    killed = 0
    for pf in s.hyg.glob("*/children.pids"):
        for line in pf.read_text().split():
            try:
                pid = int(line)
                members = subprocess.run(["pgrep", "-g", str(pid)], capture_output=True, text=True).stdout.split()
                if members:  # the recorded leader's process group is ours (we created it): kill it as a unit
                    os.killpg(pid, signal.SIGKILL); killed += 1
            except Exception:
                pass
        pf.unlink(missing_ok=True)
    if s.dry:
        return s.result("ok", {"free_gb": int(free)}, notes=notes, dry_run=True)
    wt = s.wt() if status != "failed" else None
    return s.result(status, {"free_gb": int(free), "orphans_killed": killed}, reason="; ".join(notes) or None,
                    worktree=str(wt) if wt else None)


# ============================================================ 1 scan
def stage_scan(s):
    wt = s.wt() if not s.dry else s.root
    only = os.environ.get("HYGIENE_SCAN_ONLY")
    ws = s.state.get("weekly_scan") or (core.weekly_due(s.cfg, None, s.root)[0] if not s.dry else False)
    clean = set()
    findings, errors, tool_errors, timings = scan.run_scan(wt, s.cfg, only.split(",") if only else None, weekly=bool(ws),
                                                           log=lambda m: print(m, file=sys.stderr), clean=clean)
    base_path = s.hyg / "baseline.json"
    baseline = core.read_json(base_path)
    first = baseline is None
    if first and not s.dry:
        baseline = core.baseline_from(findings)
    if baseline is not None and not s.dry and (standing.seed_baseline(baseline, findings, clean) or first):
        core.write_json(base_path, baseline)
    new, totals = core.diff_baseline(findings, baseline or {"fingerprints": {}})
    p1_new = sum(f["n"] for f in new if f["severity"] == "P1") if not first else 0
    if not s.dry:
        core.write_json(s.dir / "findings.json", {"findings": findings, "new": [] if first else new, "totals": totals,
                                                  "errors": errors, "tool_errors": tool_errors, "timings": timings,
                                                  "first_run": first})
    status = "degraded" if errors or tool_errors else "ok"
    return s.result(status, totals, 0 if first else sum(f["n"] for f in new), p1_new=p1_new, baseline_created=first,
                    reason="; ".join(list(errors.values()) + tool_errors)[:300] or None)


# ============================================================ gates shared by cleanup / verify / tighten
def _failed_names(out: str) -> dict:
    """{"failed_tests": [...]} when pytest named failures (#59: a red night names its tests)."""
    names = re.findall(r"^(?:FAILED|ERROR) (\S+)", out, re.M)[:20]
    return {"failed_tests": names} if names else {}


def run_gates(s, wt, lite=False, scope="all"):
    """Returns (ok, details dict). Full: pytest + radon + svelte-check + vitest. Lite: vitest ratchets only.
    scope "py" runs only the Python gates (pytest, radon), "fe" only the frontend gates (svelte-check, vitest)."""
    d = {}
    fe = wt / "frontend"
    if not lite and scope != "fe":
        rc, so, se = s.sh([str(APP_VENV / "pytest"), "backend/tests/", "-q", "--tb=line", "-p", "no:cacheprovider", "--cov=backend/brokers", "--cov=backend/api"], 3600, wt, retries=0)  # full suite + coverage gates are the nightly job (release gate is affected-only)
        m = re.findall(r"(\d+) (passed|failed|error)", so.splitlines()[-1] if so.splitlines() else "")
        d["pytest"] = {"rc": rc, **{k: int(v) for v, k in m}}
        d["pytest"].update(_failed_names(so))
        rc, so, _ = s.sh([str(scan.PYBIN / "radon"), "cc", "backend/", "-s", "-n", "D"], 300, wt, retries=0)
        d["radon_D_plus"] = len([l for l in so.splitlines() if re.search(r" - [DEF] \(", l)])
    if not lite and scope != "py":
        s.sh(["npx", "svelte-kit", "sync"], 300, fe, retries=1)
        rc, so, se = s.sh(["npx", "svelte-check", "--output", "machine"], 900, fe, retries=0)
        d["svelte_check_errors"] = len(re.findall(r"^\d+ ERROR ", so, re.M))
    if scope != "py":
        rc, so, se = s.sh(["npx", "vitest", "run"], 1800, fe, retries=0)
        so = re.sub(r"\x1b\[[0-9;]*m", "", so)  # colour codes broke the count parse (passed/failed were null)
        m = re.search(r"Tests\s+(?:(\d+) failed \| )?(\d+) passed", so)
        d["vitest"] = {"rc": rc, "failed": int(m[1] or 0) if m else None, "passed": int(m[2]) if m else None}
    _bl = core.read_json(s.hyg / "baseline.json", None)
    base_radon = None if _bl is None else _bl.get("totals", {}).get("complexity", 0)
    ok = True
    if "vitest" in d:
        ok = d["vitest"]["rc"] == 0
    if not lite and "pytest" in d:
        ok = ok and d["pytest"]["rc"] == 0 and (base_radon is None or d["radon_D_plus"] <= base_radon)
    if not lite and "svelte_check_errors" in d:
        ok = ok and d["svelte_check_errors"] == 0
    return ok, d


# ============================================================ 2 cleanup
RUFF_EXCLUDES = ["__init__.py", "backend/api/background.py", "backend/api/algo/actions.py"]


def _commit(wt, s, msg, paths=None):
    unmerged = subprocess.run(["git", "-C", str(wt), "diff", "--name-only", "--diff-filter=U"], capture_output=True, text=True).stdout.split()
    if unmerged:  # `add -A` would commit the conflict markers
        raise RuntimeError(f"unmerged files, refusing to commit: {unmerged[:5]}")
    s.sh(["git", "-C", str(wt), "add", "-A"] if not paths else ["git", "-C", str(wt), "add", "--"] + paths, 60)
    r = subprocess.run(["git", "-C", str(wt), "diff", "--cached", "--quiet"])
    if r.returncode == 0:
        return None
    s.sh(["git", "-C", str(wt), "commit", "-q", "-m", msg], 60)
    return subprocess.run(["git", "-C", str(wt), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()


def _reexport_findings(s, wt, ex):
    """F401 findings whose name another file reaches through this module (facade re-export, patch target): (file, row, name)."""
    import json as _json
    wt = Path(wt).resolve()   # ruff prints real paths; macOS TMPDIR is a /var -> /private/var link
    cmd = [str(scan.PYBIN / "ruff"), "check", "--select", "F401", "--output-format", "json", "--no-cache", "--isolated",
           "--extend-exclude", ex, "backend/api", "backend/shared", "backend/brokers", "scripts"]
    rc, so, _ = s.sh(cmd, 300, wt, retries=0)
    try:
        found = _json.loads(so or "[]")
    except ValueError:
        return []
    texts = {p: p.read_text(errors="ignore") for d in ("backend", "scripts") for p in (wt / d).rglob("*.py")}
    out = []
    for f in found:
        path = Path(f["filename"]).resolve()
        name = (f.get("message") or "").split("`")[1].split(".")[-1] if "`" in (f.get("message") or "") else ""
        rel = path.relative_to(wt).with_suffix("")
        base = re.compile(rf"\b{re.escape(rel.parts[-1])}\b")
        pat = re.compile(rf"\b{re.escape(name)}\b") if name else None
        if pat and any(p != path and base.search(t) and pat.search(t) for p, t in texts.items()):
            out.append((path, f["location"]["row"]))
    return out


def cleanup_ruff(s, wt):
    ex = ",".join(RUFF_EXCLUDES + s.cfg.get("cleanup", {}).get("ruff_exclude", []))
    # A re-exported or patched name is intentional: mark it `# noqa: F401` (stays, stops being a finding) instead of deleting it.
    for path, row in _reexport_findings(s, wt, ex):
        lines = path.read_text().splitlines(keepends=True)
        cur = lines[row - 1].rstrip("\n")
        m = re.search(r"#\s*noqa(?::\s*([A-Z0-9, ]+))?\s*$", cur)
        if m and not m[1]:
            continue  # bare noqa already suppresses everything
        if m and "F401" in m[1]:
            continue
        lines[row - 1] = (cur[:m.end(1)].rstrip() + ",F401" if m else cur + "  # noqa: F401") + "\n"
        path.write_text("".join(lines))
    s.sh([str(scan.PYBIN / "ruff"), "check", "--select", "F401,F841", "--fix", "--unsafe-fixes", "--no-cache", "--isolated",
          "--extend-exclude", ex, "backend/api", "backend/shared", "backend/brokers", "scripts"], 300, wt, retries=0)
    return _commit(wt, s, "chore(hygiene): remove unused imports/variables (ruff F401,F841); re-exports marked noqa")


def swap_tokens_in(text, vals):
    """Replace byte-identical hex literals inside <style> with the single token that holds that exact value."""
    def style_sub(m):
        body = m[2]
        def decl(dm):
            lit = dm[3]
            toks = vals.get(lit.lower())
            if toks and len(set(toks)) == 1:
                return f"{dm[1]}{dm[2]}var({toks[0]}){dm[4]}"
            return dm[0]
        body = re.sub(r"((?:^|[;{\s])(?:color|background(?:-color)?|border(?:-(?:top|right|bottom|left))?-color|fill|stroke)\s*)(:\s*)(#[0-9a-fA-F]{3,8})(\s*[;}])", decl, body, flags=re.M)
        return m[1] + body + m[3]
    return re.sub(r"(<style[^>]*>)([\s\S]*?)(</style>)", style_sub, text)


def _drop_overridden(vals, src):
    """Drop literals whose token is re-declared outside app.css (theme override): var() would change colour there."""
    redeclared = set()
    for p in src.rglob("*"):
        if p.suffix in (".svelte", ".css") and p != src / "app.css":
            redeclared.update(re.findall(r"(--[\w-]+)\s*:", p.read_text()))
    return {lit: toks for lit, toks in vals.items() if not redeclared.intersection(toks)}


def cleanup_tokens(s, wt):
    css = (wt / "frontend/src/app.css").read_text()
    vals = {}
    for m in re.finditer(r"^\s*(--[\w-]+)\s*:\s*(#[0-9a-fA-F]{3,8})\s*;", css, re.M):
        vals.setdefault(m[2].lower(), []).append(m[1])
    vals = _drop_overridden(vals, wt / "frontend/src")
    n = 0
    for p in (wt / "frontend/src").rglob("*.svelte"):
        rel = str(p.relative_to(wt))
        if "(public)" in rel:
            continue
        t = p.read_text()
        if "pub-viewport" in t or "cream" in t:
            continue
        nt = swap_tokens_in(t, vals)
        if nt != t:
            p.write_text(nt); n += 1
    return _commit(wt, s, f"chore(hygiene): swap {n} byte-identical colour literals for existing tokens") if n else None


def remove_unused_selector(text, line_no):
    """Remove the single rule block starting at 1-based line_no when it is `.cls { ... }` with no nested braces."""
    lines = text.split("\n")
    i = line_no - 1
    if i >= len(lines) or not re.match(r"\s*\.[\w-]+\s*\{", lines[i]):
        return text
    j = i
    depth = 0
    while j < len(lines):
        depth += lines[j].count("{") - lines[j].count("}")
        if depth == 0:
            break
        j += 1
    block = "\n".join(lines[i:j + 1])
    if j >= len(lines) or block.count("{") != 1:
        return text
    return "\n".join(lines[:i] + lines[j + 1:])


def cleanup_dead_css(s, wt):
    fe = wt / "frontend"
    rc, so, se = s.sh(["npx", "svelte-check", "--output", "machine"], 900, fe, retries=0)
    hits = {}
    for ln in so.splitlines():
        m = re.match(r'\d+ WARNING "([^"]+)" (\d+):\d+ "Unused CSS selector', ln)
        if m:
            hits.setdefault(m[1], []).append(int(m[2]))
    n = 0
    for rel, lns in hits.items():
        p = fe / rel
        if not p.exists():
            continue
        t = p.read_text()
        for ln in sorted(lns, reverse=True):
            nt = remove_unused_selector(t, ln)
            n += nt != t
            t = nt
        p.write_text(t)
    return _commit(wt, s, f"chore(hygiene): remove {n} CSS rules svelte-check reports unused") if n else None


def stage_cleanup(s):
    if s.dry:
        return s.result("ok", dry_run=True, plan="ruff F401/F841 | dead CSS (svelte-check unused) | identical-colour token swaps; one commit per kind; revert a kind that turns gates red")
    wt = s.wt()
    commits, reverted, gates = {}, [], {}
    # One kind at a time, gated by the checks its files can affect, so a red kind never drags a good one down with it.
    for kind, fn, scope in (("ruff", cleanup_ruff, "py"), ("dead_css", cleanup_dead_css, "fe"), ("tokens", cleanup_tokens, "fe")):
        h = fn(s, wt)
        if not h:
            continue
        commits[kind] = h
        ok, gates[kind] = run_gates(s, wt, scope=scope)
        if not ok:
            s.sh(["git", "-C", str(wt), "revert", "--no-edit", h], 60)
            reverted.append(kind)
    if commits:
        core.write_json(s.dir / "cleanup.json", {"commits": commits, "reverted": reverted, "gates": gates})
    return s.result("degraded" if reverted else "ok", {"commits": len(commits), "reverted": len(reverted)},
                    reason=f"reverted kinds (gates red): {reverted}" if reverted else None, commit_kinds=list(commits))


# ============================================================ 3 verify
def stage_verify(s):
    lite = (s.state.get("stages", {}) or {}).get("verify", {}).get("lite") or os.environ.get("HYGIENE_PLAN", "").find('"verify": "run:lite"') >= 0
    if s.dry:
        return s.result("ok", dry_run=True, plan="pytest backend/tests + radon -n D + svelte-check + vitest" + (" (lite)" if lite else ""))
    wt = s.wt()
    ok, d = run_gates(s, wt, lite=bool(lite))
    core.write_json(s.dir / "verify.json", d)
    return s.result("ok" if ok else "failed", {k: (v if isinstance(v, int) else v.get("passed", 0) if isinstance(v, dict) else 0) for k, v in d.items()},
                    reason=None if ok else f"gates red: {json.dumps(d)[:300]}", details=d)


# ============================================================ 4 e2e
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def free_port():
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        return so.getsockname()[1]


def stub_auth(wt):
    """Synthetic token for global-setup: the API proxy is dead, so a login cannot work and every call is mocked.
    Unsigned and accepted by nothing; a cache older than 20h made the whole suite die with `Auth failed 500` (#59)."""
    user = os.environ.get("PLAYWRIGHT_USER", "rambo")
    claims = {"sub": user, "role": "admin", "display_name": user, "exp": int(time.time()) + 86400}
    token = ".".join(base64.urlsafe_b64encode(json.dumps(x).encode()).decode().rstrip("=")
                     for x in ({"alg": "none"}, claims, "stub"))
    state = wt / "frontend/e2e/.auth/state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"token": token, "user": user, "role": "admin", "display_name": user,
                                 "cached_at": _dt.datetime.now(_dt.timezone.utc).isoformat()}))


def report_health(report):
    """(tests executed, first report-level error or ""). A missing/unreadable report executed nothing."""
    j = core.read_json(report, {}) or {}
    st = j.get("stats") or {}
    ran = sum(st.get(k, 0) for k in ("expected", "unexpected", "flaky"))
    errs = j.get("errors") or []
    msg = str(errs[0].get("message", "error")) if errs else ""
    return ran, core.mask_text(" ".join(ANSI_RE.sub("", msg).split()))[:200]


def _run_group(s, cmd, cwd, env, timeout):
    """Run a command in its own process group so a timeout takes its children with it. 124 = timed out."""
    p = s.spawn(cmd, cwd, env, os.devnull)
    try:
        return p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124
    finally:
        s.kill(p)


def run_playwright(s, wt, report, specs=(), timeout=None):
    """Fresh vite on a free port with a DEAD API proxy so an unmocked /api call fails loudly instead of reaching
    the live dev backend/brokers. `timeout` (seconds) kills the whole run (rc 124). Returns (rc, vite_log_path)."""
    stub_auth(wt)
    report.unlink(missing_ok=True)  # a resumed attempt must not read the previous report
    port = free_port()
    s.dir.mkdir(parents=True, exist_ok=True)
    vlog = s.dir / f"vite_{port}.log"
    env = {"VITE_CACHE_DIR": str(TMP / f"vite_cache_hyg_{port}"), "E2E_API_TARGET": DEAD_PROXY}
    vite = s.spawn(["npx", "vite", "dev", "--port", str(port), "--strictPort"], wt / "frontend", env, vlog)
    try:
        for _ in range(90):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close(); break
            except OSError:
                time.sleep(1)
        workers = os.environ.get("E2E_WORKERS", "2")
        report.parent.mkdir(parents=True, exist_ok=True)
        e = dict(os.environ, PLAYWRIGHT_BASE_URL=f"http://localhost:{port}", PLAYWRIGHT_JSON_OUTPUT_NAME=str(report),
                 E2E_API_TARGET=DEAD_PROXY, CI="")
        cmd = ["npx", "playwright", "test", *specs, "--project=chromium-desktop", "--project=mobile-portrait",
               f"--workers={workers}", "--reporter=json", f"--output={TMP}/pw_out_hyg_{port}"]
        rc = _run_group(s, cmd, wt / "frontend", e, timeout)
    finally:
        s.kill(vite)
    return rc, vlog


def unmocked_endpoints(vlog):
    try:
        t = ANSI_RE.sub("", vlog.read_text(errors="replace"))
    except Exception:
        return []
    return sorted(set(re.findall(r"http proxy error: (/api[^\s]*?)(?:\?|\s|$)", t)) | set(re.findall(r"\[vite\] http proxy error:?\s*(/\S+)", t)))


def stage_e2e(s):
    summ = REPO / "frontend/e2e/nightly-summary.mjs"
    if s.dry:
        return s.result("ok", dry_run=True, plan=f"worktree {s.branch}; vite with E2E_API_TARGET={DEAD_PROXY}; full suite desktop+mobile-portrait workers=2; node {summ.name}; unmocked-api attribution")
    wt = s.wt()
    head = subprocess.run(["git", "-C", str(wt), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    report = s.hyg / "e2e" / f"{s.date}.report.json"
    rc, vlog = run_playwright(s, wt, report)
    if not report.exists() or report.stat().st_size == 0:
        return s.result("failed", reason="full suite produced no report")
    ran, error = report_health(report)
    if not ran:  # no summary: it would empty the queue and record a 0/0 night
        return s.result("failed", reason=f"full suite ran no tests: {error or 'no error in report'}")
    qfile = s.hyg / "e2e" / "queue.json"
    before = core.read_json(qfile, []) or []
    out = subprocess.run(["node", str(summ), "--report", str(report), "--date", s.date, "--commit", head, "--dir", str(s.hyg / "e2e"),
                          "--log", str(s.dir / "e2e-log.md")], capture_output=True, text=True).stdout
    if error:  # partial run: a spec that did not load is not a spec that passed
        now_q = core.read_json(qfile, []) or []
        have = {q.get("spec") for q in now_q}
        core.write_json(qfile, now_q + [q for q in before if q.get("spec") not in have])
    summary = core.read_json(s.hyg / "e2e" / f"{s.date}.json", {}) or {}
    eps = unmocked_endpoints(vlog)
    unm = []
    if eps:
        failed = [q.get("spec") for q in core.read_json(s.hyg / "e2e" / "queue.json", []) or []]
        # Approximate attribution: the proxy log has no spec context, so failed specs are listed WITH the
        # endpoint set rather than one-to-one. A solo re-run of a spec confirms it.
        unm = [{"spec": sp, "endpoints": eps, "attribution": "approximate"} for sp in failed]
    core.write_json(s.dir / "unmocked-api.json", {"endpoints": eps, "specs": unm})
    counts = summary.get("counts", {})
    queue = core.read_json(s.hyg / "e2e" / "queue.json", []) or []
    return s.result("degraded" if error else "ok", counts, reason=f"report errors: {error}" if error else None, summary=f"{counts.get('passed', '?')} passed / {counts.get('failed', '?')} failed",
                    queue=len(queue), unmocked_api_endpoints=eps, increased="INCREASED" in out)


# ============================================================ claude sessions (sandboxed)
def claude_auth_ok(timeout=60):
    try:
        p = subprocess.run(["claude", "-p", "reply OK", "--output-format", "json", "--max-turns", "1"], capture_output=True,
                           text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        j = json.loads(p.stdout or "{}")
        if p.returncode == 0 and not j.get("is_error") and j.get("terminal_reason") != "api_error" and "OK" in str(j.get("result", "")):
            return True, ""
        return False, (j.get("result") or j.get("terminal_reason") or p.stderr or "claude error")[:120]
    except Exception as e:
        return False, f"{type(e).__name__}"


def claude_auth_ok_cfg(cfg):
    return lambda: claude_auth_ok(cfg["claude"]["auth_check_timeout_s"])


def sandbox_env(s, wt, extra=None):
    hooks = SCRIPTS / "hooks"
    # Per-process only: `git config` would write the repository-wide config shared with the main checkout (#46).
    env = dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.hooksPath", GIT_CONFIG_VALUE_0=str(hooks), HYGIENE_NO_PUSH="1", HYGIENE_WORKTREE=str(wt), HYGIENE_BRANCH=s.branch, HYGIENE_E2E_DIR=str(s.hyg / "e2e"),
               HYGIENE_DATE=s.date, PATH=f"{SCRIPTS / 'shims'}:{os.environ.get('PATH', '')}")
    env.update(extra or {})
    return env


def _communicate(s, p, timeout):
    """stdout of a session. On timeout the whole process group dies, so nothing keeps editing the worktree."""
    try:
        return p.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        s.kill(p)
        try:
            p.communicate(timeout=10)
        except Exception:
            pass
        raise


def claude_session(s, wt, prompt, timeout_min=None, branch=None, extra=None):
    cl = s.cfg["claude"]
    tmo = (timeout_min or cl["session_timeout_min"]) * 60
    t0 = time.time()
    try:
        p = subprocess.Popen(["claude", "-p", prompt, "--permission-mode", "bypassPermissions", "--add-dir", str(wt),
                              "--max-turns", str(cl["max_turns"]), "--output-format", "json"], cwd=wt, env=sandbox_env(s, wt, dict(extra or {}, **({"HYGIENE_BRANCH": branch} if branch else {}))),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL, start_new_session=True)
        s.dir.mkdir(parents=True, exist_ok=True)
        with open(s.dir / "children.pids", "a") as f:
            f.write(f"{p.pid}\n")
        j = json.loads(_communicate(s, p, tmo) or "{}")
        sess = {"prompt": prompt[:40], "seconds": round(time.time() - t0), "cost_usd": j.get("total_cost_usd"), "turns": j.get("num_turns"),
                "is_error": bool(j.get("is_error") or p.returncode)}
    except subprocess.TimeoutExpired:
        sess = {"prompt": prompt[:40], "seconds": tmo, "timeout": True, "cost_usd": None}
    except Exception as e:
        sess = {"prompt": prompt[:40], "error": type(e).__name__}
    st = s.state
    st.setdefault("claude", {"sessions": []})["sessions"].append(sess)
    core.write_json(core.state_path(s.hyg, s.date), st)
    return sess


# ============================================================ 5 fix
VERIFY_ALLOWANCE_MIN, MIN_SESSION_MIN = 15, 10


def guard_branch(s, wt, base):
    """Assertion-count guard on the NET change (base..HEAD) of every spec the fix commits touched. A violating spec is
    restored to `base` in a new commit. Never `git revert`: a later commit on the same file made it conflict (#59)."""
    git = ["git", "-C", str(wt)]
    files = subprocess.run(git + ["diff", "--name-only", "--no-renames", base, "HEAD"], capture_output=True, text=True).stdout.split("\n")
    just = core.read_json(s.dir / "justified_deletes.json", {}) or {}
    reverted = []
    for f in files:
        if not (f.startswith("frontend/e2e/") and f.endswith(".spec.js")):
            continue
        before = subprocess.run(git + ["show", f"{base}:{f}"], capture_output=True, text=True)
        if before.returncode != 0:
            continue  # new spec: nothing to lose
        after = subprocess.run(git + ["show", f"HEAD:{f}"], capture_output=True, text=True)
        ok, why = core.assertion_guard(before.stdout, after.stdout if after.returncode == 0 else None, f in just)
        if not ok:
            s.sh(git + ["checkout", base, "--", f], 60)
            _commit(wt, s, f"revert(hygiene): restore {Path(f).name}; {why}", [f])
            reverted.append({"spec": f, "why": why})
    return reverted


def _stage_budget_s(s, name):
    """Seconds this stage really has: the configured timeout, or less when the night's wall cap is near."""
    cfg = s.cfg["stages"][name]["timeout_min"] * 60
    return min(cfg, int(os.environ.get("HYGIENE_TIMEOUT_S") or cfg))


def park_wip(s, wt, label):
    """Checkpoint what a session left uncommitted (a patch plus any new files in the run dir) and restore the
    worktree to HEAD: the re-verify must judge committed work only, and the worktree is deleted afterwards.
    Returns the checkpoint path, or None when the tree was clean."""
    git = ["git", "-C", str(wt)]
    out = lambda *a: subprocess.run(git + list(a), capture_output=True, check=True).stdout
    names = lambda *a: [n for n in out(*a, "-z").decode().split("\0") if n]
    out("reset", "-q")  # unstage only (this is the pipeline's own worktree); also ends an unmerged state
    changed = names("diff", "--name-only", "--no-renames", "HEAD")
    new = [n for n in names("ls-files", "--others", "--exclude-standard")
           if not (wt / n).is_symlink() and not {"node_modules", ".auth", "secrets.yaml"} & set(Path(n).parts)]
    if not changed and not new:
        return None
    dest = s.dir / f"fix-wip-{label}"
    dest.mkdir(parents=True, exist_ok=True)
    if changed:
        (dest / "tracked.patch").write_bytes(out("diff", "--binary", "HEAD"))
        out("checkout", "-q", "HEAD", "--", *changed)
    for n in new:
        (dest / n).parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(wt / n), str(dest / n))
    return dest


def _session_problem(sess, n):
    if sess.get("timeout"):
        return f"claude session {n} hit its {sess.get('seconds', 0) // 60} min timeout"
    if sess.get("error") or sess.get("is_error"):
        return f"claude session {n} ended in an error ({sess.get('error') or 'is_error'})"
    return ""


def _fix_prompt(minutes):
    end = _dt.datetime.now() + _dt.timedelta(minutes=minutes)
    return (f"/e2efix This session is killed at {end:%H:%M} local time ({minutes} minutes from now). Commit each fix as "
            f"soon as it passes; uncommitted work is set aside, not used. Start no new spec in the last 15 minutes.")


def _verify_queue(s, n, specs, timeout):
    """Re-run the queued specs and prune the queue from a real run. Returns why the run was unusable, or ""."""
    rep = s.hyg / "e2e" / f"{s.date}.verify{n}.json"
    rc, _ = run_playwright(s, s.wt(), rep, specs, timeout=timeout)
    ran, error = report_health(rep)
    if rc == 124 or not ran or error:  # pruning on a run that did not execute the specs would empty the queue
        why = "timed out" if rc == 124 else error or "ran no tests"
        return f"verify run {n} unusable, queue kept: {why}"
    subprocess.run(["node", str(REPO / "frontend/e2e/nightly-summary.mjs"), "--verify", "--report", str(rep), "--dir",
                    str(s.hyg / "e2e"), "--date", s.date], capture_output=True)
    return ""


def stage_fix(s):
    if s.dry:
        return s.result("ok", dry_run=True, plan="claude -p /e2efix in hygiene worktree (sandboxed: hooksPath rejects push, ssh/scp/rsync shims, HYGIENE_NO_PUSH=1, --max-turns, wall cap); assertion-count guard; re-verify queue; max 3 rounds")
    wt = s.wt()
    start = time.time()
    rounds, reverted, broken, problems = 0, [], "", []
    budget = _stage_budget_s(s, "fix")
    cap = budget - 300
    while rounds < 3:
        # A session may not eat the stage's own timeout: keep VERIFY_ALLOWANCE_MIN for the queue re-run.
        minutes = min(s.cfg["claude"]["session_timeout_min"], int((cap - (time.time() - start)) // 60) - VERIFY_ALLOWANCE_MIN)
        if minutes < MIN_SESSION_MIN:
            break
        q = core.read_json(s.hyg / "e2e" / "queue.json", []) or []
        if not q:
            break
        rounds += 1
        base = subprocess.run(["git", "-C", str(wt), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        # DEAD_PROXY: the session's own vite would otherwise default to the live dev API.
        sess = claude_session(s, wt, _fix_prompt(minutes), timeout_min=minutes, extra={"E2E_API_TARGET": DEAD_PROXY})
        parked = park_wip(s, wt, rounds)
        problems += [w for w in (_session_problem(sess or {}, rounds),
                                 f"uncommitted work of session {rounds} saved in {parked}" if parked else "") if w]
        reverted += guard_branch(s, wt, base)
        broken = _verify_queue(s, rounds, [x["spec"] for x in q], max(60, int(budget - 120 - (time.time() - start))))
    left = len(core.read_json(s.hyg / "e2e" / "queue.json", []) or [])
    why = [w for w in (*problems, f"assertion guard reverted: {reverted}" if reverted else "", broken,
                       f"{left} spec(s) still queued" if left else "") if w]
    return s.result("degraded" if why else "ok", {"rounds": rounds, "queue_left": left, "guard_reverts": len(reverted)},
                    reason="; ".join(why) or None)


# ============================================================ 6 tighten
def stage_tighten(s):
    if s.dry:
        return s.result("ok", dry_run=True, plan="re-run ratchet guards; shrink-only regeneration of uiTokenGuards allowlist, file-size allowlist, ssot allowlists; commit if lowered; refuses to raise")
    wt = s.wt()
    fe = wt / "frontend"
    notes = []
    rc, so, se = s.sh(["npx", "vitest", "run", "src/lib/__tests__/uiTokenGuards.test.js", "src/lib/__tests__/e2eHygiene.test.js"], 900, fe, retries=0)
    if rc != 0:
        return s.result("failed", reason="ratchet guards red before tightening")
    rc, so, se = s.sh(["npx", "vitest", "run", "src/lib/__tests__/uiTokenGuards.test.js"], 900, fe, env={"UPDATE_UI_TOKEN_ALLOWLIST": "1"}, retries=0)
    if rc != 0:
        notes.append("uiToken update refused/failed")
    s.sh(["node", "e2e/hygiene-allowlist.mjs"], 120, fe, retries=0)
    s.sh([str(scan.PYBIN / "python"), "scripts/hygiene/ratchets.py", "--update"], 300, wt, retries=0)
    h = _commit(wt, s, "chore(hygiene): lower ratchet allow-lists to current counts")
    return s.result("degraded" if notes else "ok", {"committed": 1 if h else 0}, reason="; ".join(notes) or None)


# ============================================================ 7 weekly
def stage_weekly(s):
    if s.dry:
        return s.result("ok", dry_run=True, plan="Sunday IST + .claude/.hygiene/weekly.enabled: claude -p /hygiene-weekly on branch hygiene/weekly-<date>; one refactor/convergence target")
    wtb = Path(tempfile.mkdtemp(prefix=f"hygiene_wt_weekly_{s.date}_", dir=TMP)) / "wt"
    br = f"hygiene/weekly-{s.date}"
    s.sh(["git", "-C", str(s.root), "worktree", "add", "-b", br, str(wtb), "workshop"], 120)
    if not wtb.exists():
        return s.result("failed", reason="weekly worktree failed")
    nm = s.root / "frontend/node_modules"
    if nm.exists():
        os.symlink(nm, wtb / "frontend/node_modules")
    sec = s.root / "backend/config/secrets.yaml"
    if sec.exists():
        shutil.copy(sec, wtb / "backend/config/secrets.yaml")
    env_branch = br
    sess = claude_session(s, wtb, "/hygiene-weekly", branch=br)
    (wtb / "backend/config/secrets.yaml").unlink(missing_ok=True)
    s.sh(["git", "-C", str(s.root), "worktree", "remove", "--force", str(wtb)], 60)
    shutil.rmtree(wtb.parent, ignore_errors=True)
    core.write_json(s.hyg / "weekly_last.json", {"date": s.date, "branch": br})
    return s.result("ok", {"sessions": 1}, branch=env_branch, cost=sess.get("cost_usd"))


# ============================================================ 8 publish
def _status_so_far(st):
    """Final status from the stages recorded before publish (the report is written by a stage, before finish())."""
    rows = [x.get("status") for x in st.get("stages", {}).values()]
    final = st.get("status") if st.get("status") not in ("running", "interrupted") else None
    return final or ("failed" if "failed" in rows else "degraded" if "degraded" in rows else "ok")


def stage_publish(s):
    st = s.state
    fj = core.read_json(s.dir / "findings.json", {}) or {}
    stages = st.get("stages", {})
    if s.dry:
        return s.result("ok", dry_run=True, plan=f"write docs/audits/HYGIENE_{s.date}.md (commit by pathspec to workshop), trend.json, latest.json")
    trend = core.read_json(s.hyg / "trend.json", {}) or {}
    entry = {"counts": fj.get("totals", {}), "stages": {n: x.get("status") for n, x in stages.items()},
             "durations": {n: x.get("duration") for n, x in stages.items()}, "claude_usd": sum((x.get("cost_usd") or 0) for x in st.get("claude", {}).get("sessions", []))}
    core.update_trend(trend, s.date, entry)
    core.write_json(s.hyg / "trend.json", trend)
    regress = core.regressions_vs_median(trend, s.date)
    lines = [f"# Hygiene report {s.date}", "", f"Pipeline status: **{_status_so_far(st)}**  |  branch: `{st.get('branch') or '-'}`", "",
             "## Stages", "", "| stage | status | duration s | note |", "|---|---|---|---|"]
    for n, x in stages.items():
        lines.append(f"| {n} | {x.get('status')} | {x.get('duration', 0)} | {core.mask_text(str(x.get('reason') or ''))[:120]} |")
    lines += ["", "## Findings (NEW vs baseline / total)", "", "| check | new | total |", "|---|---|---|"]
    newc = {}
    for f in fj.get("new", []):
        newc[f["check"]] = newc.get(f["check"], 0) + f["n"]
    for c, t in sorted((fj.get("totals") or {}).items()):
        lines.append(f"| {c} | {newc.get(c, 0)} | {t} |")
    lines += standing.standing_section(fj.get("findings", []), fj.get("new", []))
    lines += similar.reuse_section(fj.get("findings", []), fj.get("new", []))
    if fj.get("first_run"):
        lines.append("\n_First run: baseline recorded; later reports show NEW vs this baseline._")
    for f in sorted(fj.get("new", []), key=lambda f: f["severity"])[:60]:
        lines.append(f"- [{f['severity']}] {f['check']}/{f['rule']} `{f['file']}` {f['snippet'][:100]}")
    if regress:
        lines += ["", "## Regressions vs 7-night median", ""] + [f"- {r}" for r in regress]
    if fj.get("errors") or fj.get("tool_errors"):
        lines += ["", "## Degraded checks", ""] + [f"- {k}: {v}" for k, v in (fj.get("errors") or {}).items()] + [f"- {t}" for t in fj.get("tool_errors", [])]
    if (s.dir / "unmocked-api.json").exists():
        u = core.read_json(s.dir / "unmocked-api.json", {})
        if u.get("endpoints"):
            lines += ["", "## unmocked-api (failed only because of the dead proxy)", ""] + [f"- `{e}`" for e in u["endpoints"]] + \
                     [f"- spec `{x['spec']}` ({x['attribution']})" for x in u.get("specs", [])]
    if st.get("branch"):
        lines += ["", "## Merge", "", f"Review then run: `scripts/hygiene/merge.sh {s.date}` (never automatic)."]
    text = core.mask_text("\n".join(lines) + "\n")
    rpt = s.root / "docs" / "audits" / f"HYGIENE_{s.date}.md"
    rpt.write_text(text)
    core.write_json(s.hyg / "latest.json", {"date": s.date, "status": _status_so_far(st), "totals": fj.get("totals", {}), "new": sum(newc.values())})
    committed = False
    if (s.root / ".git").exists():
        subprocess.run(["git", "-C", str(s.root), "add", str(rpt)], capture_output=True)
        r = subprocess.run(["git", "-C", str(s.root), "commit", "-q", "-o", str(rpt), "-m",
                            f"chore(hygiene): report {s.date}"], capture_output=True)
        committed = r.returncode == 0
    return s.result("ok" if committed else "degraded", {"report_lines": len(lines)}, reason=None if committed else "report written but not committed (index busy?)")


STAGES = {"preflight": stage_preflight, "scan": stage_scan, "cleanup": stage_cleanup, "verify": stage_verify, "e2e": stage_e2e,
          "fix": stage_fix, "tighten": stage_tighten, "weekly": stage_weekly, "publish": stage_publish}


def main(name):
    dry = "--dry-run" in sys.argv
    s = Stage(name, dry)
    try:
        res = STAGES[name](s)
    except Exception as e:
        res = s.result("failed", reason=f"{type(e).__name__}: {core.mask_text(str(e))[:200]}")
    print(json.dumps(res))
    return 0
