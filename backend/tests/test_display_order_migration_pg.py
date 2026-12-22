"""display_order seeding UPDATE must be valid on PostgreSQL/asyncpg."""
import re

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

from backend.api.database import build_display_order_update



def _sql(n):
    order_map = [(f"AC{i}", 100 + i) for i in range(n)]
    stmt, params = build_display_order_update(order_map)
    return order_map, stmt, params


def _expanded(n):
    order_map, stmt, params = _sql(n)
    bound = stmt.bindparams(**params)
    c = bound.compile(
        dialect=postgresql.asyncpg.dialect(),
        compile_kwargs={"render_postcompile": True},
    )
    return str(c), c.params


@pytest.mark.parametrize("n", [1, 2, 7, 40])
def test_in_list_one_placeholder_per_account(n):
    sql, _ = _expanded(n)
    in_part = sql.split("WHERE account IN", 1)[1]
    assert len(re.findall(r"\$\d+", in_part)) == n
    assert "(" in in_part


@pytest.mark.parametrize("n", [1, 3, 12])
def test_case_results_are_cast_to_integer(n):
    order_map, stmt, _ = _sql(n)
    src = str(stmt)
    assert src.count("CAST(:o") == n
    assert len(re.findall(r"THEN CAST\(:o\d+ AS INTEGER\)", src)) == n
    sql, _ = _expanded(n)
    assert len(re.findall(r"THEN CAST\(\$\d+(?:::\w+)? AS INTEGER\)", sql)) == n


def test_params_and_int_values():
    order_map = [("A", 1), ("B", 2)]
    stmt, params = build_display_order_update(order_map)
    assert params["accounts"] == ["A", "B"]
    assert isinstance(params["accounts"], list)
    assert (params["a0"], params["o0"], params["a1"], params["o1"]) == ("A", 1, "B", 2)
    assert all(isinstance(params[f"o{i}"], int) for i in range(2))


def test_empty_map_has_no_case_branches():
    # Callers skip the UPDATE for an empty table; the builder must still be total.
    stmt, params = build_display_order_update([])
    assert params == {"accounts": []}


def test_old_pattern_collapses_in_to_single_placeholder():
    """Regression: the pre-fix statement (tuple, no expanding, untyped CASE)."""
    old = text(
        "UPDATE broker_accounts SET display_order = CASE account "
        "WHEN :a0 THEN :o0 WHEN :a1 THEN :o1 END WHERE account IN :accounts"
    ).bindparams(accounts=("A", "B"))
    sql = str(old.compile(dialect=postgresql.asyncpg.dialect()))
    assert sql.rstrip().endswith("IN $5")  # one placeholder for the whole list
    assert "CAST" not in sql
    new_sql, _ = _expanded(2)
    assert not new_sql.rstrip().endswith("IN $5")
    assert "CAST" in new_sql
