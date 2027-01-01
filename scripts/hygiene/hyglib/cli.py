"""CLI used by run.sh:  python -m hyglib.cli {run|due|lock-acquire|lock-release|cleanup|selftest|update-baseline}"""
import argparse
import os
import subprocess
import sys
from pathlib import Path

from . import core, orchestrator, stagelib, standing

CFG = core.REPO / "scripts" / "hygiene" / "hygiene.yaml"


def notify(title, msg, prio="default"):
    if os.environ.get("HYGIENE_NOTIFY", "1") == "0":
        print(f"[notify suppressed] {title}: {msg[:120]}")
        return
    code = ("import sys\nfrom backend.shared.helpers.alert_utils import send_ntfy_alert\n"
            "send_ntfy_alert(sys.argv[1], sys.argv[2], priority=sys.argv[3])")
    try:
        subprocess.run([str(core.REPO / "venv/bin/python"), "-c", code, title, core.mask_text(msg)[:1500], prio],
                       cwd=core.REPO, timeout=60, capture_output=True, stdin=subprocess.DEVNULL)
    except Exception as e:
        print(f"ntfy failed: {type(e).__name__}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd")
    ap.add_argument("--dry-run", action="store_true"); ap.add_argument("--force", action="store_true")
    ap.add_argument("--stage"); ap.add_argument("--only-scan", action="store_true")
    ap.add_argument("--lock", default=str(core.HYG_DIR / "lock"))
    a = ap.parse_args(argv)
    cfg = core.load_config(CFG)
    hyg = core.HYG_DIR
    if a.cmd == "selftest":
        res = __import__("hyglib.selftest", fromlist=["x"]).run_selftest()
        for n, ok, d in res:
            print(("PASS " if ok else "FAIL ") + n + (f"  [{d}]" if d and not ok else ""))
        return 0 if all(ok for _, ok, _ in res) else 1
    if a.cmd == "lock-acquire":
        return 0 if core.lock_acquire(a.lock, int(os.environ.get("HYGIENE_LOCK_PID", os.getppid()))) else 3
    if a.cmd == "lock-release":
        core.lock_release(a.lock); return 0
    if a.cmd == "cleanup":  # EXIT-trap helper: remove worktree + secrets copy, kill recorded children only
        date = core.ist_date()
        st = core.read_json(core.state_path(hyg, date), {}) or {}
        for pf in (hyg / date).glob("children.pids"):
            for p in pf.read_text().split():
                try:
                    os.killpg(int(p), 9)
                except Exception:
                    pass
        stagelib.remove_worktree(core.REPO, st)
        return 0
    if a.cmd == "update-baseline":
        f = core.read_json(hyg / core.ist_date() / "findings.json", {})
        base = core.baseline_from(f["findings"])
        base["seeded"] = list(standing.SEEDS)
        core.write_json(hyg / "baseline.json", base); return 0
    if a.cmd == "precheck":  # every tick: dead-man check + due + courtesy; exit 0 = go, 10 = nothing to do
        import time as _t
        dm = core.deadman(cfg, hyg, _t.time(), orchestrator._installed_epoch(hyg))
        if dm:
            notify("RamboQuant hygiene: no successful run", dm, "high")
        d, why = core.due(cfg, hyg, None, a.force)
        if d == "skip":
            print(f"hygiene: not due ({why})"); return 10
        cs = None if a.force else core.courtesy_skip(cfg, None, (core.REPO / ".git/index.lock").exists(), os.getloadavg()[0], os.cpu_count() or 1)
        if cs:
            print(f"hygiene: courtesy skip ({cs})"); return 10
        return 0
    if a.cmd == "crash":
        notify("RamboQuant hygiene: pipeline crashed", "run.sh exited abnormally; see .claude/.hygiene/%s/logs" % core.ist_date(), "high"); return 0
    if a.cmd == "run":
        py = os.environ.get("HYGIENE_PY") or sys.executable
        r = orchestrator.run_pipeline(core.REPO, cfg, hyg, force=a.force, only_stage=a.stage, only_scan=a.only_scan,
                                      dry_run=a.dry_run, notify=notify, claude_check=stagelib.claude_auth_ok_cfg(cfg), python=py)
        return 0
    print("unknown command"); return 2


if __name__ == "__main__":
    sys.exit(main())
