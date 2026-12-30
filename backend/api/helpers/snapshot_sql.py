"""SQL fragment SSOT for the "latest daily_book batch per account" CTE.

Four readers of ``daily_book`` need "the newest snapshot batch per account"
(holdings snapshot, the closed-exchange overlay, the closed-hours snapshot
reader in background.py, and — in a DISTINCT ON variant — the positions
snapshot). They differ only in the kind filter, the `ltp > 0` row filter and
the optional ``captured_at < :cutoff`` bound; those differences are explicit
keyword arguments here so they can never drift silently.

Positions (`routes/positions.py:_positions_snapshot`) deliberately keeps its
own inline CTE: it additionally derives a per-batch `cutoff_ts` from the
batch's own `captured_at` (`_SESSION_ANCHOR_CUTOFF_TS_SQL`) via a DISTINCT ON
form, which is a different shape, not a different definition of "latest".
"""
from __future__ import annotations


def latest_batch_cte(
    *,
    kind_sql: str,
    group_by_kind: bool = False,
    require_ltp: bool = True,
    cutoff_param: "str | None" = None,
) -> str:
    """Return ``latest_batch AS (...)`` (without the leading ``WITH``).

    kind_sql      — the predicate after ``kind``: e.g. ``"= 'holdings'"``,
                    ``"= :kind"``, ``"IN ('holdings', 'positions', 'funds')"``.
    group_by_kind — also select/group by ``kind`` (multi-kind readers).
    require_ltp   — row filter ``ltp IS NOT NULL AND ltp > 0`` (False for
                    readers that must keep funds rows whose ltp is 0/NULL).
    cutoff_param  — bind-parameter name for ``captured_at < :<name>``.

    NOT used by ``routes/positions.py``'s snapshot query (kept inline on
    purpose, reviewed 2026-12-18): that CTE is ``SELECT DISTINCT ON
    (account) ... ORDER BY account, captured_at DESC`` and derives a
    per-batch ``cutoff_ts`` column (the 08:00 IST session boundary of THAT
    batch's own ``captured_at``) that the ``prev_batch`` / baseline-P&L
    CTEs join on. This helper is the ``GROUP BY`` + ``MAX(captured_at)``
    form with no per-row derived column. Folding the two together needs a
    second, DISTINCT ON form here and changes the Day-P&L baseline query's
    text without a fixture DB to prove identical rows (CLAUDE.md
    close_price/ltp invariant), so they stay separate until one exists.
    """
    cols = "account, kind" if group_by_kind else "account"
    where = [f"kind {kind_sql}"]
    if require_ltp:
        where.append("ltp IS NOT NULL AND ltp > 0")
    if cutoff_param:
        where.append(f"captured_at < :{cutoff_param}")
    return (
        "latest_batch AS (\n"
        f"        SELECT {cols}, MAX(captured_at) AS max_at\n"
        "        FROM daily_book\n"
        "        WHERE " + "\n          AND ".join(where) + "\n"
        f"        GROUP BY {cols}\n"
        "    )"
    )


def price_row_sql(alias: str = "") -> str:
    """Predicate for a daily_book row whose `ltp` may be used as a price (#187):
    not an exited row (qty 0 stores the exit VWAP) and not one flagged
    `snapshot_extras.ltp_source` (a broker fallback stored as ltp)."""
    a = f"{alias}." if alias else ""
    return (f"{a}qty <> 0 AND ({a}payload_json IS NULL OR "
            f"{a}payload_json NOT LIKE '%\"ltp_source\": %')")
