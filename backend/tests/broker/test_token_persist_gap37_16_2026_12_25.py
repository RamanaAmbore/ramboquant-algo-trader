"""GAP-37/GAP-16: tokens validated on load (deploy no longer deletes the file);
cooloff/token JSON writes are atomic."""
from __future__ import annotations

import json
import pathlib
from datetime import datetime, timezone
from unittest.mock import patch

from backend.brokers import cooloff_store as cs
from backend.brokers.connections import _load_cached_token

ROOT = pathlib.Path(__file__).resolve().parents[3]


def _load(tmp_path, data):
    p = tmp_path / "kite_tokens.json"
    p.write_text(json.dumps(data))
    with patch("backend.brokers.connections._TOKEN_CACHE_PATH", p):
        return _load_cached_token("ACC1")


def test_valid_entry_loads(tmp_path):
    now = datetime.now(timezone.utc).isoformat()
    tok, created = _load(tmp_path, {"ACC1": {"access_token": "t", "created_at": now}})
    assert tok == "t" and created is not None


def test_malformed_entries_are_absent(tmp_path):
    now = datetime.now(timezone.utc).isoformat()
    for bad in ("str", ["x"], {"access_token": "", "created_at": now},
                {"access_token": 5, "created_at": now}, {"access_token": "t"}):
        assert _load(tmp_path, {"ACC1": bad}) == (None, None)
    assert _load(tmp_path, ["not", "a", "dict"]) == (None, None)


def test_naive_created_at_treated_as_utc(tmp_path):
    naive = datetime.utcnow().isoformat()
    tok, created = _load(tmp_path, {"ACC1": {"access_token": "t", "created_at": naive}})
    assert tok == "t" and created.tzinfo is not None


def test_write_json_atomic_replaces_and_leaves_no_tmp(tmp_path):
    p = str(tmp_path / "c.json")
    cs.write_json_atomic(p, {"a": 1})
    cs.write_json_atomic(p, {"a": 2})
    assert json.loads(open(p).read()) == {"a": 2}
    assert [f.name for f in tmp_path.iterdir()] == ["c.json"]


def test_deploy_no_longer_deletes_kite_tokens():
    src = (ROOT / "webhook" / "deploy.sh").read_text()
    assert "rm -f \"$APP_ROOT/.log/kite_tokens.json\"" not in src


def test_dhan_writers_use_atomic_helper():
    for rel in ("backend/brokers/connections.py", "backend/brokers/broker_apis.py"):
        s = (ROOT / rel).read_text()
        assert "write_json_atomic" in s
