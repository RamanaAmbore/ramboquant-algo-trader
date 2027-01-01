"""#46: the API drop-ins bound a restart without touching ExecStart. #205: a stale installed hook is reported."""
import sys
from pathlib import Path

import pytest
from uvicorn.main import main as uvicorn_cli

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import deploy_check as dc  # noqa: E402


@pytest.mark.parametrize("unit", ["ramboq_api", "ramboq_dev_api"])
def test_drop_in_sets_the_shutdown_limit_uvicorn_reads(unit, monkeypatch):
    lines = [ln for ln in (ROOT / f"webhook/{unit}.service.d-shutdown.conf").read_text().splitlines()
             if ln and not ln.startswith("#")]
    assert lines == ["[Service]", "Environment=UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN=15", "TimeoutStopSec=40"]
    name, value = lines[1].split("=", 1)[1].split("=")
    monkeypatch.setenv(name, value)
    ctx = uvicorn_cli.make_context("uvicorn", ["backend.api.app:app"], auto_envvar_prefix="UVICORN")
    assert ctx.params["timeout_graceful_shutdown"] == 15


class _Git:
    def run(self, cmd, timeout=60):
        return 0, ".git\n"


def _repo(tmp_path, installed):
    (tmp_path / "tools/hooks").mkdir(parents=True)
    (tmp_path / "tools/hooks/pre-push").write_text("new\n")
    (tmp_path / ".git/hooks").mkdir(parents=True)
    if installed is not None:
        (tmp_path / ".git/hooks/pre-push").write_text(installed)
    return tmp_path


@pytest.mark.parametrize("installed, word", [("old\n", "differs"), (None, "is missing")])
def test_a_stale_or_missing_hook_is_reported(tmp_path, installed, word):
    [warn] = dc.check_hook_copy(_Git(), _repo(tmp_path, installed))
    assert word in warn and "cp tools/hooks/pre-push" in warn


def test_a_current_hook_is_silent(tmp_path):
    assert dc.check_hook_copy(_Git(), _repo(tmp_path, "new\n")) == []


def test_preflight_runs_the_hook_check():
    assert "warns += check_hook_copy(r)" in (ROOT / "scripts/deploy_check.py").read_text()
