"""Statement builder for the one-shot broker `display_order` seeding.

Split out of `database.py` (which re-exports the name). PostgreSQL via
asyncpg needs an expanding IN list (one placeholder per account) and typed
CASE results, otherwise the UPDATE is rejected at startup.
"""
from sqlalchemy import TextClause, bindparam, text


def build_display_order_update(
    order_map: list[tuple[str, int]],
) -> tuple[TextClause, dict]:
    """Return (statement, params) updating display_order for every account."""
    cases = " ".join(
        f"WHEN :a{i} THEN CAST(:o{i} AS INTEGER)" for i in range(len(order_map))
    )
    params: dict = {"accounts": [a for a, _ in order_map]}
    for i, (a, o) in enumerate(order_map):
        params[f"a{i}"] = a
        params[f"o{i}"] = int(o)
    stmt = text(
        f"UPDATE broker_accounts SET display_order = CASE account {cases} END "
        f"WHERE account IN :accounts"
    ).bindparams(bindparam("accounts", expanding=True))
    return stmt, params
