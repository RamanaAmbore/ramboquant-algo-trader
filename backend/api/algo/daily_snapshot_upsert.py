"""daily_book upsert SQL and batch-stamp helper (moved out of daily_snapshot.py;
the facade re-exports `_UPSERT_SQL`).

#25 Sprint 1 (Snapshots):
  GAP-09  a settled row is never replaced by a non-settled or earlier-batch
          write (ltp / day_pnl / total_pnl / payload keep their settled values).
  GAP-64  a write that carries no ltp (exchange still open) never replaces
          total_pnl of a row that already has one, so total_pnl stays in step
          with ltp.
  GAP-63  every positions/holdings row of an (account, date) shares the newest
          captured_at (`stamp_batch_rows`), so a row a later write skipped does
          not drop out of the latest batch.
  GAP-10  prev_close is still never overwritten once it holds a value, but a
          NULL / zero first write is filled by a later write that carries one
          (operator 2026-12-25). Replacing a non-settlement-sourced value is
          not done here: no source tag exists without a schema change.
"""
from __future__ import annotations

from sqlalchemy import text

# json.dumps default separators produce this exact token (daily_snapshot_rows.py).
_OLD_SETTLED = "(daily_book.payload_json LIKE '%\"settled\": true%')"
_NEW_SETTLED = "(EXCLUDED.payload_json LIKE '%\"settled\": true%')"
# GAP-09: protect a settled row from a less final (unsettled / earlier) write.
_PROTECT = (f"({_OLD_SETTLED} AND (NOT COALESCE({_NEW_SETTLED}, FALSE) "
            f"OR EXCLUDED.captured_at < daily_book.captured_at))")

_UPSERT_SQL = text(f"""
    INSERT INTO daily_book
        (date, account, segment, kind, symbol, exchange,
         qty, lots, lot_size, avg_cost, ltp, day_pnl, total_pnl, prev_close,
         prev_close_backup,
         payload_json, captured_at)
    VALUES
        (:date, :account, :segment, :kind, :symbol, :exchange,
         :qty, :lots, :lot_size, :avg_cost, :ltp, :day_pnl, :total_pnl, :previous_close,
         :previous_close_backup,
         :payload_json, :captured_at)
    ON CONFLICT (date, account, kind, symbol) DO UPDATE SET
        segment        = EXCLUDED.segment,
        exchange       = EXCLUDED.exchange,
        qty            = EXCLUDED.qty,
        lots           = EXCLUDED.lots,
        lot_size       = EXCLUDED.lot_size,
        avg_cost       = EXCLUDED.avg_cost,
        ltp            = CASE
                           WHEN {_PROTECT} THEN daily_book.ltp
                           WHEN daily_book.qty = 0 AND daily_book.ltp IS NOT NULL
                               THEN daily_book.ltp
                           ELSE COALESCE(NULLIF(EXCLUDED.ltp, 0), daily_book.ltp)
                         END,
        day_pnl        = CASE WHEN {_PROTECT} THEN daily_book.day_pnl ELSE
                         CASE WHEN EXCLUDED.ltp IS NOT NULL THEN COALESCE(EXCLUDED.day_pnl, daily_book.day_pnl) ELSE daily_book.day_pnl END
                         END,
        total_pnl      = CASE
                           WHEN {_PROTECT} THEN daily_book.total_pnl
                           WHEN EXCLUDED.ltp IS NULL AND daily_book.ltp IS NOT NULL THEN daily_book.total_pnl
                           ELSE EXCLUDED.total_pnl
                         END,
        prev_close     = CASE
                           WHEN daily_book.prev_close IS NULL OR daily_book.prev_close <= 0
                               THEN COALESCE(NULLIF(EXCLUDED.prev_close, 0), daily_book.prev_close)
                           ELSE daily_book.prev_close
                         END,
        prev_close_backup = COALESCE(daily_book.prev_close_backup, daily_book.prev_close),
        payload_json   = CASE WHEN {_PROTECT} THEN daily_book.payload_json ELSE
                         CASE WHEN EXCLUDED.ltp IS NOT NULL THEN EXCLUDED.payload_json ELSE daily_book.payload_json END
                         END,
        captured_at    = CASE
                           WHEN {_OLD_SETTLED} AND EXCLUDED.captured_at < daily_book.captured_at
                               THEN daily_book.captured_at
                           ELSE EXCLUDED.captured_at
                         END
""")

_STAMP_SQL = text("""
    UPDATE daily_book SET captured_at = :stamp
    WHERE date = :date AND account = :account AND kind = :kind AND captured_at < :stamp
""")


async def stamp_batch_rows(session, rows: list[dict], stamp) -> None:
    """GAP-63: advance every other positions/holdings row of each written
    (date, account, kind) to *stamp* so rows a write skipped stay in the latest
    batch. Values are untouched; only the batch stamp moves."""
    keys = {(r["date"], r["account"], r["kind"]) for r in rows
            if r.get("kind") in ("positions", "holdings")}
    for d, account, kind in keys:
        await session.execute(_STAMP_SQL, {"stamp": stamp, "date": d,
                                           "account": account, "kind": kind})
