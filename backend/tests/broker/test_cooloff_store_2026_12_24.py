"""GAP-37: atomic, locked cool-off file + persisted failure streak (#25)."""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import time

import pytest

from backend.brokers import cooloff_store as cs


def test_update_read_roundtrip_and_other_accounts_preserved(tmp_path):
    p = str(tmp_path / "c.json")
    cs.update(p, "A1", 111.0, 3)
    cs.update(p, "B2", 222.0, 1)
    assert cs.read(p, "A1") == (111.0, 3)
    assert cs.read(p, "B2") == (222.0, 1)
    cs.update(p, "A1", None)
    assert cs.read(p, "A1") == (0.0, 0)
    assert cs.read(p, "B2") == (222.0, 1)


def test_legacy_float_only_file_and_junk_are_read_safely(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"A1": 123.5}))
    assert cs.read(str(p), "A1") == (123.5, 0)
    p.write_text("not json")
    assert cs.read(str(p), "A1") == (0.0, 0)
    assert cs.read(str(tmp_path / "missing.json"), "A1") == (0.0, 0)
    p.write_text(json.dumps({"A1": "x", "A1#streak": "y"}))
    assert cs.read(str(p), "A1") == (0.0, 0)


def test_write_is_atomic_no_tmp_left_and_update_survives_corrupt_file(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("{half")
    cs.update(str(p), "A1", 5.0, 2)
    assert json.loads(p.read_text())["A1"] == 5.0
    assert [f.name for f in tmp_path.iterdir() if ".tmp." in f.name] == []


def _writer(path, acct, n):
    for i in range(n):
        cs.update(path, acct, float(i + 1), i)


def test_concurrent_writers_for_different_accounts_lose_no_update(tmp_path):
    p = str(tmp_path / "c.json")
    procs = [mp.Process(target=_writer, args=(p, f"ACC{i}", 25)) for i in range(4)]
    [x.start() for x in procs]
    [x.join(30) for x in procs]
    for i in range(4):
        assert cs.read(p, f"ACC{i}") == (25.0, 24)


def test_connection_persists_and_restores_streak(tmp_path, monkeypatch):
    """The Kite connection writes block+streak through the store and a fresh
    instance restores the streak only while the block is still active."""
    import backend.brokers.connections as conns
    p = str(tmp_path / "kite_cooloff.json")
    monkeypatch.setattr(conns, "_KITE_LOGIN_COOLOFF_PATH", p)
    cs.update(p, "ZZ0001", time.time() + 600, 4)
    c = conns.KiteConnection.__new__(conns.KiteConnection)
    c.account = "ZZ0001"
    c._login_blocked_until = 0.0
    c._login_fail_streak = 0
    c._login_cooloff_path = lambda: p
    monkeypatch.setattr(conns, "_load_cached_token", lambda a: (None, None))
    conns.KiteConnection._try_restore_token(c)
    assert c._login_fail_streak == 4 and c._login_blocked_until > time.time()
    # expired block: streak is not restored
    cs.update(p, "ZZ0001", time.time() - 5, 4)
    c2 = conns.KiteConnection.__new__(conns.KiteConnection)
    c2.account, c2._login_blocked_until, c2._login_fail_streak = "ZZ0001", 0.0, 0
    c2._login_cooloff_path = lambda: p
    conns.KiteConnection._try_restore_token(c2)
    assert c2._login_fail_streak == 0
