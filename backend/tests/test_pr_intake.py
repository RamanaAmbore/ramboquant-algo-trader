"""PR intake (scripts/pr_intake.py): injected fake gh/git runners only; no network, no real PR data."""
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "hygiene"))
import pr_intake as pi  # noqa: E402
from hyglib import scan as hscan  # noqa: E402

SHA = "a" * 40
SHA2 = "b" * 40
MB = "c" * 40


def pr(n=7, sha=SHA, **kw):
    d = {"number": n, "title": "Fix thing", "author": {"login": "someone"}, "headRefName": f"fix/{n}", "headRefOid": sha,
         "updatedAt": "2026-12-20T00:00:00Z", "isDraft": False, "isCrossRepository": False, "baseRefName": "workshop"}
    d.update(kw)
    return d


class Fake:
    """Records argv; `rules` maps a predicate on argv -> (rc, out, err) or callable."""

    def __init__(self, prs=None, numstat="1\t1\tbackend/api/x.py\n2\t0\tbackend/tests/test_x.py\n", cherry="+ abc\n",
                 behind="300", ahead="2", merge_rc=0, fail=None):
        self.prs, self.numstat, self.cherry, self.behind, self.ahead, self.merge_rc = prs, numstat, cherry, behind, ahead, merge_rc
        self.fail = fail or {}  # key substring -> (rc, err)
        self.calls = []
        self.envs = []
        self.refs = {}

    def __call__(self, argv, timeout, env=None, cwd=None):
        self.calls.append((list(argv), timeout))
        self.envs.append(env)
        j = " ".join(argv)
        for k, (rc, err) in self.fail.items():
            if k in j:
                return rc, "", err
        if argv[0] == "gh":
            return 0, json.dumps(self.prs), ""
        if argv[1] == "rev-parse":
            n = argv[-1].rsplit("/", 1)[-1]
            return (0, self.refs[n] + "\n", "") if n in self.refs else (1, "", "")
        if argv[1] == "fetch":
            n = argv[-1].split("/")[1].split("/")[0] if False else argv[-1].split(":")[0].split("/")[1]
            self.refs[n] = self.sha_for(n)
            return 0, "", ""
        if argv[1] == "merge-base":
            return 0, MB + "\n", ""
        if argv[1] == "diff":
            return 0, self.numstat, ""
        if argv[1] == "rev-list":
            return 0, (self.behind if ".." in argv[-1] and argv[-1].startswith("refs/pr") else self.ahead) + "\n", ""
        if argv[1] == "cherry":
            return 0, self.cherry, ""
        if argv[1] == "merge-tree":
            return self.merge_rc, "", ""
        return 0, "", ""

    def sha_for(self, n):
        for p in self.prs:
            if str(p["number"]) == n:
                return p["headRefOid"]
        return SHA


def mk(tmp_path, fake, **kw):
    return pi.Intake(repo=tmp_path, runner=fake, sleep=lambda s: None, tmp_root=tmp_path / "tmp", **kw)


def test_scan_parses_and_computes(tmp_path):
    f = Fake(prs=[pr(7)])
    it = mk(tmp_path, f)
    assert it.cmd_scan() == 0
    data = json.loads((it.dir / "prs.json").read_text())
    p = data["prs"]["7"]
    assert p["ahead"] == 2 and p["behind"] == 300 and p["clean_merge"] is True
    assert p["tests"] == ["backend/tests/test_x.py"] and p["backend_tests"] == ["backend/tests/test_x.py"]
    assert p["already_in_base"] is False and p["patches_total"] == 1
    assert list(it.dir.glob("report-*.md")) and "fresh scan" in list(it.dir.glob("report-*.md"))[0].read_text()


def test_patch_ids_already_present_and_conflict(tmp_path):
    it = mk(tmp_path, Fake(prs=[pr(7)], cherry="- a\n- b\n", merge_rc=1))
    it.cmd_scan()
    p = json.loads((it.dir / "prs.json").read_text())["prs"]["7"]
    assert p["already_in_base"] is True and p["patches_present"] == 2 and p["clean_merge"] is False


def test_only_read_gh_subcommands_and_timeouts(tmp_path):
    f = Fake(prs=[pr(7)])
    it = mk(tmp_path, f)
    it.cmd_scan()
    gh = [(a, t) for a, t in f.calls if a[0] == "gh"]
    assert gh and all(tuple(a[1:3]) in {("pr", "list"), ("pr", "view"), ("pr", "diff")} for a, _ in gh)
    assert all(t == pi.GH_TIMEOUT for _, t in gh)
    assert all(t == pi.GIT_TIMEOUT for a, t in f.calls if a[0] == "git")
    with pytest.raises(PermissionError):
        it.call(["gh", "pr", "comment", "7"], 5)
    with pytest.raises(PermissionError):
        it.call(["gh", "pr", "merge", "7"], 5)
    assert not any(a[0] == "gh" and a[2] in ("comment", "merge", "close", "review") for a, _ in f.calls)
    assert not any(a[0] == "git" and a[1] == "push" for a, _ in f.calls)


def test_retry_with_backoff_on_transient_only(tmp_path):
    sleeps = []
    n = {"c": 0}

    def flaky(argv, timeout, env=None, cwd=None):
        n["c"] += 1
        return (1, "", "HTTP 502 Bad Gateway") if n["c"] == 1 else (0, "[]", "")
    it = pi.Intake(repo=tmp_path, runner=flaky, sleep=sleeps.append)
    assert it.gh(["pr", "list"])[0] == 0 and n["c"] == 2 and sleeps
    n["c"] = 0
    it2 = pi.Intake(repo=tmp_path, runner=lambda *a, **k: (n.__setitem__("c", n["c"] + 1) or (1, "", "HTTP 404 not found")), sleep=sleeps.append)
    rc, _, _, kind = it2.gh(["pr", "view", "1"])
    assert kind == "not-found" and n["c"] == 1  # permanent: no retry


@pytest.mark.parametrize("rc,err,kind", [(124, "timeout", "timeout"), (1, "could not resolve host github.com", "offline"),
                                         (1, "HTTP 401 Bad credentials", "auth"), (1, "API rate limit exceeded", "rate-limit"),
                                         (1, "HTTP 404", "not-found"), (127, "", "unavailable")])
def test_classify(rc, err, kind):
    assert pi.classify_error(rc, err) == kind


def test_offline_scan_keeps_cache_and_check_fails_open(tmp_path, capsys):
    good = mk(tmp_path, Fake(prs=[pr(7)]))
    good.cmd_scan()
    off = mk(tmp_path, Fake(prs=[], fail={"gh": (1, "could not resolve host")}))
    assert off.cmd_scan() == 0
    assert json.loads((off.dir / "prs.json").read_text())["prs"]["7"]["head"] == SHA  # cache untouched
    assert off.cmd_check() == 3  # cached undecided PR still reported
    assert "last scan failed" in capsys.readouterr().err
    assert (off.dir / "runs.log").read_text().count("\n") == 2


def test_check_without_any_scan_warns_exit0(tmp_path, capsys):
    it = mk(tmp_path, Fake())
    assert it.cmd_check() == 0 and "no prior scan" in capsys.readouterr().err


def test_check_undecided_decided_and_new_head_reopens(tmp_path):
    f = Fake(prs=[pr(7)])
    it = mk(tmp_path, f)
    it.cmd_scan()
    assert it.cmd_check() == 3
    assert it.cmd_decide(7, "applied", "ok") == 0
    assert it.cmd_check() == 0
    f.prs = [pr(7, sha=SHA2)]
    it.cmd_scan()
    assert it.cmd_check() == 3
    log = (it.dir / "decisions.log").read_text().splitlines()
    assert len(log) == 1 and json.loads(log[0])["pr"] == 7


def test_draft_listed_not_blocking_closed_dropped_other_base_ignored(tmp_path):
    f = Fake(prs=[pr(1, isDraft=True), pr(2, baseRefName="main"), pr(3)])
    it = mk(tmp_path, f)
    it.cmd_scan()
    prs = json.loads((it.dir / "prs.json").read_text())["prs"]
    assert set(prs) == {"1", "3"} and prs["1"]["draft"]
    it.cmd_decide(3, "declined", "")
    assert it.cmd_check() == 0
    f.prs = []  # closed/merged meanwhile
    it.cmd_scan()
    assert json.loads((it.dir / "prs.json").read_text())["prs"] == {}


def test_fork_flagged_and_per_pr_isolation(tmp_path):
    f = Fake(prs=[pr(1, isCrossRepository=True), pr(2), pr(3)], fail={"pull/2/head": (1, "couldn't find remote ref")})
    it = mk(tmp_path, f)
    assert it.cmd_scan() == 0
    prs = json.loads((it.dir / "prs.json").read_text())["prs"]
    assert prs["1"]["fork"] and prs["1"]["error"] is None and prs["3"]["error"] is None
    assert "not-found" in prs["2"]["error"] and len(it.errors) == 1  # deleted branch: only PR 2 errors
    assert it.cmd_check() == 3


def test_unchanged_head_skips_refetch(tmp_path):
    f = Fake(prs=[pr(7)])
    it = mk(tmp_path, f)
    it.cmd_scan()
    first = sum(1 for a, _ in f.calls if a[:2] == ["git", "fetch"])
    it.cmd_scan()
    assert first == 1 and sum(1 for a, _ in f.calls if a[:2] == ["git", "fetch"]) == 1


def test_force_pushed_new_head_refetches(tmp_path):
    f = Fake(prs=[pr(7)])
    it = mk(tmp_path, f)
    it.cmd_scan()
    f.prs = [pr(7, sha=SHA2)]
    it.cmd_scan()
    assert sum(1 for a, _ in f.calls if a[:2] == ["git", "fetch"]) == 2


def test_binary_and_huge_diff_capped(tmp_path):
    ns = "".join(f"1\t1\tfile{i}.py\n" for i in range(900)) + "-\t-\timg.png\n"
    it = mk(tmp_path, Fake(prs=[pr(7)], numstat=ns))
    it.cmd_scan()
    p = json.loads((it.dir / "prs.json").read_text())["prs"]["7"]
    assert len(p["files"]) == pi.MAX_FILES and p["files_capped"]
    it2 = mk(tmp_path / "b", Fake(prs=[pr(7)], numstat="-\t-\timg.png\n"))
    it2.cmd_scan()
    assert json.loads((it2.dir / "prs.json").read_text())["prs"]["7"]["binary"] == ["img.png"]


def test_untrusted_text_sanitised(tmp_path):
    evil = "\x1b[31mred\x1b[0m; rm -rf / $(id) `x` | \x07bell\nnewline ghp_" + "A" * 30
    assert "\x1b" not in pi.sanitize(evil) and "\n" not in pi.sanitize(evil) and "ghp_" not in pi.sanitize(evil)
    f = Fake(prs=[pr(7, title=evil, headRefName="fix/$(touch pwned)")])
    it = mk(tmp_path, f)
    it.cmd_scan()
    rep = list(it.dir.glob("report-*.md"))[0].read_text()
    assert "\x1b" not in rep and "ghp_" not in rep
    # metacharacters are data: never part of any argv, no shell
    assert not any("rm -rf" in " ".join(a) or "touch pwned" in " ".join(a) for a, _ in f.calls)
    assert all(isinstance(a, list) for a, _ in f.calls)
    assert not pi.valid_ref("fix/$(touch pwned)") and not pi.valid_ref("--upload-pack=x") and pi.valid_ref("fix/ok-1.2")
    with pytest.raises(ValueError):
        pi.as_pr_number("7; rm -rf /")
    assert pi.main(["decide", "7;ls", "applied"], intake=it) == 2


def test_decide_atomic_and_corrupt_state_recovery(tmp_path, capsys):
    f = Fake(prs=[pr(7)])
    it = mk(tmp_path, f)
    it.cmd_scan()
    it.cmd_decide(7, "deferred", "later")
    assert not list(it.dir.glob(".*.tmp"))
    (it.dir / "state.json").write_text("{not json")
    assert it.cmd_check() == 3  # recovered: empty state, PR undecided again
    assert list(it.dir.glob("state.json.corrupt-*")) and "corrupt" in capsys.readouterr().err
    (it.dir / "state.json").write_text(json.dumps({"schema": 99, "decisions": {}}))
    assert it.load_state()["decisions"] == {} and len(list(it.dir.glob("state.json.corrupt-*"))) >= 1
    assert it.cmd_decide(7, "bogus", "") == 2


def test_lock_blocks_concurrent_writer(tmp_path):
    a = mk(tmp_path, Fake(), lock_timeout=0.3)
    held, release = threading.Event(), threading.Event()

    def holder():
        with a.lock():
            held.set()
            release.wait(5)
    t = threading.Thread(target=holder)
    t.start()
    held.wait(5)
    b = mk(tmp_path, Fake(), lock_timeout=0.3)
    with pytest.raises(pi.LockTimeout):
        with b.lock():
            pass
    release.set()
    t.join()
    with b.lock():
        pass


def test_stale_probe_sweep(tmp_path):
    tmp = tmp_path / "tmp"
    old, new = tmp / "pr_probe_old", tmp / "pr_probe_new"
    old.mkdir(parents=True)
    new.mkdir()
    past = time.time() - 3 * 3600
    os.utime(old, (past, past))
    it = mk(tmp_path, Fake())
    it.sweep_stale()
    assert not old.exists() and new.exists()


def test_probe_env_scrubbed_no_secret_symlink_and_cleanup_on_failure(tmp_path, monkeypatch):
    for k in ("GH_TOKEN", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "SOME_API_KEY"):
        monkeypatch.setenv(k, "x")
    (tmp_path / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "backend" / "config").mkdir(parents=True)
    (tmp_path / "backend" / "config" / "secrets.yaml").write_text("s: 1")
    f = Fake(prs=[pr(7)])
    links = []
    orig = os.symlink

    def spy(src, dst, *a, **k):
        links.append((str(src), str(dst)))
        return orig(src, dst, *a, **k)
    monkeypatch.setattr(os, "symlink", spy)
    base = f.__call__
    seen_envs = []

    def runner(argv, timeout, env=None, cwd=None):
        if argv[1:3] == ["worktree", "add"]:
            Path(argv[-2]).mkdir(parents=True)
        if argv[0].endswith("pytest"):
            seen_envs.append(env)
            f.calls.append((list(argv), timeout))
            return 1, "1 failed", ""
        return base(argv, timeout, env=env, cwd=cwd)
    it = pi.Intake(repo=tmp_path, runner=runner, sleep=lambda s: None, tmp_root=tmp_path / "tmp")
    (tmp_path / "tmp").mkdir()
    it.cmd_scan()
    assert it.cmd_probe(7) == 0
    assert [os.path.basename(s) for s, _ in links] == ["venv"] and not any("secrets" in s for s, _ in links)
    pytest_envs = seen_envs
    assert pytest_envs and all(e and e.get("PYTEST_RUNNING") == "1" for e in pytest_envs)
    for e in pytest_envs:
        assert not any(k in e for k in ("GH_TOKEN", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "SOME_API_KEY"))
    assert not list((tmp_path / "tmp").glob("pr_probe_*"))  # temp worktree removed despite failing tests
    assert any(a[1:3] == ["worktree", "remove"] for a, _ in f.calls)
    assert "FAIL" in (it.dir / "probe-7.md").read_text()
    assert any(t == pi.PYTEST_TIMEOUT for (a, t) in f.calls if a[0].endswith("pytest"))


def test_probe_cleans_up_when_checkout_raises_and_frontend_only_manual(tmp_path):
    (tmp_path / "tmp").mkdir()
    f = Fake(prs=[pr(7)], fail={"checkout": (1, "bad object")})
    it = mk(tmp_path, f)
    it.cmd_scan()
    it.cmd_probe(7)
    assert not list((tmp_path / "tmp").glob("pr_probe_*"))
    g = Fake(prs=[pr(8)], numstat="1\t1\tfrontend/e2e/a.spec.js\n")
    it2 = mk(tmp_path / "fe", g)
    it2.cmd_scan()
    it2.cmd_probe(8)
    assert "manual probe" in (it2.dir / "probe-8.md").read_text()


def test_hygiene_hook_inert_without_enabled_file(tmp_path):
    calls = []
    assert hscan.pr_intake_findings(tmp_path, run=lambda *a, **k: calls.append(a)) == []
    assert calls == []
    (tmp_path / ".claude" / "pr_intake").mkdir(parents=True)
    (tmp_path / ".claude" / "pr_intake" / "enabled").write_text("")

    class R:
        returncode, stdout = 3, "undecided: 2\n"
    out = hscan.pr_intake_findings(tmp_path, run=lambda *a, **k: R)
    assert out and out[0]["n"] == 2 and "2 open PRs undecided" in out[0]["snippet"]

    def boom(*a, **k):
        raise OSError("x")
    assert hscan.pr_intake_findings(tmp_path, run=boom) == []  # fail-open


def test_gitignore_covers_state_dir():
    assert ".claude/pr_intake/" in (ROOT / ".gitignore").read_text()
