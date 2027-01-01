"""#59: why the nightly run ended degraded: empty e2e runs counted as ok and emptied the queue, the fix stage planned
before e2e ran, guard reverts that conflicted, ruff missing in the worktree, reports saying `running`."""
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "hygiene"))
from hyglib import core, orchestrator, scan, stagelib  # noqa: E402

CFG = core.load_config(ROOT / "scripts/hygiene/hygiene.yaml")
NOW = dt.datetime(2026, 12, 19, 9, tzinfo=dt.timezone.utc)
QUEUED = [{"spec": "e2e/a.spec.js", "first_seen": "d", "last_seen": "d", "consecutive_nights": 1}]
BROKEN = {"stats": {"expected": 0, "unexpected": 0, "flaky": 0, "skipped": 0}, "errors": [{"message": "Error: Auth failed 500: "}]}


def git(root, *a):
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=a@b", "-c", "user.name=a", *a],
                          capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "repo"
    (r / "frontend/e2e").mkdir(parents=True)
    git(r, "init", "-q", "-b", "workshop")
    git(r, "config", "user.email", "a@b")
    git(r, "config", "user.name", "a")
    (r / ".gitignore").write_text(".h/\n")
    git(r, "add", ".gitignore")
    git(r, "commit", "-qm", "init")
    for k, v in {"HYGIENE_ROOT": r, "HYGIENE_DIR": r / ".h", "HYGIENE_DATE": "2026-12-19", "HYGIENE_PLAN": "{}",
                 "HYGIENE_FORCE": "0"}.items():
        monkeypatch.setenv(k, str(v))
    return r


def stage(name, repo, monkeypatch, report):
    s = stagelib.Stage(name)
    s.set_state(worktree=str(repo))
    (s.hyg / "e2e").mkdir(parents=True, exist_ok=True)
    (s.hyg / "e2e/queue.json").write_text(json.dumps(QUEUED))

    def play(s_, wt, path, specs=(), **kw):
        path.write_text(json.dumps(report))
        return 1, s.dir / "vite.log"

    monkeypatch.setattr(stagelib, "run_playwright", play)
    monkeypatch.setattr(stagelib, "claude_session", lambda *a, **k: {})
    return s


def test_e2e_run_with_no_tests_fails_and_keeps_the_queue(repo, monkeypatch):
    s = stage("e2e", repo, monkeypatch, BROKEN)
    res = stagelib.stage_e2e(s)
    assert res["status"] == "failed" and "Auth failed 500" in res["reason"]
    assert json.loads((s.hyg / "e2e/queue.json").read_text()) == QUEUED
    assert not (s.hyg / "e2e/2026-12-19.json").exists()


def test_e2e_run_with_only_skipped_tests_fails_and_keeps_the_queue(repo, monkeypatch):
    """#202: a skipped test did not execute."""
    s = stage("e2e", repo, monkeypatch, {"stats": {"expected": 0, "unexpected": 0, "flaky": 0, "skipped": 3}})
    res = stagelib.stage_e2e(s)
    assert res["status"] == "failed" and "ran no tests" in res["reason"]
    assert json.loads((s.hyg / "e2e/queue.json").read_text()) == QUEUED


def test_fix_keeps_the_queue_when_the_verify_run_executes_nothing(repo, monkeypatch):
    s = stage("fix", repo, monkeypatch, BROKEN)
    res = stagelib.stage_fix(s)
    assert res["status"] == "degraded" and res["counts"]["queue_left"] == 1
    assert "queue kept" in res["reason"]


def test_fix_session_is_mocked_and_fits_inside_the_stage_timeout(repo, monkeypatch):
    s = stage("fix", repo, monkeypatch, BROKEN)
    calls, clock = [], [1000.0]
    monkeypatch.setattr(stagelib.time, "time", lambda: clock[0])

    def session(s_, wt, prompt, **kw):
        calls.append(kw)
        clock[0] += kw["timeout_min"] * 60          # every session runs to its limit

    monkeypatch.setattr(stagelib, "claude_session", session)
    stagelib.stage_fix(s)
    assert all(c["extra"] == {"E2E_API_TARGET": "http://127.0.0.1:9"} for c in calls)
    budget = s.cfg["stages"]["fix"]["timeout_min"]
    assert calls and sum(c["timeout_min"] for c in calls) + stagelib.VERIFY_ALLOWANCE_MIN < budget


def test_stub_auth_is_fresh_and_decodable(tmp_path, monkeypatch):
    import base64
    monkeypatch.delenv("PLAYWRIGHT_USER", raising=False)
    stagelib.stub_auth(tmp_path)
    st = json.loads((tmp_path / "frontend/e2e/.auth/state.json").read_text())
    part = st["token"].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    assert st["user"] == claims["sub"] == "rambo" and claims["role"] == "admin"
    age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(st["cached_at"])
    assert age < dt.timedelta(minutes=1)


def test_guard_judges_the_net_change_and_never_leaves_conflicts(repo, monkeypatch):
    spec = repo / "frontend/e2e/a.spec.js"
    other = repo / "frontend/e2e/b.spec.js"

    def commit(path, body):
        path.write_text(body)
        git(repo, "add", str(path))
        git(repo, "commit", "-qm", "c")

    commit(spec, "expect(1)\nexpect(2)\n")
    commit(other, "expect(1)\nexpect(2)\n")
    base = git(repo, "rev-parse", "HEAD").strip()
    commit(spec, "expect(9)\n")                          # drops one ...
    commit(spec, "expect(9)\nexpect(2)\n")               # ... and a later commit restores it: net fine
    commit(other, "expect(3)\n")                         # net violation, with a later commit on the same lines
    commit(other, "expect(4)\n")
    s = stagelib.Stage("fix")
    out = stagelib.guard_branch(s, repo, base)
    assert [r["spec"] for r in out] == ["frontend/e2e/b.spec.js"]
    assert other.read_text() == "expect(1)\nexpect(2)\n" and spec.read_text() == "expect(9)\nexpect(2)\n"
    assert not git(repo, "status", "--porcelain", "--untracked-files=no").strip()


def test_commit_refuses_an_unmerged_tree(repo):
    f = repo / "f"
    for branch, body in (("workshop", "base"), ("x", "x"), ("workshop", "y")):
        if branch == "x":
            git(repo, "checkout", "-qb", "x")
        elif body == "y":
            git(repo, "checkout", "-q", "workshop")
        f.write_text(body)
        git(repo, "add", "f")
        git(repo, "commit", "-qm", body)
    assert subprocess.run(["git", "-C", str(repo), "merge", "x"], capture_output=True).returncode != 0
    with pytest.raises(RuntimeError, match="unmerged"):
        stagelib._commit(repo, stagelib.Stage("tighten"), "m")


@pytest.mark.parametrize("claude, expected", [((True, ""), ["fix"]), ((False, "no auth"), [])])
def test_fix_runs_for_specs_queued_by_tonights_e2e(repo, claude, expected):
    ran = []

    def runner(name, ctx):
        ran.append(name)
        if name == "e2e":
            core.write_json(ctx["hyg_dir"] / "e2e/queue.json", QUEUED)
        return {"stage": name, "status": "ok", "duration": 0, "counts": {}, "findings_new": 0}

    orchestrator.run_pipeline(repo, CFG, repo / ".h", now=NOW, stage_runner=runner, loadavg=0, cores=8,
                              index_lock=False, claude_check=lambda: claude, out=lambda *a: None, sweep_dirs=[])
    assert [n for n in ran if n == "fix"] == expected


def test_a_degraded_night_alerts_at_high_priority(repo):
    alerts = []

    def runner(name, ctx):
        return {"stage": name, "status": "degraded" if name == "cleanup" else "ok", "reason": "reverted ruff",
                "duration": 0, "counts": {}, "findings_new": 0}

    orchestrator.run_pipeline(repo, CFG, repo / ".h", now=NOW, stage_runner=runner, loadavg=0, cores=8,
                              index_lock=False, notify=lambda t, m, p="default": alerts.append((m, p)),
                              out=lambda *a: None, sweep_dirs=[])
    assert alerts[-1][1] == "high" and "degraded night: cleanup (reverted ruff)" in alerts[-1][0]


def test_report_status_ignores_the_running_placeholder():
    st = {"status": "running", "stages": {"a": {"status": "degraded"}}}
    assert stagelib._status_so_far(st) == "degraded"


def test_worktree_without_tool_venv_uses_the_main_checkouts(repo, tmp_path):
    wt = tmp_path / "linked"
    git(repo, "worktree", "add", "-q", str(wt), "-b", "side")
    (repo / "tools/hygiene/.venv/bin").mkdir(parents=True)
    assert scan.tools_dir(wt).resolve() == (repo / "tools/hygiene").resolve()
    assert scan.tools_dir(repo) == repo / "tools/hygiene"
