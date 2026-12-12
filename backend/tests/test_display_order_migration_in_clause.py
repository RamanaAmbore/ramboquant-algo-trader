"""
`_seed_display_order` crashed API startup on PostgreSQL.

Live repro, 2026-12-12, local dev on a fresh database with one Kite account:
the first boot seeds `broker_accounts` from secrets.yaml (display_order
defaults to 500); the second boot runs the one-shot display_order
migration, and startup failed with

    asyncpg ProgrammingError: syntax error at or near "$3"
    [SQL: UPDATE broker_accounts SET display_order = CASE account
          WHEN $1 THEN $2 END WHERE account IN $3]

A tuple passed to a plain `IN :accounts` text bind goes to asyncpg as one
placeholder, which PostgreSQL rejects. Prod never hit it only because its
rows already carried non-default display_order values, so the migration
returned early.

The fix makes `accounts` an expanding bind parameter and casts each CASE
result to INTEGER. Run against a real PostgreSQL the original statement
fails with the error above; with only the IN fix it then fails with
`column "display_order" is of type integer but expression is of type text`,
because asyncpg cannot type an untyped placeholder inside CASE. Both were
reproduced on PostgreSQL 17 on 2026-12-12; the fixed statement succeeds.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import asyncpg as pg_asyncpg

from backend.api.database import _display_order_update_stmt


def _sqlite_with_accounts(rows):
    eng = sa.create_engine("sqlite://")
    with eng.begin() as c:
        c.execute(sa.text(
            "CREATE TABLE broker_accounts (account TEXT PRIMARY KEY, "
            "display_order INTEGER NOT NULL DEFAULT 500)"))
        for acct in rows:
            c.execute(sa.text("INSERT INTO broker_accounts (account) VALUES (:a)"), {"a": acct})
    return eng


def _orders(eng):
    with eng.connect() as c:
        return dict(c.execute(sa.text(
            "SELECT account, display_order FROM broker_accounts")).all())


def test_single_account_update_executes():
    # The exact live shape: one account.
    eng = _sqlite_with_accounts(["GJ7157"])
    stmt, params = _display_order_update_stmt([("GJ7157", 10)])
    with eng.begin() as c:
        c.execute(stmt, params)
    assert _orders(eng) == {"GJ7157": 10}


def test_multi_account_update_touches_only_listed_accounts():
    eng = _sqlite_with_accounts(["ZG0790", "ZJ6294", "DH6847"])
    stmt, params = _display_order_update_stmt([("ZG0790", 10), ("ZJ6294", 20)])
    with eng.begin() as c:
        c.execute(stmt, params)
    assert _orders(eng) == {"ZG0790": 10, "ZJ6294": 20, "DH6847": 500}


def test_postgres_asyncpg_renders_one_placeholder_per_account():
    """The PostgreSQL/asyncpg rendering must expand the IN list. The
    broken form rendered `IN $3` (one placeholder for the whole tuple)."""
    stmt, params = _display_order_update_stmt([("ZG0790", 10), ("ZJ6294", 20)])
    sql = str(stmt.bindparams(**params).compile(
        dialect=pg_asyncpg.dialect(),
        compile_kwargs={"render_postcompile": True},
    ))
    assert "IN ($5, $6)" in sql, sql


def test_case_results_are_cast_to_integer():
    """asyncpg types an untyped CASE placeholder as text, which PostgreSQL
    refuses to store in the integer display_order column."""
    stmt, _ = _display_order_update_stmt([("ZG0790", 10)])
    assert "THEN CAST(:o0 AS INTEGER)" in str(stmt)


def test_params_cover_every_case_branch():
    stmt, params = _display_order_update_stmt([("A1", 1), ("B2", 2), ("C3", 3)])
    assert params["accounts"] == ["A1", "B2", "C3"]
    assert [params[f"a{i}"] for i in range(3)] == ["A1", "B2", "C3"]
    assert [params[f"o{i}"] for i in range(3)] == [1, 2, 3]
    assert "CASE account" in str(stmt)
