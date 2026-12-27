"""deploy_check.py (#46): pure logic via an injected runner; no network, no ssh."""
import importlib.util
import json
from pathlib import Path

_p = Path(__file__).resolve().parents[2] / "scripts" / "deploy_check.py"
_s = importlib.util.spec_from_file_location("deploy_check", _p)
dc = importlib.util.module_from_spec(_s)
_s.loader.exec_module(dc)


class FakeRunner(dc.Runner):
    def __init__(self, git=None, ssh=None, http=None, ps_alive=False, gh="[]", ratchet_rc=0):
        super().__init__()
        self.git, self.sshmap, self.httpmap = git or {}, ssh or {}, http or {}
        self.alive, self.gh, self.ratchet_rc, self.sleeps = ps_alive, gh, ratchet_rc, 0

    def run(self, cmd, timeout=60):
        if cmd[0] == "git":
            key = " ".join(cmd[3:])
            for k, v in self.git.items():
                if key.startswith(k):
                    return v
            return 0, ""
        if cmd[0] == "gh":
            return 0, self.gh
        if "ratchets.py" in " ".join(cmd):
            return self.ratchet_rc, "bad file\n"
        return 0, ""

    def ssh(self, c, timeout=40):
        for k, v in self.sshmap.items():
            if k in c:
                return v
        return 0, ""

    def http(self, url, timeout=15):
        return self.httpmap.get(url.split(".com")[1], 200)

    def body(self, url, timeout=15):
        return self.health

    health = ""

    def sleep(self, s):
        self.sleeps += 1

    def hygiene_pid_alive(self, pid):
        return self.alive


def test_hooks_path():
    ok = FakeRunner(git={"config": (1, "")})
    assert dc.check_hooks_path(ok) == []
    bad = FakeRunner(git={"config": (0, "/x/scripts/hygiene/hooks\n")})
    msg = dc.check_hooks_path(bad)
    assert msg and "--unset core.hooksPath" in msg[0]
    good = FakeRunner(git={"config": (0, str(dc.REPO / ".git" / "hooks"))})
    assert dc.check_hooks_path(good) == []


def test_hygiene_lock(tmp_path):
    assert dc.check_hygiene_lock(FakeRunner(), tmp_path) == []
    (tmp_path / "lock").mkdir()
    (tmp_path / "lock" / "pid").write_text("123")
    assert dc.check_hygiene_lock(FakeRunner(ps_alive=False), tmp_path) == []
    assert "in progress" in dc.check_hygiene_lock(FakeRunner(ps_alive=True), tmp_path)[0]
    (tmp_path / "lock" / "pid").write_text("junk")
    assert dc.check_hygiene_lock(FakeRunner(ps_alive=True), tmp_path) == []


def test_branches():
    info = []
    r = FakeRunner(git={"rev-list": (0, "1\t0"), "merge-base": (0, "")})
    assert dc.check_branches(r, "dev", info) == [] and len(info) == 3
    r = FakeRunner(git={"rev-list": (0, "0\t2"), "merge-base": (1, "")})
    p = dc.check_branches(r, "prod", [])
    assert any("behind" in x for x in p) and any("fast-forwardable" in x for x in p)
    r = FakeRunner(git={"rev-list": (128, "")})
    assert "cannot compare" in dc.check_branches(r, "dev", [])[0]


def test_ratchets():
    assert dc.check_ratchets(FakeRunner(), []) == []
    assert dc.check_ratchets(FakeRunner(), ["a.py"]) == []
    assert "ratchets failed" in dc.check_ratchets(FakeRunner(ratchet_rc=1), ["a.py"])[0]


def test_e2e(tmp_path):
    r = FakeRunner(git={"rev-parse": (0, "T1\n")})
    assert dc.check_e2e(r, ["backend/x.py"])[0] == []
    f = tmp_path / "e.json"
    assert "missing" in dc.check_e2e(r, ["frontend/a.js"], f)[0][0]
    f.write_text(json.dumps({"status": "pass", "frontend_tree": "T1"}))
    assert dc.check_e2e(r, ["frontend/a.js"], f)[0] == []
    f.write_text(json.dumps({"status": "fail", "frontend_tree": "T0"}))
    assert len(dc.check_e2e(r, ["frontend/a.js"], f)[0]) == 2


def test_pr_count():
    assert dc.pr_count(FakeRunner(gh='[{"number":1},{"number":2}]')) == "open PRs: 2"


def test_unit_drift(monkeypatch):
    r = FakeRunner()
    r.ssh = lambda c, timeout=40: (0, (dc.REPO / "webhook" / c.split("/")[-1]).read_text())
    assert dc.check_unit_drift(r, "dev") == []
    r = FakeRunner(ssh={"cat": (0, "[Service]\nUser=x\n")})
    assert "differs" in dc.check_unit_drift(r, "dev")[0]
    r = FakeRunner(ssh={"cat": (255, "")})
    assert "skipped" in dc.check_unit_drift(r, "prod")[0]


def test_preflight_pass_and_fail(tmp_path):
    out = []
    local = {"cat": (0, "")}
    r = FakeRunner(git={"rev-list": (0, "0\t0"), "merge-base": (0, ""), "diff": (0, "backend/a.py\n")},
                   ssh=local)
    rc = dc.preflight("dev", r, out.append)
    assert any(x.startswith("preflight dev:") for x in out) and rc in (0, 1)
    out.clear()
    r = FakeRunner(git={"rev-list": (0, "0\t1"), "merge-base": (1, ""), "config": (0, "/a/hygiene/hooks")},
                   ssh={"cat": (255, "")})
    assert dc.preflight("dev", r, out.append) == 1
    assert any(x.startswith("FAIL") for x in out)


def test_journal_filter():
    txt = "ok\nTraceback x\nCRITICAL DAILY-CONTENT give up\nCRITICAL PNL-SYNC y\nCRITICAL real"
    assert len(dc._journal_bad(txt)) == 2


def _good_ssh(sha="abc1234"):
    return {"rev-parse": (0, sha + "\n"), "is-active": (0, "active\n"), "journalctl": (0, "fine\n"),
            "ActiveEnterTimestamp": (0, "1000 1090\n")}  # service started 90s AFTER HEAD moved


def test_verify_pass_prod():
    out = []
    r = FakeRunner(ssh=_good_ssh())
    assert dc.verify("prod", "abc1234", r, out=out.append) == 0 and "PASS" in out[0]


def test_verify_fail_retries_then_fails():
    out = []
    r = FakeRunner(ssh=_good_ssh("zzz9999"), http={"/health": 502})
    assert dc.verify("dev", "abc1234", r, interval=120, out=out.append) == 1
    assert r.sleeps == 2 and "FAIL" in out[0] and "502" in out[0]


def test_verify_inactive_and_journal():
    ssh = _good_ssh()
    ssh["is-active"] = (3, "failed\n")
    ssh["journalctl"] = (0, "Traceback boom\n")
    p = dc.verify_once("dev", "abc1234", FakeRunner(ssh=ssh))
    assert any("failed" in x for x in p) and any("Traceback" in x for x in p)


def test_main_usage_and_dry_run(capsys):
    assert dc.main(["bogus"], FakeRunner()) == 2
    assert dc.main(["verify", "dev", "abc1234"], FakeRunner(ssh=_good_ssh())) == 0
    r = dc.Runner(dry_run=True)
    assert r.run(["echo", "x"]) == (0, "") and r.http("https://a.com/health") == 200


def test_http_sends_a_named_user_agent(monkeypatch):
    """The public edge answers 403 to urllib's default agent; verify must send its own."""
    import urllib.request
    seen = {}

    class _R:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake(req, timeout=0):
        seen["ua"] = req.get_header("User-agent")
        return _R()
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    assert dc.Runner().http("https://example.invalid/health") == 200
    assert seen["ua"] == "deploy-check/1.0"


# ---- #52: restart ordering, post-restart 502, split release ----------------------
def test_verify_fails_while_old_process_still_serving():
    """HEAD already matches and /health answers 200, but the service started BEFORE the deploy moved HEAD."""
    ssh = _good_ssh()
    ssh["ActiveEnterTimestamp"] = (0, "2000 1500\n")
    r = FakeRunner(ssh=ssh)
    p = dc.verify_once("prod", "abc1234", r)
    assert len(p) == 1 and "has not restarted" in p[0]
    out = []
    assert dc.verify("prod", "abc1234", FakeRunner(ssh=ssh), interval=240, out=out.append) == 1
    assert "has not restarted" in out[0]


def test_verify_fails_closed_when_restart_time_unreadable():
    ssh = _good_ssh()
    ssh["ActiveEnterTimestamp"] = (1, "")
    assert "cannot tell" in dc.verify_once("dev", "abc1234", FakeRunner(ssh=ssh))[0]


def test_verify_passes_once_restarted_and_endpoints_green():
    r = FakeRunner(ssh=_good_ssh())
    assert dc.verify_once("prod", "abc1234", r) == []


def test_verify_fails_on_502_after_restart_confirmed():
    calls = {"n": 0}

    class R(FakeRunner):
        def http(self, url, timeout=15):
            calls["n"] += 1
            return 200 if calls["n"] <= 2 else 502   # green pass, then 502 on the settle re-check
    out = []
    assert dc.verify("dev", "abc1234", R(ssh=_good_ssh()), out=out.append) == 1
    assert "after restart was confirmed" in out[0] and "502" in out[0]


def test_preflight_held_split_release():
    base = {"rev-list --left-right": (0, "0\t0"), "merge-base --is-ancestor": (1, ""),
            "merge-base dev workshop": (0, "BASE\n"), "rev-list dev...workshop": (0, "h2\nh1\n"),
            "rev-list HELD --not BASE": (0, "h2\nh1\n")}
    info = []
    assert dc.check_branches(FakeRunner(git=base), "dev", info, held=("HELD",)) == []
    assert any("split release" in i for i in info)
    # without --held it still fails, and says how to fix it
    p = dc.check_branches(FakeRunner(git=base), "dev", [])
    assert "diverged" in p[0] and "--held" in p[0]
    # a commit outside the held set keeps failing
    extra = dict(base, **{"rev-list dev...workshop": (0, "h3\nh2\nh1\n")})
    p = dc.check_branches(FakeRunner(git=extra), "dev", [], held=("HELD",))
    assert "1 commit(s) not covered" in p[0]


def test_held_option_parsing():
    assert dc._held_args(["preflight", "dev", "--held", "abc1234"]) == (["abc1234"], ["preflight", "dev"], 1)
    held, _, n = dc._held_args(["preflight", "dev", "--held", "zz"])
    assert held == [] and n == 1
    assert dc.main(["preflight", "dev", "--held", "zz"], FakeRunner()) == 2


def test_verify_accepts_no_restart_for_a_frontend_only_deploy():
    """deploy.sh rebuilds static files and restarts nothing for frontend/docs-only pushes (#52 follow-up)."""
    ssh = _good_ssh()
    ssh["ActiveEnterTimestamp"] = (0, "2000 1500\n")
    ssh["fe_only_since"] = (0, "FE_ONLY\n")
    assert dc.verify_once("dev", "abc1234", FakeRunner(ssh=ssh)) == []
    ssh["fe_only_since"] = (0, "NOT_FE_ONLY\n")
    assert "has not restarted" in dc.verify_once("dev", "abc1234", FakeRunner(ssh=ssh))[0]
    ssh["fe_only_since"] = (1, "")
    assert "has not restarted" in dc.verify_once("dev", "abc1234", FakeRunner(ssh=ssh))[0]


def test_fe_only_check_uses_the_restart_pattern_of_deploy_sh():
    """#52: root markdown and .github never restart the API, backend/ does (same regex as webhook/deploy.sh)."""
    import re
    src = open("scripts/deploy_check.py").read()
    pat = re.search(r"grep -E '\^\(([^']+)\)'", src[src.index("def _frontend_only_since"):]).group(1)
    sh = open("webhook/deploy.sh").read()
    assert pat in sh  # identical alternation lives in deploy.sh's selective-restart test
    rx = re.compile("^(" + pat + ")")
    assert not rx.match("CLAUDE.md") and not rx.match(".github/pull_request_template.md")
    assert not rx.match("frontend/src/lib/x.js") and rx.match("backend/brokers/connections.py")


def test_verify_reports_and_judges_the_market_cycle_heartbeat():
    out = []
    r = FakeRunner(ssh=_good_ssh())
    r.health = '{"ok": true, "market_cycle_heartbeat_age_s": 12.0}'
    assert dc.verify("prod", "abc1234", r, out=out.append) == 0
    assert "heartbeat 12s ago" in out[0]
    r = FakeRunner(ssh=_good_ssh())
    r.health = '{"ok": true, "market_cycle_heartbeat_age_s": 500}'
    out.clear()
    assert dc.verify("prod", "abc1234", r, interval=480, out=out.append) == 1
    assert any("heartbeat is 500s old" in line for line in out), out
    for body in ("<!doctype html>", ""):
        r.health = body
        assert dc.heartbeat_age("prod", r) == dc.NOT_REPORTED


def test_verify_waits_for_the_first_market_cycle_pass():
    class Booting(FakeRunner):
        polls = 0

        def body(self, url, timeout=15):
            self.polls += 1
            return '{"market_cycle_heartbeat_age_s": %s}' % ("null" if self.polls == 1 else "3")

    out = []
    assert dc.verify("prod", "abc1234", Booting(ssh=_good_ssh()), out=out.append) == 0
    r = FakeRunner(ssh=_good_ssh())
    r.health = '{"market_cycle_heartbeat_age_s": null}'
    out.clear()
    assert dc.verify("prod", "abc1234", r, interval=240, out=out.append) == 1
    assert any("no reconcile pass yet" in line for line in out), out
