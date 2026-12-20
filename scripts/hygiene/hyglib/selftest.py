"""--selftest: fast synthetic end-to-end pass with a fake repo and stub stages. Proves due logic, resume,
retry, digest, skip-if-unchanged and cleanup work. Returns [(name, ok, detail)]."""
import datetime as dt
import subprocess
import tempfile
import time
from pathlib import Path

from . import core, orchestrator

UTC = dt.timezone.utc


def _git(d, *a):
    return subprocess.run(["git", "-C", str(d), *a], capture_output=True, text=True, check=True).stdout.strip()


def run_selftest():
    res = []
    ok = lambda n, c, d="": res.append((n, bool(c), d))
    tmp = Path(tempfile.mkdtemp(prefix="hygiene_selftest_"))
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "workshop")
    _git(repo, "config", "user.email", "t@t"); _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("x")
    _git(repo, "add", "."); _git(repo, "commit", "-qm", "init")
    hyg = repo / ".claude" / ".hygiene"
    cfg = core.validate_config(core._merge(core.DEFAULTS, {"stages": {
        "preflight": {"enabled": True, "timeout_min": 1, "depends_on": []},
        "scan": {"enabled": True, "timeout_min": 1, "depends_on": ["preflight"]},
        "verify": {"enabled": True, "timeout_min": 1, "depends_on": ["preflight"], "skip_if_unchanged": True},
        "publish": {"enabled": True, "cadence": "always", "timeout_min": 1, "depends_on": []}}}))
    calls, alerts = [], []
    boom = {"scan": True}

    def runner(name, ctx):
        calls.append(name)
        if name == "scan" and boom["scan"]:
            boom["scan"] = False
            raise RuntimeError("simulated crash mid-stage")
        return {"stage": name, "status": "ok", "duration": 0, "counts": {}, "findings_new": 0}

    # 02:30 IST = 21:00 UTC previous day
    # Relative to the REAL clock (always in the future): the orchestrator's wall cap
    # compares against time.time(), so a hard-coded past date started skipping every
    # stage once the real clock moved >6h beyond it.
    t = dt.datetime.now(UTC).replace(hour=21, minute=0, second=0, microsecond=0) + dt.timedelta(days=1)
    day = (t + dt.timedelta(hours=5, minutes=30)).date().isoformat()
    kw = dict(stage_runner=runner, notify=lambda *a: alerts.append(a), loadavg=0.1, cores=4, index_lock=False,
              out=lambda *_: None, sweep_dirs=[])
    r0 = core.due(cfg, hyg, t - dt.timedelta(hours=2))
    ok("due: before 01:30 IST -> skip", r0[0] == "skip", r0[1])
    try:
        orchestrator.run_pipeline(repo, cfg, hyg, now=t, **kw)
    except RuntimeError:
        pass
    st = core.read_json(core.state_path(hyg, day))
    ok("crash leaves resumable state", st and st["status"] == "running" and "preflight" in st["stages"])
    ok("resume decision", core.due(cfg, hyg, t)[0] == "resume")
    calls.clear()
    r = orchestrator.run_pipeline(repo, cfg, hyg, now=t, **kw)
    ok("resume skips finished stage", "preflight" not in calls and "scan" in calls, str(calls))
    ok("run completes + marker written", r.get("status") == "ok" and core.marker_path(hyg, day).exists())
    calls.clear()
    r = orchestrator.run_pipeline(repo, cfg, hyg, now=t, **kw)
    ok("second run same day is a no-op", not r["ran"] and not calls)
    ok("digest notified", any("digest" in a[0] for a in alerts), str(alerts[-1:]))
    t2 = t + dt.timedelta(days=1)
    calls.clear()
    orchestrator.run_pipeline(repo, cfg, hyg, now=t2, **kw)
    ok("unchanged HEAD skips verify, still scans+publishes", "verify" not in calls and "scan" in calls and "publish" in calls, str(calls))
    rc, _, _, n = core.run_cmd(["false"], 5, retries=2, backoffs=(0, 0), sleep=lambda s: None)
    ok("retry: 2 retries then give up", rc != 0 and n == 3, f"attempts={n}")
    old = hyg / "2020-01-01"; old.mkdir(parents=True)
    core.prune_dirs(hyg, 30, day)
    ok("retention prunes old date dirs", not old.exists())
    ok("deadman silent right after success", core.deadman(cfg, hyg, time.time(), None) is None)
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    return res
