"""#59: a fix session that times out is reported, its uncommitted work is checkpointed and not counted, and the
stage stays inside the time it was really given."""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "hygiene"))
from hyglib import stagelib  # noqa: E402

QUEUED = [{"spec": "e2e/a.spec.js", "first_seen": "d", "last_seen": "d", "consecutive_nights": 1}]
PASSED = {"stats": {"expected": 1, "unexpected": 0, "flaky": 0, "skipped": 0}}


def git(root, *a):
    return subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "workshop")
    git(r, "config", "user.email", "a@b")
    git(r, "config", "user.name", "a")
    (r / ".gitignore").write_text(".h/\n")
    (r / "app.js").write_text("old\n")
    git(r, "add", ".gitignore", "app.js")
    git(r, "commit", "-qm", "init")
    for k, v in {"HYGIENE_ROOT": r, "HYGIENE_DIR": r / ".h", "HYGIENE_DATE": "2026-12-19"}.items():
        monkeypatch.setenv(k, str(v))
    monkeypatch.delenv("HYGIENE_TIMEOUT_S", raising=False)
    return r


def fix_stage(repo, monkeypatch, session, rc=0, report=PASSED):
    s = stagelib.Stage("fix")
    s.set_state(worktree=str(repo))
    (s.hyg / "e2e").mkdir(parents=True, exist_ok=True)
    (s.hyg / "e2e/queue.json").write_text(json.dumps(QUEUED))
    seen = {}

    def play(s_, wt, path, specs=(), timeout=None):
        seen.update(app=(repo / "app.js").read_text(), new=(repo / "new.js").exists(), timeout=timeout)
        if report:
            path.write_text(json.dumps(report))
        return rc, s.dir / "vite.log"

    def prune(cmd, *a, **k):  # stands in for nightly-summary.mjs: a real verify run empties the queue
        if cmd[0] == "node":
            (s.hyg / "e2e/queue.json").write_text("[]")
            return subprocess.CompletedProcess(cmd, 0)
        return real_run(cmd, *a, **k)

    real_run = subprocess.run
    monkeypatch.setattr(stagelib.subprocess, "run", prune)
    monkeypatch.setattr(stagelib, "run_playwright", play)
    monkeypatch.setattr(stagelib, "claude_session", session)
    return s, seen


def test_a_timed_out_session_is_not_ok_even_when_the_queue_empties(repo, monkeypatch):
    s, _ = fix_stage(repo, monkeypatch, lambda *a, **k: {"timeout": True, "seconds": 5400})
    res = stagelib.stage_fix(s)
    assert res["counts"]["queue_left"] == 0
    assert res["status"] == "degraded" and "hit its 90 min timeout" in res["reason"]


def test_a_clean_session_is_ok_and_is_told_its_deadline(repo, monkeypatch):
    prompts = []
    s, _ = fix_stage(repo, monkeypatch, lambda s_, wt, prompt, **k: prompts.append(prompt) or {"is_error": False})
    assert stagelib.stage_fix(s)["status"] == "ok"
    assert prompts[0].startswith("/e2efix ") and "Commit each fix" in prompts[0]


def test_uncommitted_work_is_checkpointed_and_not_verified(repo, monkeypatch):
    def session(*a, **k):
        (repo / "app.js").write_text("half done\n")
        git(repo, "add", "app.js")
        (repo / "new.js").write_text("draft\n")
        return {"timeout": True, "seconds": 60}

    s, seen = fix_stage(repo, monkeypatch, session)
    res = stagelib.stage_fix(s)
    assert seen["app"] == "old\n" and seen["new"] is False
    wip = s.dir / "fix-wip-1"
    assert "+half done" in (wip / "tracked.patch").read_text() and (wip / "new.js").read_text() == "draft\n"
    assert str(wip) in res["reason"] and res["status"] == "degraded"
    assert git(repo, "status", "--porcelain") == ""


def test_symlinked_node_modules_and_ignored_files_stay(repo, monkeypatch, tmp_path):
    (tmp_path / "nm").mkdir()
    (repo / "node_modules").symlink_to(tmp_path / "nm")
    s = stagelib.Stage("fix")
    assert stagelib.park_wip(s, repo, 1) is None
    assert (repo / "node_modules").is_symlink()


def test_the_verify_run_fits_inside_a_shorter_stage_timeout(repo, monkeypatch):
    monkeypatch.setenv("HYGIENE_TIMEOUT_S", "2400")
    minutes = []
    s, seen = fix_stage(repo, monkeypatch, lambda *a, **k: minutes.append(k["timeout_min"]) or {})
    stagelib.stage_fix(s)
    most = 2400 // 60 - 5 - stagelib.VERIFY_ALLOWANCE_MIN
    assert minutes[0] in (most - 1, most)  # whole minutes left, not the configured 90
    assert len(minutes) == 1
    assert 0 < seen["timeout"] <= 2400 - 120


@pytest.mark.parametrize("report", [None, PASSED])  # PASSED: a partial report left by the killed run
def test_a_verify_run_that_times_out_keeps_the_queue(repo, monkeypatch, report):
    s, _ = fix_stage(repo, monkeypatch, lambda *a, **k: {}, rc=124, report=report)
    res = stagelib.stage_fix(s)
    assert res["counts"]["queue_left"] == 1 and "queue kept: timed out" in res["reason"]


def test_a_timed_out_command_takes_its_children_with_it(repo, tmp_path):
    s = stagelib.Stage("fix")
    flag = tmp_path / "child-finished"
    rc = stagelib._run_group(s, ["sh", "-c", f"(sleep 3; touch '{flag}') & wait"], repo, {}, 0.5)
    assert rc == 124
    time.sleep(3)
    assert not flag.exists()


def test_claude_session_timeout_is_recorded_and_the_group_killed(repo, tmp_path, monkeypatch):
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "claude").write_text("#!/bin/sh\nsleep 30\n")
    (stub / "claude").chmod(0o755)
    monkeypatch.setattr(stagelib, "sandbox_env", lambda s_, wt, extra=None: {"PATH": f"{stub}:/bin:/usr/bin"})
    s = stagelib.Stage("fix")
    s.cfg["claude"]["session_timeout_min"] = 0.01
    t0 = time.time()
    sess = stagelib.claude_session(s, repo, "/e2efix")
    assert sess["timeout"] is True and time.time() - t0 < 20
    assert (s.dir / "children.pids").read_text().strip()
