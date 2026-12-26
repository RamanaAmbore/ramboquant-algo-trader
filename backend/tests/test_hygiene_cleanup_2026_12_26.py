"""#59: the hygiene cleanup stage keeps re-exported names and gates each kind on its own checks."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "hygiene"))
from hyglib import stagelib  # noqa: E402

RUFF = stagelib.scan.PYBIN / "ruff"


@pytest.mark.skipif(not RUFF.exists(), reason="ruff not installed")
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
