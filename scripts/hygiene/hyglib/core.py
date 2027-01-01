"""Pure logic of the hygiene pipeline: config, due/resume, lock, baseline diff, masking, ratchets,
assertion-count guard, change classification, retry, retention, digest, dead-man.
Only stdlib + PyYAML so it runs in tools/hygiene/.venv and in the app venv (pytest)."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
REPO = Path(__file__).resolve().parents[3]
HYG_DIR = REPO / ".claude" / ".hygiene"

DEFAULTS = {
    "schedule": {"start_ist": "01:30", "courtesy_cutoff_ist": "10:00", "wall_cap_hours": 9, "max_attempts": 3,
                 "min_free_gb": 5, "retention_days": 30, "report_retention_days": 90, "deadman_hours": 36,
                 "degraded_nights_alert": 3},
    "weekly": {"weekday": 6, "enable_file": ".claude/.hygiene/weekly.enabled"},
    "claude": {"monthly_budget_usd": 25.0, "max_turns": 60, "session_timeout_min": 90, "auth_check_timeout_s": 60},
    "retry": {"attempts": 2},
    "stages": {},
    "budgets": {"file_size": {"new_py_max_lines": 1500, "new_svelte_max_lines": 1200},
                "jscpd_min_tokens": 80, "token_candidate_min_repeats": 10},
}
STAGE_ORDER = ["preflight", "scan", "cleanup", "verify", "e2e", "fix", "tighten", "weekly", "publish"]
CADENCES = {"daily", "weekly", "always"}


class ConfigError(ValueError):
    pass


# ---------------------------------------------------------------- config
def _merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _hhmm(s):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(s))
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ConfigError(f"bad HH:MM value {s!r}")
    return int(m[1]) * 60 + int(m[2])


def load_config(path):
    import yaml
    raw = yaml.safe_load(Path(path).read_text()) or {}
    return validate_config(_merge(DEFAULTS, raw))


def validate_config(cfg):
    _hhmm(cfg["schedule"]["start_ist"]); _hhmm(cfg["schedule"]["courtesy_cutoff_ist"])
    if cfg["schedule"]["wall_cap_hours"] <= 0:
        raise ConfigError("wall_cap_hours must be > 0")
    names = set(cfg["stages"])
    for n, s in cfg["stages"].items():
        if n not in STAGE_ORDER:
            raise ConfigError(f"unknown stage {n!r}")
        if s.get("cadence", "daily") not in CADENCES:
            raise ConfigError(f"stage {n}: bad cadence {s.get('cadence')!r}")
        if s.get("timeout_min", 1) <= 0:
            raise ConfigError(f"stage {n}: timeout_min must be > 0")
        for d in s.get("depends_on", []):
            if d not in names:
                raise ConfigError(f"stage {n}: depends_on unknown stage {d!r}")
    return cfg


def enabled_stages(cfg):
    return [n for n in STAGE_ORDER if cfg["stages"].get(n, {}).get("enabled", False)]


# ---------------------------------------------------------------- time / due
def ist_dt(now=None):
    now = now or _dt.datetime.now(_dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_dt.timezone.utc)
    return now.astimezone(IST)


def ist_date(now=None):
    return ist_dt(now).strftime("%Y-%m-%d")


def state_path(hyg_dir, date):
    return Path(hyg_dir) / date / "state.json"


def marker_path(hyg_dir, date):
    return Path(hyg_dir) / "markers" / f"{date}.done"


def read_json(p, default=None):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def write_json(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, p)


def due(cfg, hyg_dir, now=None, force=False):
    """Return (decision, reason). decision in {'run','resume','skip'}.
    Not a time window: runs once IST >= start_ist on a date with no done-marker (a sleeping Mac catches up
    on wake). A crashed run resumes (max_attempts, wall cap measured from the day's FIRST start)."""
    n = ist_dt(now)
    date = n.strftime("%Y-%m-%d")
    if force:
        return "run", "forced"
    if n.hour * 60 + n.minute < _hhmm(cfg["schedule"]["start_ist"]):
        return "skip", "before start time"
    if marker_path(hyg_dir, date).exists():
        return "skip", "already done today"
    st = read_json(state_path(hyg_dir, date))
    if not st:
        return "run", "first run of the day"
    if st.get("abandoned"):
        return "skip", "abandoned today (cap/attempts exhausted)"
    cap = cfg["schedule"]["wall_cap_hours"] * 3600
    ref = n.timestamp()  # same clock as `now` (injected in tests, real time in prod)
    if ref - st.get("first_start_epoch", ref) > cap:
        return "skip", "wall cap exceeded since first start"
    if st.get("attempts", 0) >= cfg["schedule"]["max_attempts"]:
        return "skip", "max attempts reached"
    return "resume", f"interrupted run, attempt {st.get('attempts', 0) + 1}"


def courtesy_skip(cfg, now, index_lock_present, loadavg, cores):
    """Retry next tick while the operator is mid-commit or the machine is loaded; stops at the cutoff."""
    n = ist_dt(now)
    if n.hour * 60 + n.minute >= _hhmm(cfg["schedule"]["courtesy_cutoff_ist"]):
        return None
    if index_lock_present:
        return "git index.lock present in main checkout"
    if loadavg > cores:
        return f"load {loadavg:.1f} > {cores} cores"
    return None


def weekly_due(cfg, now, repo=REPO):
    n = ist_dt(now)
    if n.weekday() != cfg["weekly"]["weekday"]:
        return False, "not the weekly day"
    if not (Path(repo) / cfg["weekly"]["enable_file"]).exists():
        return False, "weekly.enabled absent (default OFF)"
    return True, "weekly day and enabled"


def stage_plan(cfg, now, change_class, queue_nonempty, weekly_enabled, claude_ok, force=False):
    """Decide per stage: run | skip:<why>. change_class: 'unchanged'|'docs-only'|'code'|'unknown'."""
    plan = {}
    for name in enabled_stages(cfg):
        s = cfg["stages"][name]
        why = None
        if s.get("cadence") == "weekly" and not weekly_enabled and not force:
            why = "weekly-gated"
        elif s.get("needs_claude") and not claude_ok:
            why = "claude-unavailable"
        elif not force and s.get("skip_if_unchanged") and change_class == "unchanged":
            why = "no changes since last successful run"
        elif not force and s.get("skip_on_docs_only") and change_class == "docs-only":
            why = "docs-only changes"
        elif s.get("only_if_queue") and not queue_nonempty and not force:
            why = "queue empty"
        plan[name] = "run" if why is None else f"skip:{why}"
    if change_class == "docs-only" and plan.get("verify") == "run":
        plan["verify"] = "run:lite"
    return plan


DOC_PREFIXES = ("docs/", ".claude/", "README.md", "CLAUDE.md", "CLAUDE_HISTORY.md")


def classify_change(last_head, head, changed_paths):
    if last_head is None:
        return "unknown"
    if last_head == head:
        return "unchanged"
    if changed_paths and all(p.startswith(DOC_PREFIXES) or p.endswith(".md") for p in changed_paths):
        return "docs-only"
    return "code"


# ---------------------------------------------------------------- lock
def _ps_cmd(pid):
    try:
        return subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except Exception:
        return ""


def lock_acquire(lock_dir, pid=None, pid_cmd=_ps_cmd, token="hygiene"):
    """mkdir-atomic lock. A recorded pid counts as alive only if it exists AND its command mentions `token`
    (guards against pid reuse). Returns True when acquired."""
    lock_dir = Path(lock_dir)
    pid = pid or os.getpid()
    lock_dir.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            lock_dir.mkdir()
            (lock_dir / "pid").write_text(str(pid))
            return True
        except FileExistsError:
            try:
                old = int((lock_dir / "pid").read_text().strip())
            except Exception:
                old = None
            if old and token in (pid_cmd(old) or ""):
                return False
            shutil.rmtree(lock_dir, ignore_errors=True)
    return False


def lock_release(lock_dir):
    shutil.rmtree(lock_dir, ignore_errors=True)


# ---------------------------------------------------------------- state
def new_state(date, now_epoch=None):
    return {"date": date, "first_start_epoch": now_epoch or time.time(), "attempts": 0, "status": "running",
            "stages": {}, "claude": {"sessions": []}}


def begin_attempt(hyg_dir, date, cfg, now_epoch=None):
    p = state_path(hyg_dir, date)
    st = read_json(p) or new_state(date, now_epoch)
    if st.get("status") in ("running", "interrupted") and st.get("last_heartbeat"):
        gap = (now_epoch or time.time()) - st["last_heartbeat"]
        if gap > 600:
            st.setdefault("sleep_gaps", []).append({"seconds": int(gap), "at": st["last_heartbeat"]})
    st["attempts"] += 1
    st["status"] = "running"
    st["last_heartbeat"] = now_epoch or time.time()
    write_json(p, st)
    return st


def record_stage(hyg_dir, date, name, result):
    p = state_path(hyg_dir, date)
    st = read_json(p) or new_state(date)
    st["stages"][name] = result
    st["last_heartbeat"] = time.time()
    write_json(p, st)
    return st


def stage_done(st, name):
    return st.get("stages", {}).get(name, {}).get("status") in ("ok", "degraded", "failed", "skipped")


def finish(hyg_dir, date, cfg, state):
    stages = state["stages"].values()
    bad = any(s.get("status") == "failed" for s in stages)
    deg = any(s.get("status") == "degraded" for s in stages)
    state["status"] = "failed" if bad else ("degraded" if deg else "ok")
    state["finished_epoch"] = time.time()
    write_json(state_path(hyg_dir, date), state)
    mp = marker_path(hyg_dir, date)
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text(str(int(time.time())))
    return state["status"]


def abandon(hyg_dir, date):
    p = state_path(hyg_dir, date)
    st = read_json(p) or new_state(date)
    st["abandoned"] = True
    st["status"] = "failed"
    write_json(p, st)


def ready_to_run(cfg, name, state):
    """A stage whose dependency failed (or was skipped for failure) must not run; degraded deps still allow."""
    for d in cfg["stages"][name].get("depends_on", []):
        ds = state["stages"].get(d, {}).get("status")
        if ds == "failed":
            return False, f"dependency {d} failed"
    return True, ""


# ---------------------------------------------------------------- retry
def run_cmd(cmd, timeout, retries=2, backoffs=(5, 20), cwd=None, env=None, sleep=time.sleep, retry_if=None):
    """Run with timeout; transient failure retries `retries` times with backoff. Returns
    (rc, stdout, stderr, attempts). rc=124 on timeout. Never prompts (stdin closed)."""
    attempts = 0
    while True:
        attempts += 1
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env,
                               stdin=subprocess.DEVNULL)
            rc, out, err = p.returncode, p.stdout, p.stderr
        except subprocess.TimeoutExpired as e:
            rc, out, err = 124, (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""), "timeout"
        except FileNotFoundError as e:
            return 127, "", str(e), attempts
        if rc == 0 or attempts > retries or (retry_if and not retry_if(rc, out, err)):
            return rc, out, err, attempts
        sleep(backoffs[min(attempts - 1, len(backoffs) - 1)])


# ---------------------------------------------------------------- masking
_ACCT_RE = re.compile(r"\b([A-Z]{2}[A-Z0-9]{4,8})\b")
_SECRET_RES = [
    re.compile(r"(?i)\b(api[_-]?key|secret|token|password|passwd)\b(\s*[:=]\s*)(['\"]?)[^\s'\"]{6,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def mask_text(text):
    """Vendored mirror of backend.shared.helpers.utils.mask_account_in_text for an EMPTY registry
    (digits in an account-shaped token become '#'), plus secret redaction. Parity-tested."""
    if not text:
        return text
    text = _ACCT_RE.sub(lambda m: re.sub(r"\d", "#", m.group(1)), text)
    text = _SECRET_RES[0].sub(lambda m: f"{m[1]}{m[2]}{m[3]}<redacted>", text)
    for r in _SECRET_RES[1:]:
        text = r.sub("<redacted>", text)
    return text


# ---------------------------------------------------------------- findings / baseline
def norm_snippet(s):
    return re.sub(r"\s+", " ", (s or "").strip())[:200]


def fingerprint(f):
    """Line numbers are deliberately NOT part of the identity (edits above must not make findings 'new')."""
    key = "|".join([f["check"], f.get("file", ""), f.get("rule", ""), norm_snippet(f.get("snippet", ""))])
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def baseline_from(findings):
    out = {}
    for f in findings:
        out.setdefault(f["check"], {})
        fp = fingerprint(f)
        out[f["check"]][fp] = out[f["check"]].get(fp, 0) + f.get("n", 1)
    return {"version": 1, "fingerprints": out,
            "totals": {c: sum(v.values()) for c, v in out.items()}}


def diff_baseline(findings, baseline):
    """Returns (new_findings, totals_by_check). NEW = fingerprint count above the baselined count."""
    seen = {}
    new = []
    base = baseline.get("fingerprints", {})
    totals = {}
    for f in findings:
        n = f.get("n", 1)
        totals[f["check"]] = totals.get(f["check"], 0) + n
        fp = fingerprint(f)
        seen[(f["check"], fp)] = seen.get((f["check"], fp), 0) + n
        if seen[(f["check"], fp)] > base.get(f["check"], {}).get(fp, 0):
            new.append(f)
    return new, totals


# ---------------------------------------------------------------- ratchets
def ratchet_violations(current, allow):
    """Shrink-only: any key whose count exceeds its allowance (absent = 0). Returns list of strings."""
    return [f"{k}: {v} > {allow.get(k, 0)}" for k, v in sorted(current.items()) if v > allow.get(k, 0)]


def ratchet_update(current, allow, bootstrap=False):
    """Lower allow-list to current. Refuses to raise (raises ValueError). New keys are only added with
    bootstrap=True (first generation of a brand-new rule); otherwise an unknown key counts as allowance 0."""
    out = {}
    for k, v in current.items():
        if k in allow:
            if v > allow[k]:
                raise ValueError(f"refusing to raise {k}: {allow[k]} -> {v}")
            if v > 0:
                out[k] = v
        elif v > 0:
            if not bootstrap:
                raise ValueError(f"refusing to add new offender {k}: {v}")
            out[k] = v
    return out


def file_size_check(current_lines, allow, new_py_max=1500, new_svelte_max=1200):
    """current_lines {path: n}; allow {path: recorded_n}. Existing files may not grow past their recorded
    size; unlisted (new) files are capped. Returns violation strings."""
    bad = []
    for p, n in sorted(current_lines.items()):
        if p in allow:
            if n > allow[p]:
                bad.append(f"{p}: {n} lines > recorded {allow[p]} (ratchet: files may not grow)")
        else:
            cap = new_py_max if p.endswith(".py") else new_svelte_max if p.endswith(".svelte") else None
            if cap and n > cap:
                bad.append(f"{p}: new/unrecorded file has {n} lines > cap {cap}")
    return bad


# ---------------------------------------------------------------- assertion-count guard
_EXPECT_RE = re.compile(r"\bexpect\s*(?:\.soft\s*)?\(")
_TEST_RE = re.compile(r"(?m)^\s*(?:test|it)(?:\.(?:describe|serial|only|fixme))?\s*\(")


def count_expects(src):
    s = re.sub(r"/\*[\s\S]*?\*/", "", src or "")
    s = re.sub(r"(?m)(^|[^:])//.*$", r"\1", s)
    return len(_EXPECT_RE.findall(s))


def count_tests(src):
    return len(_TEST_RE.findall(src or ""))


def assertion_guard(before, after, deleted_justified=False):
    """before/after: spec source or None (deleted). Fails when expect( or test count drops."""
    if after is None:
        return (True, "deleted-as-duplicate (justified)") if deleted_justified else (False, "spec deleted without justification")
    eb, ea, tb, ta = count_expects(before), count_expects(after), count_tests(before), count_tests(after)
    if ea < eb:
        return False, f"expect( count dropped {eb} -> {ea}"
    if ta < tb:
        return False, f"test count dropped {tb} -> {ta}"
    return True, f"expect {eb}->{ea}, tests {tb}->{ta}"


# ---------------------------------------------------------------- budget / claude usage
def month_spend(hyg_dir, now=None):
    month = ist_date(now)[:7]
    total = 0.0
    for d in Path(hyg_dir).glob(f"{month}-*/state.json"):
        for s in (read_json(d, {}) or {}).get("claude", {}).get("sessions", []):
            total += float(s.get("cost_usd") or 0)
    return total


def claude_allowed(cfg, hyg_dir, now=None):
    spent = month_spend(hyg_dir, now)
    cap = cfg["claude"]["monthly_budget_usd"]
    return (spent < cap), spent


# ---------------------------------------------------------------- retention
def prune_dirs(hyg_dir, keep_days, today):
    """Delete <hyg_dir>/YYYY-MM-DD dirs older than keep_days (by name). Returns removed names."""
    cutoff = (_dt.date.fromisoformat(today) - _dt.timedelta(days=keep_days)).isoformat()
    removed = []
    for d in sorted(Path(hyg_dir).glob("????-??-??")):
        if d.is_dir() and d.name < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            removed.append(d.name)
    return removed


def prune_reports(audits_dir, keep_days, today):
    cutoff = (_dt.date.fromisoformat(today) - _dt.timedelta(days=keep_days)).isoformat()
    removed = []
    for f in sorted(Path(audits_dir).glob("HYGIENE_????-??-??.md")):
        if f.stem.split("_", 1)[1] < cutoff:
            f.unlink()
            removed.append(f.name)
    return removed


def sweep_stale(paths_glob_dirs, max_age_s, patterns, now=None):
    """Remove leftovers matching glob patterns older than max_age_s. Returns removed paths."""
    now = now or time.time()
    removed = []
    for base in paths_glob_dirs:
        for pat in patterns:
            for p in Path(base).glob(pat):
                try:
                    if now - p.stat().st_mtime > max_age_s:
                        shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()
                        removed.append(str(p))
                except OSError:
                    pass
    return removed


# ---------------------------------------------------------------- trend / digest / deadman
def median(xs):
    xs = sorted(xs)
    return None if not xs else (xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2)


def update_trend(trend, date, entry, keep=120):
    rows = [r for r in trend.get("nights", []) if r["date"] != date] + [{"date": date, **entry}]
    trend["nights"] = sorted(rows, key=lambda r: r["date"])[-keep:]
    return trend


# checks added after the trend started: a night without them is "not measured", not zero
ADDED_CHECKS = ("stale_symbols", "dup_functions", "derivation", "ssot_extra", "similar_frontend")


def regressions_vs_median(trend, date, window=7):
    rows = trend.get("nights", [])
    cur = next((r for r in rows if r["date"] == date), None)
    prev = [r for r in rows if r["date"] < date][-window:]
    out = []
    if not cur or len(prev) < 3:
        return out
    for chk, v in cur.get("counts", {}).items():
        rows_with = [r for r in prev if chk in r.get("counts", {})] if chk in ADDED_CHECKS else prev
        if len(rows_with) < 3:
            continue
        m = median([r.get("counts", {}).get(chk, 0) for r in rows_with])
        if m is not None and v > m:
            out.append(f"{chk}: {v} vs 7-night median {m:g}")
    return out


def consecutive_degraded(trend, stage, nights):
    rows = trend.get("nights", [])[-nights:]
    return len(rows) == nights and all(r.get("stages", {}).get(stage) in ("degraded", "failed") for r in rows)


def build_digest(date, state, extras):
    """One concise block. `extras`: dict(new_findings, branch, e2e, queue, weekly_last, sha, reasons[])."""
    if extras.get("unchanged_sha"):
        return f"hygiene {date}: no changes since {extras['unchanged_sha']}; scan ran ({extras.get('new_findings', 0)} new)"
    parts = [f"{n}={s.get('status', '?')}" for n, s in state.get("stages", {}).items()]
    lines = [f"hygiene {date}: {state.get('status')} | " + " ".join(parts),
             f"new findings: {extras.get('new_findings', 0)} | branch: {extras.get('branch') or '-'} | "
             f"e2e: {extras.get('e2e') or '-'} | queue: {extras.get('queue', '-')} | "
             f"last weekly: {extras.get('weekly_last') or 'never'}"]
    lines += [f"! {r}" for r in extras.get("reasons", [])]
    return mask_text("\n".join(lines))


def deadman(cfg, hyg_dir, now_epoch=None, installed_epoch=None):
    """Alert text if no successful run in deadman_hours; None otherwise. Grace period from install so a
    fresh install does not page. Fires at most once per IST day (alerted_<date> marker)."""
    now_epoch = now_epoch or time.time()
    ls = read_json(Path(hyg_dir) / "last_success.json", None)
    hours = cfg["schedule"]["deadman_hours"]
    ref = ls["epoch"] if ls else installed_epoch
    if ref is None:
        return None
    if now_epoch - ref <= hours * 3600:
        return None
    day = ist_date(_dt.datetime.fromtimestamp(now_epoch, _dt.timezone.utc))
    m = Path(hyg_dir) / "markers" / f"deadman_{day}"
    if m.exists():
        return None
    m.parent.mkdir(parents=True, exist_ok=True)
    m.write_text("1")
    return f"No successful hygiene run in {hours}h (last: {ls['date'] if ls else 'never; installed ' + str(int(installed_epoch))})"
