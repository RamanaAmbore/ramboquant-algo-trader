"""#59: the hygiene cleanup stage keeps re-exported names and gates each kind on its own checks."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "hygiene"))
from hyglib import stagelib  # noqa: E402

RUFF = stagelib.scan.PYBIN / "ruff"


def test_reexported_name_is_marked_not_deleted(tmp_path):
    api = tmp_path / "backend" / "api"
    api.mkdir(parents=True)
    (api / "facade.py").write_text(
        "from backend.api.src import kept  # noqa: E402\nfrom backend.api.src import (\n    other,\n    gone,\n)\n")
    (tmp_path / "backend" / "tests").mkdir()
    (tmp_path / "backend" / "tests" / "test_x.py").write_text("from backend.api import facade\nfacade.kept\nfacade.other\n")
    (tmp_path / "scripts").mkdir()
    s = stagelib.Stage("cleanup", dry=True)
    ex = ",".join(stagelib.RUFF_EXCLUDES)
    marks = stagelib._reexport_findings(s, tmp_path, ex)
    rows = sorted(r for _, r in marks)
    assert rows == [1, 3]  # `kept` and `other` are reached through the facade; `gone` is not


def test_gate_scopes_split_python_and_frontend():
    calls = []

    class S:
        hyg = Path("/nonexistent")

        def sh(self, cmd, *a, **k):
            calls.append(cmd[0].split("/")[-1])
            return 0, "Tests  5 passed (5)\n1 passed", ""

    ok, d = stagelib.run_gates(S(), Path("/tmp"), scope="fe")
    assert ok and "pytest" not in d and "vitest" in d and d["vitest"]["passed"] == 5
    calls.clear()
    ok, d = stagelib.run_gates(S(), Path("/tmp"), scope="py")
    assert "vitest" not in d and "pytest" in d and "npx" not in calls


def test_vitest_count_survives_colour_codes():
    class S:
        hyg = Path("/nonexistent")

        def sh(self, cmd, *a, **k):
            return 0, "\x1b[2m      Tests \x1b[22m \x1b[1m\x1b[32m12 passed\x1b[39m\x1b[22m", ""

    _, d = stagelib.run_gates(S(), Path("/tmp"), scope="fe")
    assert d["vitest"]["passed"] == 12


def test_report_status_is_derived_from_recorded_stages():
    assert stagelib._status_so_far({"stages": {"a": {"status": "ok"}, "b": {"status": "degraded"}}}) == "degraded"
    assert stagelib._status_so_far({"stages": {"a": {"status": "ok"}}}) == "ok"
    assert stagelib._status_so_far({"stages": {"a": {"status": "failed"}}, "status": None}) == "failed"
    assert stagelib._status_so_far({"status": "ok", "stages": {}}) == "ok"


def test_reexport_scan_survives_a_symlinked_worktree_root(tmp_path):
    """#59: macOS TMPDIR is /var -> /private/var; ruff prints the real path, so
    `relative_to(wt)` raised ValueError and the whole cleanup stage failed."""
    real = tmp_path / "real"
    api = real / "backend" / "api"
    api.mkdir(parents=True)
    (api / "facade.py").write_text("from backend.api.src import kept\nfrom backend.api.src import gone\n")
    (real / "backend" / "tests").mkdir()
    (real / "backend" / "tests" / "test_x.py").write_text("from backend.api import facade\nfacade.kept\n")
    (real / "scripts").mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    s = stagelib.Stage("cleanup", dry=True)
    marks = stagelib._reexport_findings(s, link, ",".join(stagelib.RUFF_EXCLUDES))
    assert sorted(r for _, r in marks) == [1]


def test_a_red_pytest_gate_names_its_failing_tests():
    class S:
        hyg = Path("/nonexistent")

        def sh(self, cmd, *a, **k):
            if cmd[0].endswith("pytest"):
                return 1, "FAILED backend/tests/test_a.py::test_x - assert 1\nERROR backend/tests/test_b.py\n2 failed, 5 passed", ""
            return 0, "", ""

    ok, d = stagelib.run_gates(S(), Path("/tmp"), scope="py")
    assert not ok and d["pytest"]["failed"] == 2
    assert d["pytest"]["failed_tests"] == ["backend/tests/test_a.py::test_x", "backend/tests/test_b.py"]


def test_token_swap_skips_theme_overridden_tokens(tmp_path):
    from scripts.hygiene.hyglib.stagelib import _drop_overridden
    (tmp_path / "app.css").write_text(":root { --a: #111111; --b: #222222; }")
    (tmp_path / "+layout.svelte").write_text("<style>.pub-viewport { --a: #d4b85c; }</style>")
    vals = {"#111111": ["--a"], "#222222": ["--b"]}
    assert _drop_overridden(vals, tmp_path) == {"#222222": ["--b"]}
