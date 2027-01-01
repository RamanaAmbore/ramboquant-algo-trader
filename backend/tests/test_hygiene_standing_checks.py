"""The four standing checks (stale code, reuse, derivation outside stores, SSOT): detection, baseline seeding,
report section, the change-time command and its pre-push block. Runs on scratch git repos."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "hygiene"))
import standing_check  # noqa: E402
from hyglib import core, scan, standing  # noqa: E402

HOOK = ROOT / "tools" / "hooks" / "pre-push"
BODY = """    total = 0
    for row in rows:
        total += row["value"] * row["weight"]
    return total / len(rows) if rows else 0
"""
GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


@pytest.fixture(autouse=True)
def _clean_git_env(monkeypatch):
    for k in list(os.environ):
        if k.startswith("GIT_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)


def _git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=repo,
                          env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()


def _write(repo, files):
    for name, text in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def _commit(repo, files, msg="c"):
    _write(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _commit(r, {"backend/base.py": "def used():\n    return 1\n\n\nused()\n",
                "backend/run.py": "from backend import base\n"})
    return r


def _run(repo, names):
    return [f for n in names for f in standing.CHECKS[n](standing_check.Tree(repo))]


def _rules(findings):
    return {(f["rule"], f["file"]) for f in findings}


def test_stale_symbols(repo):
    _write(repo, {
        "backend/orphan.py": "def nobody_calls_me():\n    return 1\n",
        "backend/hooks.py": "import smtplib\n\n\nclass S(smtplib.SMTP):\n    def _get_socket(self):\n        return 1\n\n\n"
                            "@register\ndef decorated_handler():\n    return 1\n\n\ndef only_tested():\n    return 1\n\n\n"
                            "NAME = 'by_string'\n\n\ndef by_string():\n    return 1\n\n\nx = S\n",
        "backend/tests/test_h.py": "from backend.hooks import only_tested\n",
        "backend/uses.py": "from backend import hooks\nimport backend.uses\n"})
    got = _rules(_run(repo, ["stale_symbols"]))
    assert ("unreferenced-definition", "backend/orphan.py") in got
    assert ("module-named-nowhere", "backend/orphan.py") in got
    assert ("referenced-only-by-tests", "backend/hooks.py") in got
    names = {f["snippet"] for f in _run(repo, ["stale_symbols"])}
    assert {"nobody_calls_me", "only_tested", "orphan"} <= names
    assert not names & {"_get_socket", "decorated_handler", "by_string", "used"}


def test_identical_functions_python_and_svelte(repo):
    js = "function avg(rows) {\n" + "  const total = rows.reduce((acc, row) => acc + row.value * row.weight, 0);\n" \
         "  const count = rows.filter((row) => row.weight > 0).length;\n  return count ? total / count : 0;\n}\n"
    _write(repo, {"backend/one.py": "def mean(rows):\n" + BODY, "backend/two.py": "def mean2(rows):\n" + BODY,
                  "frontend/src/lib/a.js": "export " + js, "frontend/src/lib/B.svelte": "<script>\n" + js + "</script>\n"})
    got = _run(repo, ["dup_functions"])
    assert sorted(f["file"] for f in got) == ["backend/two.py", "frontend/src/lib/a.js"]  # every copy after the first


def test_derivation(repo):
    _write(repo, {
        "frontend/src/lib/C.svelte": "<script>\n  const a = (ltp - prev_close) * qty;\n  const b = row.ltp * row.quantity;\n"
                                     "  const c = (x - close) / close * 100;\n  fetchPositions();\n  const d = r.prev_close;\n"
                                     "  // (ltp - avg) * qty in a comment\n</script>\n",
        "frontend/src/lib/data/store.js": "export const v = ltp * qty; fetchPositions();\n"})
    ctx = standing_check.Tree(repo)
    got = standing.check_derivation(ctx)
    rules = {f["rule"] for f in got}
    assert {"inline-pnl-arithmetic", "inline-market-value", "inline-change-percent", "book-fetch-outside-store"} <= rules
    assert not [f for f in got if f["file"] == "frontend/src/lib/data/store.js"]
    if shutil.which("node"):
        assert "guard-rawCloseRead" in rules and not ctx.tool_errors


def test_ssot_extra(repo):
    _write(repo, {
        "backend/api/a.py": "LOT_LIMIT = 25\nSEEN = set()\nFLAG = False\n",
        "backend/api/b.py": "LOT_LIMIT = 25\nSEEN = set()\nFLAG = False\nTABLE = 1000\n",
        "backend/api/c.py": "TABLE = 2000\nx = q['ohlc']['close']\ny = {'NSE', 'BSE', 'MCX'}\n"
                            "sql = 'SELECT COALESCE(previous_close, ltp) FROM daily_book'\n"})
    got = standing.check_ssot_extra(standing_check.Tree(repo))
    by = {}
    for f in got:
        by.setdefault(f["rule"], []).append(f)
    assert sorted(f["file"] for f in by["constant-defined-in-several-files"]) == ["backend/api/a.py", "backend/api/b.py"]
    assert {f["snippet"] for f in by["constant-defined-in-several-files"]} == {"LOT_LIMIT"}
    assert {f["snippet"] for f in by["constant-name-with-different-values"]} == {"TABLE"}
    assert {"guard-ohlc_close", "guard-exchange_set", "prev-close-coalesce"} <= set(by)


def _f(check, snippet, rule="r", file="a.py"):
    return {"check": check, "file": file, "rule": rule, "snippet": snippet, "severity": "P3", "n": 1, "line": 1}


def test_seeding_happens_once_and_never_hides_old_checks():
    base = core.baseline_from([_f("ssot", "old")])
    first = [_f("ssot", "old"), _f("stale_specs", "spec"), _f("derivation", "debt")]
    assert "derivation" in standing.seed_baseline(base, first, {"derivation"})
    new, _ = core.diff_baseline(first, base)
    assert [f["check"] for f in new] == ["stale_specs"]  # an old check with no baseline key still reports
    later = first + [_f("derivation", "added")]
    assert standing.seed_baseline(base, later, {"derivation"}) == []
    assert "added" in {f["snippet"] for f in core.diff_baseline(later, base)[0]}


def test_seeding_skips_a_check_that_did_not_run_cleanly():
    base = core.baseline_from([])
    assert standing.seed_baseline(base, [], {"ssot"}) == [] and base["seeded"] == []


def test_standing_section_groups_by_topic():
    fs = [_f("stale_symbols", "s"), _f("dup_code", "d"), _f("ssot", "c", rule="ce-pe-regex"), _f("ssot_extra", "k"),
          _f("deps", "other")]
    text = "\n".join(standing.standing_section(fs, fs[:3] + fs[:1]))
    assert "| stale code | 2 | 1 |" in text and "| derived outside the stores | 1 | 1 |" in text
    assert "| single source of truth | 0 | 1 |" in text and "deps" not in text
    assert text.count("stale_symbols/r") == 1  # identical lines listed once


def test_run_scan_reports_clean_checks_and_dup_code_without_a_report_is_an_error(repo, monkeypatch):
    clean = set()
    monkeypatch.setattr(scan, "NODEBIN", repo / "nowhere")
    _, errors, tool_errors, _ = scan.run_scan(repo, None, ["dup_code", "ssot_extra"], log=lambda m: None, clean=clean)
    assert clean == {"ssot_extra"} and any("jscpd" in e for e in tool_errors)


def test_change_command_reports_only_what_the_change_adds(repo, capsys):
    base = _commit(repo, {"backend/old.py": "def old_dead():\n    return 1\n", "backend/api/x.py": "A_LIMIT = 7\n"})
    assert standing_check.main(["--base", base], root=repo) == 0
    _write(repo, {"backend/api/y.py": "A_LIMIT = 7\n", "backend/api/z.py": "def fresh_dead():\n    return 2\n"})  # untracked
    capsys.readouterr()
    assert standing_check.main(["--base", base], root=repo) == 1
    out = capsys.readouterr().out
    assert "fresh_dead" in out and "A_LIMIT" in out and "old_dead" not in out


def test_change_command_ignores_renames_and_advisory_rules_and_reads_the_head_ref(repo, capsys):
    base = _commit(repo, {"backend/old.py": "def old_dead():\n    return 1\n", "backend/api/x.py": "TABLE_MAP = 7\n",
                          "backend/run.py": "from backend import base, old\n"})
    (repo / "backend" / "old.py").rename(repo / "backend" / "moved.py")
    head = _commit(repo, {"backend/run.py": "from backend import base, moved\nfrom backend.api import y\n", "backend/api/y.py": "TABLE_MAP = 8\n"})
    _write(repo, {"backend/api/z.py": "def uncommitted_dead():\n    return 2\n"})
    assert standing_check.main(["--base", base, "--head", head], root=repo) == 0, capsys.readouterr().out


def test_change_command_without_a_base(repo):
    assert standing_check.main([], root=repo) == 2
    assert standing_check.main(["--base", "no-such-ref"], root=repo) == 2


@pytest.mark.parametrize("rc,blocked", [("0", False), ("1", True), ("2", False)])
def test_pre_push_blocks_only_on_new_findings(tmp_path, rc, blocked):
    r, bin_ = tmp_path / "repo", tmp_path / "bin"
    r.mkdir()
    for path, text in ((r / "venv/bin/python", "#!/usr/bin/env bash\ncase \"$*\" in *standing_check*) echo \"args: $*\"; "
                        "exit ${STUB_RC};; esac\nexit 0\n"), (bin_ / "npx", "#!/usr/bin/env bash\nexit 0\n")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)
    _git(r, "init", "-q")
    _git(r, "commit", "-q", "--allow-empty", "-m", "base")
    base = _git(r, "rev-parse", "HEAD")
    _write(r, {"backend/a.py": "x = 1\n"})
    _git(r, "add", "backend")
    _git(r, "commit", "-q", "-m", "change")
    head = _git(r, "rev-parse", "HEAD")
    env = GIT_ENV | {"STUB_RC": rc, "RAMBOQ_SKIP_E2E_GATE": "1", "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}
    p = subprocess.run([shutil.which("bash"), str(HOOK)], cwd=r, env=env, capture_output=True, text=True,
                       input=f"refs/heads/x {head} refs/heads/x {base}\n")
    assert p.returncode == (1 if blocked else 0), p.stdout + p.stderr
    assert ("standing checks FAILED" in p.stdout) is blocked
    if blocked:
        assert f"--base {base} --head {head}" in p.stdout
    if rc == "2":
        assert "standing checks skipped" in p.stdout


def test_editing_existing_debt_is_not_new_but_one_more_hit_is(repo, capsys):
    base = _commit(repo, {"frontend/src/lib/D.svelte": "<script>\n  const a = r.prev_close;\n</script>\n",
                          "backend/one.py": "def mean(rows):\n" + BODY, "backend/two.py": "def mean2(rows):\n" + BODY,
                          "backend/run.py": "from backend import base, one, two\nprint(one.mean, two.mean2)\n"})
    edited = BODY.replace("total", "acc")
    _write(repo, {"frontend/src/lib/D.svelte": "<script>\n  const renamed = row.prev_close ?? 0;\n</script>\n",
                  "backend/one.py": "def mean(rows):\n" + edited, "backend/two.py": "def mean2(rows):\n" + edited})
    assert standing_check.main(["--base", base], root=repo) == 0, capsys.readouterr().out
    _write(repo, {"frontend/src/lib/D.svelte":
                  "<script>\n  const renamed = row.prev_close ?? 0;\n  const added = q.prev_close;\n</script>\n"})
    capsys.readouterr()
    if shutil.which("node"):
        assert standing_check.main(["--base", base], root=repo) == 1
        out = capsys.readouterr().out
        assert "const added = q.prev_close;" in out and "1 new finding(s)" in out


def test_referenced_only_by_tests_is_printed_but_does_not_block(repo, capsys):
    base = _commit(repo, {"backend/run.py": "from backend import base, hooks\n"})
    _write(repo, {"backend/hooks.py": "def reset_state():\n    return 1\n",
                  "backend/tests/test_h.py": "from backend.hooks import reset_state\n"})
    assert standing_check.main(["--base", base], root=repo) == 0
    out = capsys.readouterr().out
    assert "referenced-only-by-tests (advisory)" in out and "1 advisory" in out
