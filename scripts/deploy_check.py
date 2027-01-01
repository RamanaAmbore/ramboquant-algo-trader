#!/usr/bin/env python3
"""Deploy robustness checks (#46).

  deploy_check.py preflight <dev|prod> [--held <sha> ...] [--dry-run]
  deploy_check.py verify <dev|prod> <short-sha> [--dry-run]

Stdlib only. All external effects (git, gh, ssh, http, sleep) go through an injected
`Runner`, so the logic is unit-testable with no network or ssh. --dry-run prints the
commands that would run without executing them. Never prints secrets or account ids.
"""
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HYG = REPO / ".claude" / ".hygiene"
HOST = "ramboq"
ENV = {
    "dev": dict(dir="/opt/ramboq_dev", api="ramboq_dev_api", conn=None, base="https://dev.ramboq.com",
                target="dev", src="workshop", wait=360),
    "prod": dict(dir="/opt/ramboq", api="ramboq_api", conn="ramboq_conn", base="https://ramboq.com",
                 target="main", src="dev", wait=480),
}
NOISE = ("DAILY-CONTENT", "PNL-SYNC")
HEARTBEAT_STALE_S = 120            # the cycle reconciles every 30 s
UNITS = {"ramboq_api": "ramboq_api.service", "ramboq_dev_api": "ramboq_dev_api.service",
         "ramboq_conn": "ramboq_conn.service"}


class Runner:
    """Real effects. Tests subclass/replace this."""
    def __init__(self, dry_run=False):
        self.dry_run = dry_run

    def run(self, cmd, timeout=60):
        """-> (returncode, stdout). Never raises."""
        if self.dry_run:
            print("[dry-run] " + " ".join(cmd))
            return 0, ""
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(REPO))
            return p.returncode, p.stdout
        except Exception as e:  # missing binary / timeout
            return 127, str(e)

    def ssh(self, remote_cmd, timeout=40):
        return self.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HOST, remote_cmd], timeout)

    def http(self, url, timeout=15):
        if self.dry_run:
            print("[dry-run] GET " + url)
            return 200
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "deploy-check/1.0"}), timeout=timeout) as r:  # the edge refuses urllib's default agent
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except Exception:
            return 0

    def body(self, url, timeout=15):
        """Response text of a GET, "" when it cannot be read."""
        if self.dry_run:
            return ""
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "deploy-check/1.0"}), timeout=timeout) as r:
                return r.read(4096).decode("utf-8", "replace")
        except Exception:
            return ""

    def sleep(self, s):
        if not self.dry_run:
            time.sleep(s)

    def hygiene_pid_alive(self, pid):
        rc, out = self.run(["ps", "-p", str(pid), "-o", "command="])
        return "hygiene" in out


def git(r, *a):
    return r.run(["git", "-C", str(REPO), *a])


# ------------------------------------------------------------------ preflight checks
def check_hooks_path(r):
    rc, out = git(r, "config", "--local", "core.hooksPath")
    val = out.strip()
    if rc != 0 or not val:
        return []
    if val.rstrip("/").endswith(".git/hooks") or val == str(REPO / ".git" / "hooks"):
        return []
    return [f"core.hooksPath is '{val}' (leaked sandbox path?). Repair: git config --local --unset core.hooksPath"]


def check_hook_copy(r, repo=None):
    """Warn when the installed pre-push hook is missing or older than tools/hooks (#205)."""
    repo = repo or REPO
    rc, out = git(r, "rev-parse", "--git-common-dir")
    source = repo / "tools" / "hooks" / "pre-push"
    if rc != 0 or not out.strip() or not source.is_file():
        return []
    installed = repo / out.strip() / "hooks" / "pre-push"
    if installed.is_file() and installed.read_bytes() == source.read_bytes():
        return []
    state = "differs from" if installed.is_file() else "is missing; source:"
    return [f"installed pre-push hook {state} tools/hooks/pre-push. Repair: "
            "cp tools/hooks/pre-push .git/hooks/pre-push && chmod +x .git/hooks/pre-push"]


def check_hygiene_lock(r, hyg=None):
    pidf = (hyg or HYG) / "lock" / "pid"
    if not pidf.is_file():
        return []
    try:
        pid = int(pidf.read_text().strip())
    except Exception:
        return []
    if r.hygiene_pid_alive(pid):
        return [f"hygiene run in progress (pid {pid}) holds the repo; wait for it or stop it, then retry"]
    return []


def _count(r, rng):
    rc, out = git(r, "rev-list", "--left-right", "--count", rng)
    if rc != 0:
        return None
    try:
        a, b = out.split()
        return int(a), int(b)
    except ValueError:
        return None


def _held_leftover(r, tgt, src, held):
    """Commits in the tgt/src symmetric difference that are NOT covered by a
    --held sha (a held sha covers itself and its ancestors back to the merge
    base). Empty list = the divergence is exactly the intentionally held-back
    commits (#52 split release)."""
    _, base = git(r, "merge-base", tgt, src)
    _, diff = git(r, "rev-list", f"{tgt}...{src}")
    covered = set()
    for h in held:
        _, out = git(r, "rev-list", h, "--not", base.strip() or tgt)
        covered |= set(out.split())
    return [c for c in diff.split() if c not in covered]


def check_branches(r, env, info, held=()):
    probs = []
    for br in ("workshop", "dev", "main"):
        c = _count(r, f"{br}...origin/{br}")
        if c is None:
            probs.append(f"cannot compare {br} with origin/{br} (git fetch origin first)")
            continue
        info.append(f"{br}: ahead {c[0]} behind {c[1]} vs origin")
        if c[1]:
            probs.append(f"local {br} is behind origin/{br} by {c[1]}; pull it first")
    tgt, src = ENV[env]["target"], ENV[env]["src"]
    rc, _ = git(r, "merge-base", "--is-ancestor", tgt, src)
    if rc != 0:
        left = _held_leftover(r, tgt, src, held) if held else None
        if held and left == []:
            info.append(f"split release: {tgt} and {src} differ only by held commit(s) {', '.join(h[:9] for h in held)}")
        elif held:
            probs.append(f"{tgt} and {src} diverge by {len(left)} commit(s) not covered by --held")
        else:
            probs.append(f"{tgt} is not fast-forwardable to {src} (diverged); sync before deploying, "
                         "or pass --held <sha> for an intentionally split release")
    return probs


def changed_paths(r, env):
    rc, out = git(r, "diff", "--name-only", f"origin/{ENV[env]['target']}..HEAD")
    return [p for p in out.split("\n") if p.strip()] if rc == 0 else []


def check_ratchets(r, paths):
    if not paths:
        return []
    rc, out = r.run([str(REPO / "venv/bin/python"), str(REPO / "scripts/hygiene/ratchets.py"), "check", *paths], 300)
    if rc == 0:
        return []
    tail = [ln for ln in out.strip().splitlines() if ln.strip()][-3:]
    return ["hygiene ratchets failed: " + " | ".join(tail)]


def check_e2e(r, paths, record=None):
    if not any(p.startswith("frontend/") for p in paths):
        return [], "no frontend change: e2e record check skipped"
    import json
    f = record or (REPO / ".claude" / "last_e2e_run.json")
    try:
        rec = json.loads(Path(f).read_text())
    except Exception:
        return ["frontend changed but .claude/last_e2e_run.json is missing/unreadable; run npm run test:e2e:affected"], ""
    _, tree = git(r, "rev-parse", "HEAD:frontend")
    probs = []
    if rec.get("status") != "pass":
        probs.append(f"last e2e run status is '{rec.get('status')}', not pass")
    if rec.get("frontend_tree") != tree.strip():
        probs.append("last e2e run frontend_tree does not match HEAD:frontend (stale record)")
    return probs, ""


def pr_count(r):
    rc, out = r.run(["gh", "pr", "list", "--state", "open", "--json", "number"])
    if rc != 0:
        return "open PRs: unknown (gh failed)"
    return f"open PRs: {out.count('number')}"


def _norm(text):
    return sorted({ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith(("#", ";"))})


def _is_key_line(x):
    return x.startswith(("TimeoutStopSec", "ExecStart")) or "timeout-graceful" in x


def _drift_msg(n, local, rem):
    missing = [x for x in local if x not in rem]
    extra = [x for x in rem if x not in local]
    if not missing and not extra:
        return None
    hint = [x for x in missing if _is_key_line(x)]
    eg = f"; e.g. {hint[0][:70]}" if hint else ""
    return (f"{n}: installed unit differs from webhook/{UNITS[n]} "
            f"(repo-only {len(missing)}, server-only {len(extra)}{eg})")


def _drift_one(r, n):
    """-> (warning|None, ssh_failed)"""
    rc, remote = r.ssh(f"cat /etc/systemd/system/{UNITS[n]}")
    if rc != 0:
        return None, True
    try:
        local = _norm((REPO / "webhook" / UNITS[n]).read_text())
    except Exception:
        return f"{n}: repo unit file missing", False
    return _drift_msg(n, local, _norm(remote)), False


def check_unit_drift(r, env):
    warns = []
    for n in ("ramboq_dev_api", "ramboq_api", "ramboq_conn"):
        w, failed = _drift_one(r, n)
        if failed:
            return ["unit drift check skipped: ssh failed"]
        if w:
            warns.append(w)
    return warns


def preflight(env, r, out=print, held=()):
    info, probs, warns = [], [], []
    probs += check_hooks_path(r)
    probs += check_hygiene_lock(r)
    probs += check_branches(r, env, info, held)
    paths = changed_paths(r, env)
    info.append(f"changed files vs origin/{ENV[env]['target']}: {len(paths)}")
    probs += check_ratchets(r, paths)
    p, note = check_e2e(r, paths)
    probs += p
    if note:
        info.append(note)
    info.append(pr_count(r))
    warns += check_hook_copy(r)
    warns += check_unit_drift(r, env)
    for i in info:
        out("INFO " + i)
    for w in warns:
        out("WARN " + w)
    for p in probs:
        out("FAIL " + p)
    out(f"preflight {env}: {'FAIL' if probs else 'PASS'} ({len(probs)} problem(s), {len(warns)} warning(s))")
    return 1 if probs else 0


# ------------------------------------------------------------------ verify
def _journal_bad(text):
    bad = []
    for ln in text.splitlines():
        if ("Traceback" in ln or "CRITICAL" in ln) and not any(n in ln for n in NOISE):
            bad.append(ln)
    return bad


def _head_ok(head, sha):
    h = head.strip()
    return bool(h) and (h.startswith(sha[:7]) or sha.startswith(h))


def _frontend_only_since(r, e, start_ts):
    """True when every file changed since the commit that was HEAD at the service start is
    outside the paths that make deploy.sh restart the API (the same pattern it uses:
    backend/, webhook/notify_, etc/systemd/); frontend, docs, .claude, .github and root
    markdown never restart it."""
    rc, out = r.ssh(
        f"cd {e['dir']} && base=$(git reflog --date=unix --format='%H %gd' | "
        f"awk -v t={int(start_ts)} '{{ts=$2; gsub(/[^0-9]/, \"\", ts); if (ts+0 <= t) {{print $1; exit}}}}') && "
        f"[ -n \"$base\" ] && "
        f"{{ git diff --name-only $base HEAD | grep -E '^(backend/|webhook/notify_|etc/systemd/)' | head -1 | grep -q . "
        f"&& echo NOT_FE_ONLY || echo FE_ONLY; }}  # fe_only_since")
    return rc == 0 and out.strip() == "FE_ONLY"


def check_restarted(r, env):
    """The API service must have (re)started AFTER the deploy moved the checked-out
    commit; otherwise /health is still answered by the OLD process (#52). Compares
    the service's ActiveEnterTimestamp with the mtime of the checkout's HEAD reflog,
    both as epoch seconds read on the server. Fails closed when either is unknown."""
    e = ENV[env]
    rc, out = r.ssh(f"echo $(stat -c %Y {e['dir']}/.git/logs/HEAD) "
                    f"$(date -d \"$(systemctl show -p ActiveEnterTimestamp --value {e['api']})\" +%s)")
    try:
        head_ts, start_ts = (int(x) for x in out.split()[:2])
    except ValueError:
        return [f"cannot tell whether {e['api']} restarted since the deploy (HEAD/start time unreadable)"]
    if start_ts < head_ts and _frontend_only_since(r, e, start_ts):
        return []   # FE-only pushes rebuild static files and never restart the API
    if start_ts < head_ts:
        return [f"{e['api']} has not restarted since the deploy moved HEAD (started {head_ts - start_ts}s before it); old process may still be answering"]
    return []


NOT_REPORTED = "not reported"


def heartbeat_age(env, r):
    """Seconds since the market cycle's last pass, from the public /health. None: the
    cycle reports no pass yet. NOT_REPORTED: an answer without the field."""
    try:
        age = json.loads(r.body(ENV[env]["base"] + "/health"))["market_cycle_heartbeat_age_s"]
        return None if age is None else float(age)
    except (ValueError, KeyError, TypeError):
        return NOT_REPORTED


def verify_once(env, sha, r):
    e = ENV[env]
    probs = []
    rc, head = r.ssh(f"cd {e['dir']} && git rev-parse --short HEAD")
    if rc != 0 or not _head_ok(head, sha):
        probs.append(f"server HEAD '{head.strip()[:12]}' != {sha}")
    for u in filter(None, [e["api"], e["conn"]]):
        _, st = r.ssh(f"systemctl is-active {u}")
        if st.strip() != "active":
            probs.append(f"{u} is '{st.strip() or 'unknown'}'")
    stale = check_restarted(r, env)
    if stale:  # an old process's 200 proves nothing: do not even ask it
        return probs + stale
    for path in ("/health", "/api/auth/firm-nav"):
        code = r.http(e["base"] + path)
        if code != 200:
            probs.append(f"{path} -> {code}")
    age = heartbeat_age(env, r)
    if age is None:
        probs.append("market cycle reports no reconcile pass yet")
    elif age != NOT_REPORTED and age > HEARTBEAT_STALE_S:
        probs.append(f"market cycle heartbeat is {age:.0f}s old (limit {HEARTBEAT_STALE_S}s)")
    _, jr = r.ssh(f"journalctl -u {e['api']} --since '6 minutes ago' --no-pager 2>/dev/null", 60)
    bad = _journal_bad(jr)
    if bad:
        probs.append(f"{len(bad)} Traceback/CRITICAL line(s) in {e['api']} journal (last 6 min)")
    return probs


def _settled(env, r, settle):
    """After the first green pass, re-hit both endpoints once more: a 502 seen
    after the restart was confirmed fails the verify outright."""
    r.sleep(settle)
    return [f"{p} -> {c} after restart was confirmed"
            for p in ("/health", "/api/auth/firm-nav") for c in [r.http(ENV[env]["base"] + p)] if c != 200]


def verify(env, sha, r, interval=20, out=print, settle=5):
    deadline_n = max(1, ENV[env]["wait"] // interval)
    probs = []
    for i in range(deadline_n):
        probs = verify_once(env, sha, r)
        if not probs:
            probs = _settled(env, r, settle)
            if not probs:
                age = heartbeat_age(env, r)
                out(f"verify {env} {sha}: PASS (market cycle heartbeat "
                    f"{age if age in (None, NOT_REPORTED) else f'{age:.0f}s ago'})")
                return 0
            break
        if r.dry_run:
            break
        if i < deadline_n - 1:
            r.sleep(interval)
    out(f"verify {env} {sha}: FAIL - " + "; ".join(probs))
    return 1


def _held_args(a):
    held, rest, it = [], [], iter(a)
    for x in it:
        if x == "--held":
            held.append(next(it, ""))
        else:
            rest.append(x)
    return [h for h in held if re.fullmatch(r"[0-9a-fA-F]{7,40}", h)], rest, len(held)


def main(argv, runner=None):
    a = [x for x in argv if x != "--dry-run"]
    r = runner or Runner(dry_run="--dry-run" in argv)
    held, a, n_held = _held_args(a)
    if n_held != len(held):
        print("--held needs a hex commit sha (7-40 chars)")
        return 2
    if len(a) >= 2 and a[0] == "preflight" and a[1] in ENV:
        return preflight(a[1], r, held=tuple(held))
    if len(a) >= 3 and a[0] == "verify" and a[1] in ENV:
        return verify(a[1], a[2], r)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
