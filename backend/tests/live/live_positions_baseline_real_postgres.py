"""LIVE test: `_BASELINE_PNL_CTE_SQL` baseline resolution against a real Postgres.

Moved out of test_positions_snapshot_session_anchor.py. A pure-Python mirror
cannot reproduce the two-stage (pick one MAX(captured_at) batch, THEN filter
qty != 0) resolution, so this executes the REAL SQL fragment imported from
positions.py against a local Postgres reachable over the unix socket at
/tmp:5432 (OS-user auth, TEMP table only). The default pytest run is DB-less,
so this file is not collected by default; the cutoff formula and the SQL-source
guards stay covered offline in test_positions_snapshot_session_anchor.py.

Run explicitly:
    venv/bin/pytest backend/tests/live/live_positions_baseline_real_postgres.py -v
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

IST = ZoneInfo("Asia/Kolkata")

# ---------------------------------------------------------------------------
# Behavioral fixture — full prod scenario reproduction, against REAL Postgres
# ---------------------------------------------------------------------------
#
# A pure-Python mirror of `_BASELINE_PNL_CTE_SQL`'s `pnl_ranked` resolution
# CANNOT faithfully reproduce this bug: the real SQL is a TWO-STAGE
# resolution — `latest_pnl_batch` first picks a SINGLE MAX(captured_at)
# batch timestamp per (account, kind) satisfying the cutoff bound, THEN
# `pnl_ranked` filters qty!=0 rows WITHIN that one batch only. If the
# wrongly-selected batch's row for a symbol happens to be flat, there is
# NO fallback to an earlier valid batch — base_pnl defaults to 0 outright.
# That two-stage "commit to one batch, then filter" structure is exactly
# the mechanism behind the audit's reproduced +307,200 inflation. A naive
# "search all history, filter qty!=0, take max" Python mirror would
# incorrectly still find an earlier valid batch and NOT reproduce the bug
# — so these tests execute the REAL SQL fragments (imported verbatim from
# positions.py, not hand-copied) against a real local Postgres instance.

import asyncio as _asyncio
import getpass as _getpass


def _local_postgres_reachable() -> bool:
    try:
        import asyncpg
    except ImportError:
        return False

    async def _try():
        try:
            conn = await asyncpg.connect(
                host="/tmp", port=5432, user=_getpass.getuser(),
                database="postgres", timeout=2,
            )
            await conn.close()
            return True
        except Exception:
            return False

    try:
        return _asyncio.run(_try())
    except Exception:
        return False


requires_local_postgres = pytest.mark.skipif(
    not _local_postgres_reachable(),
    reason="local Postgres unix-socket instance not reachable at /tmp:5432 "
           "— real-SQL baseline-resolution tests require it",
)


async def _run_baseline_pnl_final(conn, cutoff_ts_sql: str, rows: list[tuple]) -> list:
    """Execute the REAL `_BASELINE_PNL_CTE_SQL` fragment (imported from
    positions.py) wrapped in a minimal `latest_batch` CTE parameterised by
    `cutoff_ts_sql`, against a temp `daily_book`-shaped table seeded with
    `rows`. Returns the `pnl_final` rows (account, symbol, total_pnl,
    kind, qty)."""
    from backend.api.routes.positions import _BASELINE_PNL_CTE_SQL

    await conn.execute("""
        CREATE TEMP TABLE IF NOT EXISTS daily_book (
            account text, symbol text, kind text, qty numeric,
            ltp numeric, total_pnl numeric, date date, captured_at timestamptz
        )
    """)
    await conn.execute("TRUNCATE daily_book")
    await conn.executemany(
        "INSERT INTO daily_book (account, symbol, kind, qty, ltp, total_pnl, date, captured_at) "
        "VALUES ($1,$2,$3,$4,$5,$6,$7,$8)",
        rows,
    )
    query = f"""
        WITH latest_batch AS (
            SELECT DISTINCT ON (account) account, captured_at AS max_at,
                   {cutoff_ts_sql} AS cutoff_ts
            FROM daily_book
            WHERE kind = 'positions' AND ltp IS NOT NULL AND ltp > 0
            ORDER BY account, captured_at DESC
        ),
        {_BASELINE_PNL_CTE_SQL}
        SELECT account, symbol, total_pnl, kind, qty FROM pnl_final
    """
    return await conn.fetch(query)


_OLD_DATE_COLUMN_CUTOFF_TS_SQL = (
    "(date::timestamp + INTERVAL '8 hours') AT TIME ZONE 'Asia/Kolkata'"
)


@requires_local_postgres
class TestBaselineResolutionAgainstRealPostgres:
    """Reproduces the exact prod scenario against a real Postgres engine:
    Thursday's real close-reset write, Friday's own SAME-session
    close-reset write (23:46 Friday — the write `<exch>:close` fires
    before `close_settled`), and Friday's `close_settled` write landing
    on Saturday 00:00:19 IST with `date` stamped Saturday (the actual bug
    trigger — a settled-offset that crosses midnight). Asserts the
    baseline resolves to the STRICTLY PRIOR trading session (Thursday),
    not the same session re-picked (Friday)."""

    @pytest.fixture
    async def conn(self):
        import asyncpg
        c = await asyncpg.connect(
            host="/tmp", port=5432, user=_getpass.getuser(), database="postgres",
        )
        try:
            yield c
        finally:
            await c.close()

    def _fixture_rows(self):
        from datetime import date as _date
        return [
            # Thursday's real close-reset snapshot — the correct baseline.
            ("ACC1", "TCS", "positions", 5, 100.0, 1000.0,
             _date(2026, 9, 17), datetime(2026, 9, 17, 23, 46, 0, tzinfo=IST)),
            # Friday's OWN same-session close-reset write (the `<exch>:close`
            # handler firing before `close_settled`) — must NOT be picked
            # as "baseline" for the Saturday-stamped display batch below.
            ("ACC1", "TCS", "positions", 5, 105.0, 1500.0,
             _date(2026, 9, 18), datetime(2026, 9, 18, 23, 46, 0, tzinfo=IST)),
            # Friday's close_settled write, crossing midnight — `date`
            # column = Saturday, captured_at = Saturday 00:00:19. This is
            # the "current" display batch.
            ("ACC1", "TCS", "positions", 5, 110.0, 1800.0,
             _date(2026, 9, 19), datetime(2026, 9, 19, 0, 0, 19, tzinfo=IST)),
        ]

    async def test_new_anchor_resolves_baseline_to_strictly_prior_session(self, conn):
        from backend.api.routes.positions import _SESSION_ANCHOR_CUTOFF_TS_SQL

        result = await _run_baseline_pnl_final(conn, _SESSION_ANCHOR_CUTOFF_TS_SQL, self._fixture_rows())

        assert len(result) == 1
        assert float(result[0]["total_pnl"]) == 1000.0, (
            "baseline must resolve to Thursday's close-reset row (1000), "
            "not Friday's own earlier same-session write (1500) — got "
            f"{result}"
        )
        day_pnl = 1800.0 - float(result[0]["total_pnl"])
        assert day_pnl == 800.0, (
            "Day P&L must reflect Friday's genuine session change "
            "(1800 - 1000 = 800), not the fake ~0 / ~300 the old "
            "date-column formula produced"
        )

    async def test_old_date_column_anchor_reproduces_the_bug(self, conn):
        """Sanity check: the OLD (date-column) anchor, applied to the same
        fixture via real SQL, self-collides with Friday's own earlier
        write and produces a wrong (near-zero-delta) Day P&L — proving the
        new anchor is a genuine behavioral fix, not just a cosmetic one."""
        result = await _run_baseline_pnl_final(conn, _OLD_DATE_COLUMN_CUTOFF_TS_SQL, self._fixture_rows())

        assert len(result) == 1
        assert float(result[0]["total_pnl"]) == 1500.0, (
            "the OLD date-column anchor incorrectly picks Friday's own "
            "earlier same-session write as baseline (self-collision) — "
            f"got {result}"
        )
        wrong_day_pnl = 1800.0 - float(result[0]["total_pnl"])
        assert wrong_day_pnl == 300.0, "reproduces the fake near-zero Day P&L bug"
        assert wrong_day_pnl != 800.0

    async def test_flat_same_session_row_inflates_under_old_anchor_fixed_under_new(self, conn):
        """Audit item #5 cascading symptom, reproduced via the REAL
        two-stage SQL resolution: under the OLD anchor, the wrongly-
        selected Friday batch is flat (qty=0) for this symbol → excluded
        by `pnl_ranked`'s qty!=0 filter → `latest_pnl_batch` already
        committed to that single batch timestamp, so there is NO fallback
        to Thursday's still-valid row → base_pnl has NO entry at all
        (defaults to 0 downstream) → the full lifetime total_pnl (309200)
        would show as "today's" Day P&L. Under the NEW anchor, Friday's
        row is excluded from batch SELECTION entirely (it's outside the
        [Fri 08:00, Sat 08:00) window the fixed anchor targets), so
        Thursday's valid row is found correctly."""
        from datetime import date as _date
        from backend.api.routes.positions import _SESSION_ANCHOR_CUTOFF_TS_SQL

        rows = [
            ("ACC1", "TCS", "positions", 5, 100.0, 1000.0,
             _date(2026, 9, 17), datetime(2026, 9, 17, 23, 46, 0, tzinfo=IST)),  # Thu, valid
            # Friday's own same-session write — FLAT for this symbol
            # (position fully closed intraday before Friday's close).
            ("ACC1", "TCS", "positions", 0, 105.0, 0.0,
             _date(2026, 9, 18), datetime(2026, 9, 18, 23, 46, 0, tzinfo=IST)),
            ("ACC1", "TCS", "positions", 5, 110.0, 309200.0,
             _date(2026, 9, 19), datetime(2026, 9, 19, 0, 0, 19, tzinfo=IST)),  # current
        ]

        old_result = await _run_baseline_pnl_final(conn, _OLD_DATE_COLUMN_CUTOFF_TS_SQL, rows)
        assert len(old_result) == 0, (
            "OLD anchor: the flat Friday batch is the ONLY candidate "
            "(latest_pnl_batch already committed to it) and gets excluded "
            "by qty!=0 — base_pnl has no entry (defaults to 0 downstream), "
            "reproducing the +307,200 inflation mechanism — got "
            f"{old_result}"
        )

        new_result = await _run_baseline_pnl_final(conn, _SESSION_ANCHOR_CUTOFF_TS_SQL, rows)
        assert len(new_result) == 1
        assert float(new_result[0]["total_pnl"]) == 1000.0, (
            "NEW anchor must still find Thursday's valid batch even when "
            f"the same-session Friday row is flat — got {new_result}"
        )
        day_pnl = 309200.0 - float(new_result[0]["total_pnl"])
        assert day_pnl == 308200.0


