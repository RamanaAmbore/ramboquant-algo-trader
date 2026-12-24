"""BrokerAccount.country (country/currency backlog Sprint 3) — model default,
validation, migration, admin create/patch/list, and /api/accounts shape."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from litestar.exceptions import HTTPException

import backend.api.routes.brokers as brokers_mod
from backend.api.models import BrokerAccount
from backend.api.routes.brokers import (
    BrokerAccountCreate, BrokerAccountUpdate, BrokersController,
    _to_info, validate_country,
)


def _row(country=None) -> BrokerAccount:
    r = BrokerAccount()
    r.id = 1
    r.account = "ZG0790"
    r.broker_id = "zerodha_kite"
    r.api_key = "k"
    r.client_id = None
    r.source_ip = None
    r.is_active = True
    r.notes = None
    r.priority = 100
    r.extra_config = {}
    r.historical_data_enabled = True
    r.created_at = None
    r.updated_at = None
    r.poll_priority = "hot"
    r.auto_downgrade_enabled = False
    r.auto_downgraded_at = None
    r.auto_downgrade_reason = None
    r.circuit_breaker_enabled = False
    r.display_order = 500
    r.api_secret_enc = "x"
    r.password_enc = "x"
    r.totp_token_enc = "x"
    r.access_token_enc = None
    r.country = country
    return r


def _factory(rows):
    s = AsyncMock()
    s.__aenter__ = AsyncMock(return_value=s)
    s.__aexit__ = AsyncMock(return_value=False)
    res = MagicMock()
    res.scalars.return_value.all.return_value = rows
    res.scalar_one_or_none.return_value = rows[0] if rows else None
    s.execute = AsyncMock(return_value=res)
    s.commit = AsyncMock()
    s.refresh = AsyncMock()
    s.add = MagicMock()
    return MagicMock(return_value=s), s


class TestValidateCountry:
    def test_in_accepted(self):
        assert validate_country("IN") == "IN"

    @pytest.mark.parametrize("bad", ["", "in", "XX", "US", "IND", "I", None, "1N"])
    def test_rejected_400(self, bad):
        with pytest.raises(HTTPException) as e:
            validate_country(bad)
        assert e.value.status_code == 400

    def test_opens_up_when_registry_gains_country(self):
        with patch("backend.shared.exchanges.COUNTRIES", ("IN", "US")):
            assert validate_country("US") == "US"


class TestModelAndInfo:
    def test_column_spec(self):
        col = BrokerAccount.__table__.c.country
        assert col.nullable is False
        assert col.type.length == 2
        assert str(col.server_default.arg) == "IN"
        assert col.default.arg == "IN"

    def test_to_info_defaults_none_to_in(self):
        assert _to_info(_row(None)).country == "IN"

    def test_to_info_reads_value(self):
        assert _to_info(_row("IN")).country == "IN"


class TestAdminRoutes:
    @pytest.mark.asyncio
    async def test_list_includes_country(self):
        f, _ = _factory([_row("IN")])
        with patch.object(brokers_mod, "shared_async_session", f), \
                patch.object(brokers_mod, "_loaded_accounts", return_value=set()):
            out = await BrokersController.list_accounts.fn(BrokersController.__new__(BrokersController))
        assert out[0].country == "IN"

    async def _create(self, data):
        f, s = _factory([])
        s.execute.return_value.scalar_one_or_none.return_value = None
        with patch.object(brokers_mod, "shared_async_session", f), \
                patch.object(brokers_mod, "_reload_connections", new=AsyncMock()), \
                patch.object(brokers_mod, "_loaded_accounts", return_value=set()), \
                patch.object(brokers_mod, "encrypt", side_effect=lambda v: v):
            out = await BrokersController.create_account.fn(
                BrokersController.__new__(BrokersController), data)
        return out, s

    @pytest.mark.asyncio
    async def test_create_without_country_defaults_in(self):
        out, s = await self._create(BrokerAccountCreate(account="ZG1"))
        assert out.country == "IN"
        assert s.add.call_args[0][0].country == "IN"

    @pytest.mark.asyncio
    async def test_create_with_country(self):
        out, _ = await self._create(BrokerAccountCreate(account="ZG1", country="IN"))
        assert out.country == "IN"

    @pytest.mark.asyncio
    async def test_create_bad_country_400(self):
        with pytest.raises(HTTPException) as e:
            await self._create(BrokerAccountCreate(account="ZG1", country="XX"))
        assert e.value.status_code == 400

    async def _patch(self, data):
        row = _row("IN")
        f, _ = _factory([row])
        with patch.object(brokers_mod, "shared_async_session", f), \
                patch.object(brokers_mod, "_reload_connections", new=AsyncMock()), \
                patch.object(brokers_mod, "_loaded_accounts", return_value=set()):
            out = await BrokersController.update_account.fn(
                BrokersController.__new__(BrokersController), "ZG0790", data)
        return out, row

    @pytest.mark.asyncio
    async def test_patch_without_country_unchanged(self):
        out, row = await self._patch(BrokerAccountUpdate(notes="n"))
        assert row.country == "IN" and out.country == "IN"

    @pytest.mark.asyncio
    async def test_patch_with_country(self):
        out, row = await self._patch(BrokerAccountUpdate(country="IN"))
        assert row.country == "IN"

    @pytest.mark.asyncio
    async def test_patch_bad_country_400(self):
        with pytest.raises(HTTPException) as e:
            await self._patch(BrokerAccountUpdate(country="ZZ"))
        assert e.value.status_code == 400


class _FakeConn:
    def __init__(self):
        self.executed: list[str] = []

    async def execute(self, stmt):
        self.executed.append(str(stmt))


class TestMigration:
    @pytest.mark.asyncio
    async def test_idempotent_statements_run_twice(self):
        from backend.api.database import _migrate_broker_accounts_country
        c = _FakeConn()
        await _migrate_broker_accounts_country(c)
        await _migrate_broker_accounts_country(c)
        adds = [s for s in c.executed if "ADD COLUMN IF NOT EXISTS country" in s]
        assert len(adds) == 2
        assert "DEFAULT 'IN'" in adds[0] and "NOT NULL" in adds[0]
        assert any("lock_timeout" in s for s in c.executed)

    def test_wired_into_shared_schema(self):
        import inspect
        from backend.api import database as d
        assert "_migrate_broker_accounts_country(conn)" in inspect.getsource(
            d._ensure_shared_broker_schema)


class TestAccountsApiShape:
    async def _call(self, country_map, accounts):
        from backend.api.routes import orders as o
        ctrl = o.AccountsController.__new__(o.AccountsController)
        conn = MagicMock()
        conn.conn = {a: object() for a in accounts}
        with patch.object(o, "Connections", return_value=conn), \
                patch.object(o, "is_admin_request", return_value=True), \
                patch.object(o, "should_mask_accounts", return_value=False), \
                patch.object(o, "_account_country_map", new=AsyncMock(return_value=country_map)):
            return await o.AccountsController.list_accounts.fn(ctrl, MagicMock())

    @pytest.mark.asyncio
    async def test_country_in_each_account(self):
        r = await self._call({"ZG0790": "IN"}, ["ZG0790", "DH1"])
        assert [(a.account_id, a.display, a.country) for a in r.accounts] == [
            ("ZG0790", "ZG0790", "IN"), ("DH1", "DH1", "IN")]

    @pytest.mark.asyncio
    async def test_map_failure_defaults_in(self):
        from backend.api.routes import orders as o
        with patch("backend.api.database.shared_async_session", side_effect=RuntimeError("db")):
            assert await o._account_country_map() == {}

    @pytest.mark.asyncio
    async def test_map_reads_rows_and_null_to_in(self):
        from backend.api.routes import orders as o
        s = AsyncMock()
        s.__aenter__ = AsyncMock(return_value=s)
        s.__aexit__ = AsyncMock(return_value=False)
        res = MagicMock()
        res.all.return_value = [("A", "IN"), ("B", None)]
        s.execute = AsyncMock(return_value=res)
        with patch("backend.api.database.shared_async_session", return_value=s):
            assert await o._account_country_map() == {"A": "IN", "B": "IN"}
