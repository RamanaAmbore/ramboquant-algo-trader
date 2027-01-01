"""deploy.sh keeps the server's config through its re-exec, and newer repo macros win (#219)."""
import os
import subprocess
import sys
from pathlib import Path

import yaml

_SRC = (Path(__file__).resolve().parents[2] / "webhook" / "deploy.sh").read_text()


def _backup_block() -> str:
    start = _SRC.index('CONFIG_BAK="/tmp/ramboq_config_$$.yaml"')
    end = _SRC.index("# --- Git update ---")
    return _SRC[start:end]


def _run(tmp_path, reexec: bool) -> str:
    (tmp_path / "backend/config").mkdir(parents=True)
    cfg = tmp_path / "backend/config/backend_config.yaml"
    cfg.write_text("server\n")
    block = _backup_block()
    second = 'export RAMBOQ_DEPLOY_PREV_HEAD=abc\n' if reexec else ""
    script = (block + "echo repo > backend/config/backend_config.yaml\n" + second
              + block + 'cat "$CONFIG_BAK"\nrm -f "$CONFIG_BAK"\n')
    env = {k: v for k, v in os.environ.items() if k != "RAMBOQ_DEPLOY_PREV_HEAD"}
    return subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env,
                          capture_output=True, text=True).stdout.strip()


def test_reexec_keeps_the_first_backup(tmp_path):
    assert _run(tmp_path, reexec=True) == "server"


def test_without_reexec_a_stale_backup_is_replaced(tmp_path):
    assert _run(tmp_path, reexec=False) == "repo"


def _merge(tmp_path, server: dict, repo: dict) -> dict:
    code = _SRC[_SRC.index("<<'PYEOF'\n") + len("<<'PYEOF'\n"):]
    code = code[:code.index("\nPYEOF\n")]
    bak, new = tmp_path / "bak.yaml", tmp_path / "new.yaml"
    bak.write_text(yaml.safe_dump({"macros": server}))
    new.write_text(yaml.safe_dump({"macros": repo}))
    subprocess.run([sys.executable, "-c", code, str(bak), str(new)], check=True)
    return yaml.safe_load(new.read_text())["macros"]


def test_newer_repo_figure_wins_and_newer_server_figure_is_kept(tmp_path):
    got = _merge(
        tmp_path,
        {"repo_rate_pct": 6.5, "repo_rate_as_of": "2025-12-06",
         "cpi_yoy_pct": 9.9, "cpi_as_of": "2027-01-01"},
        {"repo_rate_pct": 6.0, "repo_rate_as_of": "2026-12-04",
         "cpi_yoy_pct": 6.17, "cpi_as_of": "2026-11-30"},
    )
    assert (got["repo_rate_pct"], got["cpi_yoy_pct"]) == (6.0, 9.9)
