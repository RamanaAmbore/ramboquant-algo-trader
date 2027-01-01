"""Orchestration loop (pure-ish; I/O injected so pytest and --selftest can drive it with stub stages)."""
from __future__ import annotations

import datetime as _dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import core

STAGES_DIR = Path(__file__).resolve().parents[1] / "stages"


def git_head(root, ref="workshop"):
    r = subprocess.run(["git", "-C", str(root), "rev-parse", ref], capture_output=True, text=True)
    return r.stdout.strip() or None


def git_changed(root, a, b):
    r = subprocess.run(["git", "-C", str(root), "diff", "--name-only", f"{a}..{b}"], capture_output=True, text=True)
    return [l for l in r.stdout.splitlines() if l]


def main_status(root):
    """Porcelain status of the main checkout, minus the report files this pipeline is allowed to write."""
    r = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True)
    return sorted(l for l in r.stdout.splitlines() if "docs/audits/HYGIENE_" not in l and ".claude/.hygiene" not in l)


def _claude_status(cfg, hyg_dir, now, claude_check):
    allowed, spent = core.claude_allowed(cfg, hyg_dir, now)
    return claude_check() if allowed else (False, f"monthly budget exceeded (${spent:.2f})")


def _claude_unavailable(hyg_dir, date, why, reasons, notify):
    reasons.append(f"claude-unavailable: {why}")
    marker = hyg_dir / "markers" / f"claude_alert_{date}"
    if not marker.exists():
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1")
        notify("RamboQuant hygiene: claude unavailable", why or "auth/usage", "default")


def _fix_plan(cfg, hyg_dir, now, change, weekly_ok, claude_ok, force, probe, date, reasons, notify):
    """Plan for `fix`, made after e2e: the queue it reads is written by e2e, so the start-of-run plan is stale (#59).
    `probe` is the claude check when it has not run yet (the queue was empty at start), else None."""
    queued = bool(core.read_json(hyg_dir / "e2e" / "queue.json", []) or [])
    p = core.stage_plan(cfg, now, change, queued, weekly_ok, claude_ok, force)["fix"]
    if p == "run" and probe:
        ok, why = _claude_status(cfg, hyg_dir, now, probe)
        if not ok:
            _claude_unavailable(hyg_dir, date, why, reasons, notify)
            return "skip:claude-unavailable"
    return p


def _collect_alerts(cfg, state, trend, reasons):
    """Lines that raise the night's digest to high priority: failed or degraded stages, streaks, NEW P1."""
    alerts = list(reasons)
    nights = cfg["schedule"]["degraded_nights_alert"]
    for n, s in state["stages"].items():
        if s.get("status") == "failed":
            alerts.append(f"stage {n} failed: {s.get('reason', '')}")
        if core.consecutive_degraded(trend, n, nights):
            alerts.append(f"stage {n} degraded {nights} nights running")
    degraded = [f"{n} ({s.get('reason') or 'no reason'})"[:200] for n, s in state["stages"].items() if s.get("status") == "degraded"]
    if degraded:
        alerts.append("degraded night: " + "; ".join(degraded))
    if state["stages"].get("scan", {}).get("p1_new", 0):
        alerts.append(f"{state['stages']['scan']['p1_new']} NEW P1 finding(s)")
    return alerts


def subprocess_stage_runner(name, ctx):
    """Default stage runner: executes stages/<name>.py as a subprocess with a timeout; stage prints a JSON
    result as its last stdout line. Timeout/crash -> failed result (never raises)."""
    script = STAGES_DIR / f"{name}.py"
    tmo = ctx["timeout_s"]
    env = dict(os.environ, HYGIENE_DATE=ctx["date"], HYGIENE_ROOT=str(ctx["root"]), HYGIENE_FORCE="1" if ctx["force"] else "0",
               HYGIENE_PLAN=json.dumps(ctx["plan"]), HYGIENE_NO_PUSH="1", HYGIENE_TIMEOUT_S=str(tmo))
    py = ctx.get("python") or sys.executable
    t0 = time.time()
    try:
        p = subprocess.run([py, str(script)], capture_output=True, text=True, timeout=tmo, env=env,
                           stdin=subprocess.DEVNULL, cwd=str(ctx["root"]))
    except subprocess.TimeoutExpired:
        return {"stage": name, "status": "failed", "duration": round(time.time() - t0), "counts": {}, "findings_new": 0,
                "reason": f"timeout after {tmo}s"}
    last = [l for l in p.stdout.splitlines() if l.startswith("{")]
    log = Path(ctx["hyg_dir"]) / ctx["date"] / "logs"
    log.mkdir(parents=True, exist_ok=True)
    (log / f"{name}.log").write_text(core.mask_text(p.stdout + "\n--- stderr ---\n" + p.stderr))
    if p.returncode != 0 or not last:
        return {"stage": name, "status": "failed", "duration": round(time.time() - t0), "counts": {}, "findings_new": 0,
                "reason": f"exit {p.returncode}: {core.mask_text(p.stderr[-300:])}"}
    try:
        res = json.loads(last[-1])
    except Exception:
        res = {"stage": name, "status": "failed", "reason": "unparsable stage output"}
    res.setdefault("duration", round(time.time() - t0))
    return res


def run_pipeline(root, cfg, hyg_dir, *, now=None, force=False, only_stage=None, only_scan=False, dry_run=False,
                 stage_runner=subprocess_stage_runner, notify=lambda title, msg, prio="default": None,
                 loadavg=None, cores=None, index_lock=None, claude_check=None, out=print, python=None,
                 installed_epoch=None, sweep_dirs=None):
    root, hyg_dir = Path(root), Path(hyg_dir)
    date = core.ist_date(now)
    now_epoch = now.timestamp() if now else time.time()
    # dead-man check runs on every invocation, whatever else happens
    if not dry_run:
        dm = core.deadman(cfg, hyg_dir, now_epoch, installed_epoch or _installed_epoch(hyg_dir))
        if dm:
            notify("RamboQuant hygiene: no successful run", dm, "high")
            out(f"deadman: {dm}")
    decision, why = core.due(cfg, hyg_dir, now, force)
    if decision == "skip" and not dry_run:
        out(f"hygiene: not due ({why})")
        return {"ran": False, "reason": why}
    if not force and not dry_run and decision != "skip":
        il = index_lock if index_lock is not None else (root / ".git" / "index.lock").exists()
        la = loadavg if loadavg is not None else os.getloadavg()[0]
        cs = core.courtesy_skip(cfg, now, il, la, cores or os.cpu_count() or 1)
        if cs:
            out(f"hygiene: courtesy skip ({cs}); retry next tick")
            return {"ran": False, "reason": cs}

    last = core.read_json(hyg_dir / "last_success.json", {}) or {}
    head = git_head(root)
    change = core.classify_change(last.get("head"), head, git_changed(root, last["head"], head) if last.get("head") and head else [])
    st_prev = core.read_json(core.state_path(hyg_dir, date), {}) or {}
    queue = core.read_json(hyg_dir / "e2e" / "queue.json", []) or []
    weekly_ok, wwhy = core.weekly_due(cfg, now, root)
    claude_ok, cwhy = True, ""
    plan = core.stage_plan(cfg, now, change, bool(queue), weekly_ok, True, force)
    claude_needed = any(cfg["stages"][n].get("needs_claude") and p.startswith("run") for n, p in plan.items())
    if only_scan:
        claude_needed = False
    if only_stage:
        claude_needed = claude_needed and bool(cfg["stages"].get(only_stage, {}).get("needs_claude"))
    if claude_needed and not dry_run and claude_check:
        claude_ok, cwhy = _claude_status(cfg, hyg_dir, now, claude_check)
        plan = core.stage_plan(cfg, now, change, bool(queue), weekly_ok, claude_ok, force)
    if only_scan:
        plan = {k: ("run" if k == "scan" else "skip:only-scan") for k in plan}
    if only_stage:
        plan = {k: ("run" if k == only_stage else "skip:--stage") for k in plan}
    if dry_run:
        out(f"[dry-run] IST date {date}; decision={decision} ({why}); change_class={change}; head={head and head[:10]}")
        out(f"[dry-run] weekly: {wwhy}; claude: not probed in dry-run; queue={len(queue)}")
        for n, p in plan.items():
            s = cfg["stages"][n]
            out(f"[dry-run] stage {n:<9} {p:<48} timeout={s['timeout_min']}m deps={s.get('depends_on', [])}")
        out(f"[dry-run] wall cap {cfg['schedule']['wall_cap_hours']}h; state dir {hyg_dir / date}; nothing created or executed")
        return {"ran": False, "dry_run": True, "plan": plan}

    state = core.begin_attempt(hyg_dir, date, cfg, now_epoch)
    pre_status = main_status(root)
    reasons = []
    if not claude_ok and claude_needed:
        _claude_unavailable(hyg_dir, date, cwhy, reasons, notify)
    cap_end = state["first_start_epoch"] + cfg["schedule"]["wall_cap_hours"] * 3600
    for name in core.enabled_stages(cfg):
        if core.stage_done(state, name) and not (only_stage == name):
            continue  # resume: already finished in an earlier attempt
        p = plan[name]
        if name == "fix" and not (only_stage or only_scan):
            p = plan[name] = _fix_plan(cfg, hyg_dir, now, change, weekly_ok, claude_ok, force,
                                       None if claude_needed else claude_check, date, reasons, notify)
        if p.startswith("skip"):
            state = core.record_stage(hyg_dir, date, name, {"stage": name, "status": "skipped", "reason": p[5:], "duration": 0,
                                                            "counts": {}, "findings_new": 0})
            continue
        ok, dwhy = core.ready_to_run(cfg, name, state)
        remaining = cap_end - (now_epoch if now is not None else time.time())  # same clock as the cap start
        if name != "publish" and remaining <= 0:
            state = core.record_stage(hyg_dir, date, name, {"stage": name, "status": "skipped", "reason": "wall cap",
                                                            "duration": 0, "counts": {}, "findings_new": 0})
            reasons.append(f"wall cap reached before {name}")
            continue
        if not ok:
            state = core.record_stage(hyg_dir, date, name, {"stage": name, "status": "skipped", "reason": dwhy,
                                                            "duration": 0, "counts": {}, "findings_new": 0})
            continue
        tmo = int(min(cfg["stages"][name]["timeout_min"] * 60, max(remaining, 300) if name != "publish" else 600))
        out(f"hygiene: stage {name} ({p})")
        res = stage_runner(name, {"date": date, "root": root, "hyg_dir": hyg_dir, "timeout_s": tmo, "force": force,
                                  "plan": plan, "python": python, "cfg": cfg})
        res.setdefault("stage", name)
        state = core.record_stage(hyg_dir, date, name, res)
        out(f"hygiene:   -> {res.get('status')} {res.get('reason', '')}")
    state = core.read_json(core.state_path(hyg_dir, date))
    post_status = main_status(root)
    if post_status != pre_status:
        reasons.append(f"main checkout status changed during run: {len(post_status)} entries vs {len(pre_status)}")
        notify("RamboQuant hygiene: main checkout dirtied", reasons[-1], "high")
    if only_stage or only_scan:  # partial manual runs never mark the day complete
        return {"ran": True, "partial": True, "state": state}
    final = core.finish(hyg_dir, date, cfg, state)
    state = core.read_json(core.state_path(hyg_dir, date))
    if final in ("ok", "degraded"):
        core.write_json(hyg_dir / "last_success.json", {"date": date, "epoch": time.time(), "head": head})
    pub = state["stages"].get("publish", {})
    extras = {"new_findings": state["stages"].get("scan", {}).get("findings_new", 0),
              "branch": state.get("branch"), "e2e": state["stages"].get("e2e", {}).get("summary"),
              "queue": len(core.read_json(hyg_dir / "e2e" / "queue.json", []) or []), "reasons": reasons,
              "weekly_last": (core.read_json(hyg_dir / "weekly_last.json", {}) or {}).get("date"),
              "unchanged_sha": head[:10] if change == "unchanged" and head else None}
    digest = core.build_digest(date, state, extras)
    out(digest)
    prio = "default"
    trend = core.read_json(hyg_dir / "trend.json", {}) or {}
    alerts = _collect_alerts(cfg, state, trend, reasons)
    if alerts:
        notify("RamboQuant hygiene: attention", core.mask_text(digest + "\n" + "\n".join(alerts)), "high")
    else:
        notify("RamboQuant hygiene digest", digest, "low")
    for base in (sweep_dirs if sweep_dirs is not None else [Path(os.environ.get("TMPDIR", "/tmp")), Path("/private/tmp")]):
        _safe_sweep(base)
    core.prune_dirs(hyg_dir, cfg["schedule"]["retention_days"], date)
    core.prune_reports(root / "docs" / "audits", cfg["schedule"]["report_retention_days"], date)
    return {"ran": True, "status": final, "state": state, "alerts": alerts}


def _installed_epoch(hyg_dir):
    f = Path(hyg_dir) / "installed_epoch"
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(str(int(time.time())))
    try:
        return int(f.read_text())
    except Exception:
        return None


SWEEP_PATTERNS = ["wt_*", "e2e_nightly_*", "vite_cache_nightly_*", "pw_out_nightly_*", "hygiene_wt_*", "vite_cache_hyg_*", "pw_out_hyg_*"]


def _safe_sweep(base, max_age_s=86400):
    """Remove >1-day-old leftovers, but never a git worktree that still has uncommitted changes."""
    base = Path(base)
    if not base.is_dir():
        return []
    removed = []
    for pat in SWEEP_PATTERNS:
        for p in base.glob(pat):
            try:
                if time.time() - p.stat().st_mtime <= max_age_s:
                    continue
                gits = [g for g in [p / ".git", p / "wt" / ".git"] if g.exists()]
                if gits and subprocess.run(["git", "-C", str(gits[0].parent), "status", "--porcelain"], capture_output=True, text=True).stdout.strip():
                    continue
                import shutil
                shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()
                removed.append(str(p))
            except OSError:
                pass
    subprocess.run(["git", "worktree", "prune"], cwd=core.REPO, capture_output=True)
    return removed
