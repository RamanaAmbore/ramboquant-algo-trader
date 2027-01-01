"""#205: a failing ratchet test blocks the push.

The hook runs under `pipefail`; `pytest ... | tail | grep -q failed && fail=1` took the failing test
command's status as the pipeline status, so the block never ran. This runs the real hook in a scratch
repo with stubbed `venv/bin/python` and `npx`."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[2] / "tools" / "hooks" / "pre-push"

# Stubs: exit status comes from the environment; a failing run prints what the real tool prints.
PYTHON_STUB = """#!/usr/bin/env bash
case "$*" in
  *pytest*) [ "${STUB_PYTEST_RC:-0}" = "0" ] || echo "1 failed, 3 passed"; exit "${STUB_PYTEST_RC:-0}" ;;
esac
exit 0
"""
NPX_STUB = """#!/usr/bin/env bash
[ "${STUB_VITEST_RC:-0}" = "0" ] || { echo " Test Files  1 failed (2)"; echo "      Tests  1 failed | 9 passed"; }
exit "${STUB_VITEST_RC:-0}"
"""


def _env(tmp_path, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "RAMBOQ_", "STUB_"))}
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                "RAMBOQ_SKIP_E2E_GATE": "1", "PATH": f"{tmp_path / 'bin'}{os.pathsep}{env['PATH']}"})
    env.update(extra)
    return env


def _exe(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _push(tmp_path, changed: list[str], **extra):
    repo = tmp_path / "repo"
    env = _env(tmp_path, **extra)

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                              cwd=repo, env=env, check=True, capture_output=True, text=True).stdout.strip()

    (repo / "frontend").mkdir(parents=True)
    _exe(repo / "venv" / "bin" / "python", PYTHON_STUB)
    _exe(tmp_path / "bin" / "npx", NPX_STUB)
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    for name in changed:
        f = repo / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x = 1\n", encoding="utf-8")
        git("add", name)
    git("commit", "-q", "-m", "change")
    head = git("rev-parse", "HEAD")
    return subprocess.run([shutil.which("bash"), str(HOOK)], cwd=repo, env=env, capture_output=True,
                          text=True, input=f"refs/heads/x {head} refs/heads/x {base}\n")


BOTH = ["backend/a.py", "frontend/src/lib/a.js"]


@pytest.mark.parametrize("stub,message", [
    ("STUB_PYTEST_RC", "SSOT backend ratchet FAILED"),
    ("STUB_VITEST_RC", "frontend token/SSOT ratchet FAILED"),
])
@pytest.mark.parametrize("rc", ["1", "2"])  # test failure, and collection / tool error
def test_failing_ratchet_blocks_the_push(tmp_path, stub, message, rc):
    p = _push(tmp_path, BOTH, **{stub: rc})
    assert p.returncode == 1, p.stdout + p.stderr
    assert message in p.stdout
    assert "BLOCKED by hygiene ratchets" in p.stdout


def test_passing_ratchets_allow_the_push(tmp_path):
    p = _push(tmp_path, BOTH)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "FAILED" not in p.stdout


def test_large_change_list_does_not_skip_the_guard(tmp_path):
    # `echo "$changed" | grep -q` could die of SIGPIPE on a long list and skip the gate under pipefail.
    many = ["backend/a.py"] + [f"docs/{'n' * 120}_{i:04d}.md" for i in range(900)]
    p = _push(tmp_path, many, STUB_PYTEST_RC="1")
    assert p.returncode == 1, p.stdout + p.stderr
