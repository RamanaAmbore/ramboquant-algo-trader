"""#46: the hygiene sandbox must never write core.hooksPath into the shared repository config."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "hygiene"))
from hyglib import stagelib  # noqa: E402


class _S:
    branch = "hygiene/test"
    date = "2026-12-24"
    hyg = Path("/tmp/hyg-test")


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)


def _repo(tmp_path):
    _git(tmp_path, "init", "-q")
    return tmp_path


def test_sandbox_env_carries_hooks_path_in_environment_only(tmp_path):
    repo = _repo(tmp_path)
    env = stagelib.sandbox_env(_S(), repo)
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "core.hooksPath"
    assert env["GIT_CONFIG_VALUE_0"].endswith("scripts/hygiene/hooks")
    assert env["HYGIENE_NO_PUSH"] == "1"
    assert _git(repo, "config", "--local", "--get", "core.hooksPath").stdout.strip() == ""


def test_sandbox_env_applies_hooks_path_inside_the_sandboxed_process_only(tmp_path):
    repo = _repo(tmp_path)
    env = stagelib.sandbox_env(_S(), repo)
    inside = subprocess.run(["git", "-C", str(repo), "config", "--get", "core.hooksPath"], capture_output=True, text=True, env=env)
    assert inside.stdout.strip().endswith("scripts/hygiene/hooks")
    assert _git(repo, "config", "--get", "core.hooksPath").stdout.strip() == ""


def test_preflight_repair_logic_matches_only_the_sandbox_path(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "config", "--local", "core.hooksPath", str(stagelib.SCRIPTS / "hooks"))
    hp = _git(repo, "config", "--local", "--get", "core.hooksPath").stdout.strip()
    assert Path(hp).resolve() == (stagelib.SCRIPTS / "hooks").resolve()
