"""#107: every branch read goes through the resolver that refuses a mismatch."""
import re
from pathlib import Path

import pytest

from backend.shared.helpers import utils

ROOT = Path(__file__).resolve().parents[1]
RAW = re.compile(r"""\.get\(\s*['"]deploy_branch['"]""")
ALLOWED = {"shared/helpers/utils.py"}  # the resolver itself


def test_no_raw_deploy_branch_reads_outside_resolver():
    bad = []
    for p in ROOT.rglob("*.py"):
        rel = p.relative_to(ROOT).as_posix()
        if rel.startswith("tests/") or rel in ALLOWED:
            continue
        if RAW.search(p.read_text(errors="ignore")):
            bad.append(rel)
    assert bad == []


def test_mismatch_still_refuses_to_boot(monkeypatch):
    monkeypatch.setattr(utils, "_branch_from_env", lambda: "dev")
    monkeypatch.setitem(utils.config, "deploy_branch", "main")
    with pytest.raises(RuntimeError, match="BRANCH-MISMATCH"):
        utils.resolve_deploy_branch()


def test_agreeing_signal_keeps_yaml_value():
    assert utils._compute_deploy_branch("workshop", "dev") == ("workshop", False)
    assert utils._compute_deploy_branch("main", "main") == ("main", False)
    assert utils._compute_deploy_branch("main", "dev") == ("dev", True)


def test_is_prod_branch_follows_resolved(monkeypatch):
    monkeypatch.setattr(utils, "_RESOLVED_DEPLOY_BRANCH", "main")
    assert utils.is_prod_branch() is True
    assert utils.resolved_deploy_branch() == "main"
    monkeypatch.setattr(utils, "_RESOLVED_DEPLOY_BRANCH", "dev")
    assert utils.is_prod_branch() is False
