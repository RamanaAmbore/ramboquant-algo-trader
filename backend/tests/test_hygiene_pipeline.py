"""Hygiene pipeline (scripts/hygiene): config, due/resume/skip-if-unchanged/weekly gating, lock, baseline diff,
masking (+parity with utils.mask_account_in_text), ratchets, assertion guard, retention, dead-man, selftest."""
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "hygiene"))
from hyglib import core, orchestrator, scan, selftest  # noqa: E402

UTC = dt.timezone.utc
CFG = core.load_config(ROOT / "scripts/hygiene/hygiene.yaml")


def at(h, m=0, d=19, mo=12):  # UTC wall time on 2026-12-<d>
    return dt.datetime(2026, mo, d, h, m, tzinfo=UTC)


# ---- config
def test_config_parses_and_has_all_stages():
    assert core.enabled_stages(CFG) == core.STAGE_ORDER
    assert CFG["schedule"]["start_ist"] == "01:30" and CFG["claude"]["monthly_budget_usd"] > 0


@pytest.mark.parametrize("bad", [{"schedule": {"start_ist": "25:99"}}, {"stages": {"nope": {"enabled": True}}},
                                 {"stages": {"scan": {"cadence": "hourly", "depends_on": []}}},
                                 {"stages": {"scan": {"depends_on": ["ghost"]}}}])
def test_config_rejects_bad(bad):
    with pytest.raises(core.ConfigError):
        core.validate_config(core._merge(core.DEFAULTS, bad))


# ---- due logic
def test_due_not_before_start_and_catches_up_after(tmp_path):
    assert core.due(CFG, tmp_path, at(19, 59, d=18))[0] == "skip"           # 01:29 IST on the 19th
    assert core.due(CFG, tmp_path, at(20, 0, d=18))[0] == "run"             # 01:30 IST
    assert core.due(CFG, tmp_path, at(9, 0))[0] == "run"                    # 14:30 IST: woke late, still due (no window)


def test_due_marker_makes_it_a_noop_and_force_overrides(tmp_path):
    p = core.marker_path(tmp_path, "2026-12-19"); p.parent.mkdir(parents=True); p.write_text("1")
    assert core.due(CFG, tmp_path, at(9, 0))[0] == "skip"
    assert core.due(CFG, tmp_path, at(9, 0), force=True)[0] == "run"


def test_due_resume_attempts_and_wall_cap(tmp_path):
    st = core.new_state("2026-12-19")
    core.write_json(core.state_path(tmp_path, "2026-12-19"), st)
    assert core.due(CFG, tmp_path, at(9, 0))[0] == "resume"
    st["attempts"] = 3; core.write_json(core.state_path(tmp_path, "2026-12-19"), st)
    assert core.due(CFG, tmp_path, at(9, 0))[0] == "skip"
    st["attempts"] = 1; st["first_start_epoch"] = at(9, 0).timestamp() - 10 * 3600; core.write_json(core.state_path(tmp_path, "2026-12-19"), st)
    assert "wall cap" in core.due(CFG, tmp_path, at(9, 0))[1]


def test_ist_date_boundary():
    assert core.ist_date(at(18, 29, d=18)) == "2026-12-18" and core.ist_date(at(18, 30, d=18)) == "2026-12-19"


def test_courtesy_skip_index_lock_load_and_cutoff():
    assert "index.lock" in core.courtesy_skip(CFG, at(21, 0, d=18), True, 0.1, 4)
    assert "load" in core.courtesy_skip(CFG, at(21, 0, d=18), False, 9.0, 4)
    assert core.courtesy_skip(CFG, at(21, 0, d=18), False, 0.1, 4) is None
    assert core.courtesy_skip(CFG, at(5, 0), True, 9.0, 4) is None          # 10:30 IST: past the cutoff


# ---- cadence / skip-if-unchanged / weekly gating
def test_weekly_requires_sunday_and_enable_file(tmp_path):
    (tmp_path / ".claude/.hygiene").mkdir(parents=True)
    sunday, monday = at(9, 0, d=20), at(9, 0, d=21)       # 2026-12-20 is a Sunday (IST same day at 14:30)
    assert core.weekly_due(CFG, sunday, tmp_path)[0] is False                    # no enable file: default OFF
    (tmp_path / ".claude/.hygiene/weekly.enabled").write_text("")
    assert core.weekly_due(CFG, sunday, tmp_path)[0] is True
    assert core.weekly_due(CFG, monday, tmp_path)[0] is False


def test_classify_change():
    assert core.classify_change(None, "b", []) == "unknown"
    assert core.classify_change("a", "a", []) == "unchanged"
    assert core.classify_change("a", "b", ["docs/x.md", "CLAUDE.md"]) == "docs-only"
    assert core.classify_change("a", "b", ["docs/x.md", "backend/api/x.py"]) == "code"


def test_stage_plan_skip_if_unchanged_docs_only_weekly_and_claude():
    p = core.stage_plan(CFG, at(9), "unchanged", True, False, True)
    assert p["scan"] == "run" and p["publish"] == "run"
    assert p["verify"].startswith("skip") and p["e2e"].startswith("skip") and p["fix"].startswith("skip")
    p = core.stage_plan(CFG, at(9), "docs-only", False, True, True)
    assert p["e2e"].startswith("skip") and p["verify"] == "run:lite" and p["weekly"] == "run"
    p = core.stage_plan(CFG, at(9), "code", True, False, False)
    assert p["e2e"] == "run" and p["fix"] == "skip:claude-unavailable" and p["weekly"] == "skip:weekly-gated"
    p = core.stage_plan(CFG, at(9), "code", False, False, True)
    assert p["fix"] == "skip:queue empty"
    assert core.stage_plan(CFG, at(9), "unchanged", False, False, True, force=True)["e2e"] == "run"


def test_dependency_failure_blocks_dependent_stage():
    st = {"stages": {"e2e": {"status": "failed"}, "verify": {"status": "degraded"}}}
    assert core.ready_to_run(CFG, "fix", st)[0] is False
    assert core.ready_to_run(CFG, "tighten", st)[0] is True


# ---- lock / stale pid
def test_lock_exclusive_and_stale_pid_reclaimed(tmp_path):
    lk = tmp_path / "lock"
    alive = lambda pid: "hygiene/run.sh"
    assert core.lock_acquire(lk, 111, pid_cmd=alive) is True
    assert core.lock_acquire(lk, 222, pid_cmd=alive) is False              # live holder
    assert core.lock_acquire(lk, 222, pid_cmd=lambda p: "") is True        # dead pid -> reclaimed
    assert (lk / "pid").read_text() == "222"
    assert core.lock_acquire(lk, 333, pid_cmd=lambda p: "/usr/bin/vim") is True  # pid reused by an unrelated process
    core.lock_release(lk); assert not lk.exists()


# ---- baseline NEW vs total
def mk(check, file, rule, snip, n=1):
    return {"check": check, "file": file, "rule": rule, "snippet": snip, "severity": "P3", "n": n}


def test_baseline_diff_new_vs_total_ignores_line_numbers():
    base = core.baseline_from([mk("a", "f.py", "r", "x = 1", 2), mk("b", "g.py", "r", "y")])
    f_moved = dict(mk("a", "f.py", "r", "x   =  1", 2), line=999)      # whitespace/line drift is not new
    new, totals = core.diff_baseline([f_moved, mk("b", "g.py", "r", "y"), mk("a", "h.py", "r", "z")], base)
    assert [f["file"] for f in new] == ["h.py"] and totals == {"a": 3, "b": 1}
    new, _ = core.diff_baseline([mk("a", "f.py", "r", "x = 1", 3)], base)   # count grew above baseline
    assert len(new) == 1
    assert core.diff_baseline([mk("a", "f.py", "r", "x = 1", 1)], base)[0] == []   # shrink is fine


# ---- masking
def test_mask_text_masks_accounts_and_secrets():
    t = core.mask_text("acct ZG0790 and DH3747 api_key=abcdefghijk123456 AIza" + "x" * 35)
    assert "ZG0790" not in t and "DH3747" not in t and "abcdefghijk123456" not in t and "AIza" + "x" * 35 not in t
    assert "ZG####" in t


def test_mask_text_parity_with_backend_helper():
    from backend.shared.helpers import utils
    for s in ["ZG0790 held NIFTY", "orders DH3747, DH6847 failed", "GR87DF ok", "plain text 12345", "XYZ12 short"]:
        assert core.mask_text(s) == utils.mask_account_in_text(s), s


def test_finding_snippets_are_masked():
    assert "0790" not in scan.F("x", "f", "r", "account ZG0790 leaked")["snippet"]


def test_report_and_digest_never_contain_raw_account():
    d = core.build_digest("2026-12-19", {"status": "ok", "stages": {}}, {"reasons": ["stage failed for ZJ6294"]})
    assert "ZJ6294" not in d


# ---- ratchets
def test_ratchet_violations_and_shrink_only_update():
    assert core.ratchet_violations({"a": 3, "b": 1}, {"a": 3}) == ["b: 1 > 0"]
    assert core.ratchet_update({"a": 2, "b": 0}, {"a": 3, "b": 1}) == {"a": 2}
    with pytest.raises(ValueError):
        core.ratchet_update({"a": 4}, {"a": 3})
    with pytest.raises(ValueError):
        core.ratchet_update({"new": 1}, {"a": 3})            # undefined == 0, never silently added
    assert core.ratchet_update({"new": 1}, {}, bootstrap=True) == {"new": 1}


def test_file_size_ratchet():
    allow = {"big.py": 3000}
    assert core.file_size_check({"big.py": 3000}, allow) == []
    assert "big.py" in core.file_size_check({"big.py": 3001}, allow)[0]
    assert core.file_size_check({"new.py": 1501}, allow) and core.file_size_check({"new.svelte": 1201}, allow)
    assert core.file_size_check({"new.py": 1500, "new.svelte": 1200, "x.js": 99999}, allow) == []


# ---- assertion-count guard
SPEC = "test('a', async()=>{ expect(1).toBe(1); expect(2).toBe(2); });\ntest('b', async()=>{ await expect(p).toBeVisible(); });\n"


def test_assertion_guard():
    assert core.count_expects(SPEC) == 3 and core.count_tests(SPEC) == 2
    assert core.assertion_guard(SPEC, SPEC + "test('c',()=>{expect(3)})")[0]
    assert not core.assertion_guard(SPEC, SPEC.replace("expect(2).toBe(2);", ""))[0]
    assert not core.assertion_guard(SPEC, "test('a', ()=>{ expect(1);expect(2);expect(3); });")[0]   # test count dropped
    assert not core.assertion_guard(SPEC, None)[0] and core.assertion_guard(SPEC, None, True)[0]
    assert core.count_expects("// expect(1)\n/* expect(2) */ expect(3)") == 1   # comments ignored


# ---- retry / retention / budget / deadman / trend
def test_run_cmd_retries_then_gives_up_and_never_prompts():
    sleeps = []
    rc, _, _, n = core.run_cmd(["false"], 5, retries=2, backoffs=(1, 2), sleep=sleeps.append)
    assert rc != 0 and n == 3 and sleeps == [1, 2]
    assert core.run_cmd(["definitely-not-a-binary"], 5)[0] == 127
    assert core.run_cmd(["sleep", "5"], 1, retries=0)[0] == 124


def test_retention_prunes_old_dirs_and_reports(tmp_path):
    for d in ("2026-10-01", "2026-12-01"):
        (tmp_path / d).mkdir()
    assert core.prune_dirs(tmp_path, 30, "2026-12-19") == ["2026-10-01"] and (tmp_path / "2026-12-01").exists()
    a = tmp_path / "audits"; a.mkdir()
    for d in ("2026-08-01", "2026-12-10"):
        (a / f"HYGIENE_{d}.md").write_text("x")
    assert core.prune_reports(a, 90, "2026-12-19") == ["HYGIENE_2026-08-01.md"]


def test_claude_budget_disables_when_exceeded(tmp_path):
    d = tmp_path / "2026-12-10"; d.mkdir()
    core.write_json(d / "state.json", {"claude": {"sessions": [{"cost_usd": 30.0}]}})
    assert core.claude_allowed(CFG, tmp_path, at(9))[0] is False
    assert core.claude_allowed(CFG, tmp_path, at(9, d=1, mo=1))[0] is True


def test_deadman_grace_threshold_and_once_per_day(tmp_path):
    now = time.time()
    assert core.deadman(CFG, tmp_path, now, installed_epoch=now - 3600) is None            # fresh install: grace
    assert core.deadman(CFG, tmp_path, now, installed_epoch=now - 40 * 3600) is not None
    assert core.deadman(CFG, tmp_path, now, installed_epoch=now - 40 * 3600) is None       # once per IST day
    tmp2 = tmp_path / "b"; core.write_json(tmp2 / "last_success.json", {"epoch": now - 3600, "date": "x"})
    assert core.deadman(CFG, tmp2, now) is None


def test_trend_and_regression_vs_median():
    t = {}
    for i in range(1, 8):
        core.update_trend(t, f"2026-12-0{i}", {"counts": {"ssot": 10}})
    core.update_trend(t, "2026-12-08", {"counts": {"ssot": 14}})
    assert core.regressions_vs_median(t, "2026-12-08") == ["ssot: 14 vs 7-night median 10"]
    core.update_trend(t, "2026-12-09", {"stages": {"e2e": "degraded"}}); core.update_trend(t, "2026-12-10", {"stages": {"e2e": "degraded"}})
    core.update_trend(t, "2026-12-11", {"stages": {"e2e": "degraded"}})
    assert core.consecutive_degraded(t, "e2e", 3)


def test_digest_unchanged_and_normal():
    assert "no changes since abc123" in core.build_digest("d", {}, {"unchanged_sha": "abc123", "new_findings": 2})
    d = core.build_digest("d", {"status": "ok", "stages": {"scan": {"status": "ok"}}}, {"new_findings": 3, "branch": "hygiene/d", "queue": 1})
    assert "scan=ok" in d and "hygiene/d" in d


def test_sleep_gap_recorded_on_resume(tmp_path):
    core.begin_attempt(tmp_path, "2026-12-19", CFG, 1000.0)
    st = core.begin_attempt(tmp_path, "2026-12-19", CFG, 1000.0 + 4000)
    assert st["sleep_gaps"] and st["attempts"] == 2


# ---- orchestrator end-to-end with stubs
def test_selftest_all_pass():
    res = selftest.run_selftest()
    assert res and all(ok for _, ok, _ in res), [r for r in res if not r[1]]


def test_dry_run_creates_nothing(tmp_path):
    repo = tmp_path / "r"; repo.mkdir()
    import subprocess
    subprocess.run(["git", "init", "-q", "-b", "workshop", str(repo)], check=True)
    lines = []
    orchestrator.run_pipeline(repo, CFG, repo / ".claude/.hygiene", now=at(9), dry_run=True, out=lines.append)
    assert any("stage scan" in l for l in lines) and not (repo / ".claude").exists()


def test_failed_dependency_marks_pipeline_failed_and_alerts(tmp_path):
    import subprocess
    repo = tmp_path / "r"; repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "workshop", str(repo)], check=True)
    alerts = []
    runner = lambda n, c: {"stage": n, "status": "failed" if n == "e2e" else "ok", "duration": 0, "counts": {}, "findings_new": 0, "reason": "boom"}
    r = orchestrator.run_pipeline(repo, CFG, repo / ".h", now=at(9), stage_runner=runner, notify=lambda *a: alerts.append(a),
                                  loadavg=0, cores=2, index_lock=False, out=lambda *_: None, sweep_dirs=[], claude_check=lambda: (True, ""))
    assert r["status"] == "failed" and r["state"]["stages"]["fix"]["status"] == "skipped"
    assert alerts and "attention" in alerts[-1][0]


def test_main_checkout_dirtied_triggers_alert(tmp_path):
    import subprocess
    repo = tmp_path / "r"; repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "workshop", str(repo)], check=True)
    alerts = []
    def runner(n, c):
        if n == "scan":
            (repo / "stray.txt").write_text("x")
        return {"stage": n, "status": "ok", "duration": 0, "counts": {}, "findings_new": 0}
    orchestrator.run_pipeline(repo, CFG, repo / ".h", now=at(9), stage_runner=runner, notify=lambda *a: alerts.append(a),
                              loadavg=0, cores=2, index_lock=False, out=lambda *_: None, sweep_dirs=[], claude_check=lambda: (True, ""))
    assert any("dirtied" in a[0] for a in alerts)


def test_claude_unavailable_skips_fix_alerts_once(tmp_path):
    import subprocess
    repo = tmp_path / "r"; repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "workshop", str(repo)], check=True)
    alerts = []
    ran = []
    def runner(n, c):
        ran.append(n); return {"stage": n, "status": "ok", "duration": 0, "counts": {}, "findings_new": 0}
    core.write_json(repo / ".h/e2e/queue.json", [{"spec": "x.spec.js"}])
    r = orchestrator.run_pipeline(repo, CFG, repo / ".h", now=at(9), stage_runner=runner, notify=lambda *a: alerts.append(a),
                                  loadavg=0, cores=2, index_lock=False, out=lambda *_: None, sweep_dirs=[],
                                  claude_check=lambda: (False, "auth expired"))
    assert "fix" not in ran and "scan" in ran and any("claude unavailable" in a[0] for a in alerts)


# ---- scan checks on a synthetic repo
def test_scan_checks_detect_and_stay_masked(tmp_path):
    import subprocess
    r = tmp_path / "repo"; (r / "backend/api").mkdir(parents=True); (r / "frontend/src/lib").mkdir(parents=True)
    (r / "backend/api/x.py").write_text("import os\nfrom datetime import date\nx = date.today()\ntry:\n    pass\nexcept Exception:\n    pass\n# account ZG0790\n")
    (r / "frontend/src/lib/A.svelte").write_text("<script>const ok = /(CE|PE)$/.test(s)</script>\n<style>\n.foo-btn { color: #fbbf24; z-index: 99; border-radius: 6px }\n</style>")
    (r / ".gitignore").write_text("secrets.yaml\n")
    subprocess.run(["git", "init", "-q", str(r)], check=True); subprocess.run(["git", "-C", str(r), "add", "."], check=True)
    ctx = scan.Ctx(r)
    ssot = scan.check_ssot(ctx)
    assert {f["rule"] for f in ssot} >= {"ce-pe-regex", "naive-now"}
    assert any(f["rule"] == "local-btn-pill-badge-class" for f in scan.check_shared_drift(ctx))
    assert {"raw-hex", "raw-z-index", "raw-border-radius"} <= {f["rule"] for f in scan.check_css_vars(ctx)}
    sec = scan.check_secrets(ctx)
    assert any(f["check"] == "account_ids" for f in sec) and all("0790" not in json.dumps(f) for f in sec)
    assert any(f["rule"] == "except-exception-pass" for f in scan.check_backend_quality(ctx))
