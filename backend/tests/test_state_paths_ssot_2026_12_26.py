"""#106: one SSOT for the state dir and conn socket defaults."""
import pathlib
import re

from backend.shared.helpers import state_paths

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_state_dir_env_wins_and_default_is_explicit(monkeypatch):
    monkeypatch.delenv("RAMBOQ_STATE_DIR", raising=False)
    assert state_paths.state_dir() == "/tmp"
    assert state_paths.state_dir("/x/.log") == "/x/.log"
    monkeypatch.setenv("RAMBOQ_STATE_DIR", "/var/tmp/y")
    assert state_paths.state_dir("/x/.log") == "/var/tmp/y"


def test_conn_sock_env_and_default(monkeypatch):
    monkeypatch.delenv("RAMBOQ_CONN_SOCK", raising=False)
    assert state_paths.conn_sock() == "/tmp/ramboq_conn.sock"
    monkeypatch.setenv("RAMBOQ_CONN_SOCK", "/run/c.sock")
    assert state_paths.conn_sock() == "/run/c.sock"


def test_no_module_respells_the_env_defaults():
    pat = re.compile(r"environ\.get\(\s*[\"']RAMBOQ_(STATE_DIR|CONN_SOCK)")
    offenders = [str(p.relative_to(ROOT)) for p in (ROOT / "backend").rglob("*.py")
                 if "tests" not in p.parts and p.name != "state_paths.py"
                 and pat.search(p.read_text())]
    assert offenders == []
