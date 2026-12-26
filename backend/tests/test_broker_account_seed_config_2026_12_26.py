"""#92: account-specific display order / circuit-breaker seeds come from config."""
import asyncio
from contextlib import asynccontextmanager

from backend.api import database as db


def test_display_order_matches_prior_hardcoded_values():
    f = db._display_order_for_account
    assert f("DH6847", "dhan", 0, 0) == 999
    assert f("DH3747", "dhan", 0, 0) == 100
    assert f("ZZ1", "zerodha_kite", 3, 0) == 30
    assert f("G1", "groww", 0, 2) == 210
    assert f("X", "other", 0, 0) == 500


def test_display_order_pins_come_from_config(monkeypatch):
    monkeypatch.setattr(db, "config", {"broker_account_display_order": {"AB1": 7}})
    assert db._display_order_for_account("AB1", "dhan", 0, 0) == 7
    assert db._display_order_for_account("DH6847", "dhan", 0, 0) == 500


class _Conn:
    def __init__(self):
        self.updated = []

    async def scalar(self, stmt, params=None):
        return False

    async def execute(self, stmt, params=None):
        self.updated.append(params)


def test_circuit_breaker_seed_reads_config(monkeypatch):
    conn = _Conn()

    class _Eng:
        @asynccontextmanager
        async def begin(self):
            yield conn

    monkeypatch.setattr(db, "_shared_engine", _Eng())
    monkeypatch.setattr(db, "config", {"circuit_breaker_seed_accounts": ["A1", "A2"]})
    asyncio.run(db._seed_circuit_breaker_accounts())
    assert conn.updated == [{"a": "A1"}, {"a": "A2"}]
    monkeypatch.setattr(db, "config", {})
    conn.updated.clear()
    asyncio.run(db._seed_circuit_breaker_accounts())
    assert conn.updated == []


def test_yaml_carries_the_previous_literals():
    from backend.shared.helpers.utils import config
    assert config["broker_account_display_order"] == {"DH6847": 999, "DH3747": 100}
    assert config["circuit_breaker_seed_accounts"] == ["DH6847"]
