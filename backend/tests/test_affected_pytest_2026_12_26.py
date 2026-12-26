"""scripts/affected_pytest.py: a localized change selects only the tests that import the changed module."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import affected_pytest as ap  # noqa: E402

TESTS = {
    "backend/tests/test_a.py": "from backend.api.algo.chase_terminal import _ch_not_started",
    "backend/tests/test_b.py": "from backend.api.algo import chase_terminal",
    "backend/tests/test_c.py": "import backend.api.algo.chase_terminal_extra",
    "backend/tests/test_d.py": "from backend.shared.helpers import other",
}


def test_localized_change_selects_only_importing_tests():
    sel, notes = ap.select(["backend/api/algo/chase_terminal.py"], TESTS)
    assert sel == ["backend/tests/test_a.py", "backend/tests/test_b.py"]
    assert notes == []


def test_unmatched_source_file_is_flagged_as_missing_paired_test():
    sel, notes = ap.select(["backend/api/algo/brand_new.py"], TESTS)
    assert sel == [] and "paired test is required" in notes[0]


def test_frontend_and_test_paths_are_not_treated_as_backend_sources():
    sel, notes = ap.select(["frontend/src/lib/x.js", "docs/a.md"], TESTS)
    assert sel == [] and notes == []
