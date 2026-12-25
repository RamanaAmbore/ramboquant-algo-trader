"""Baseline-pnl / snapshot-close lookups split out of positions.py (pure no-behaviour extraction; positions re-exports every name)."""

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.positions")


import pandas as pd


# Shared CTE fragment — the batch-anchored base_pnl (yesterday's total_pnl)
# lookup. Embedded (via string formatting, no f-string interpolation of
# untrusted data) into the two hot-path combined queries below
# (`_fetch_snapshot_close_map`, `_positions_snapshot`) so each stays a
# SINGLE round trip, and reused verbatim by the standalone
# `_fetch_baseline_pnl_map` helper. See that helper's docstring for the
# full staleness-fix + kind-precedence rationale.
#
# CONTRACT: every caller must define a `latest_batch(account, cutoff_ts,
# max_at)` CTE before including this fragment.
#
#   `cutoff_ts` — the per-account upper bound (exclusive) the baseline
#     batch must be strictly older than.
#   `max_at`    — the "display" batch's own `captured_at` (exclusive upper
#     bound too). Needed IN ADDITION to `cutoff_ts`, not instead of it —
#     belt-and-suspenders against any future caller whose `cutoff_ts` isn't
#     strictly derived from `max_at`'s own session boundary.
#
#   - `_fetch_baseline_pnl_map` / `_fetch_snapshot_close_map` (live-fetch
#     callers): "current" isn't sourced from daily_book at all (it's a
#     live broker fetch), so every account shares one fixed `cutoff_ts`
#     (today's 08:00 IST boundary) with `max_at` set equal to it (a no-op
#     bound). This is NOT immune to self-collision in general — it is
#     safe ONLY while a market segment is genuinely live (a live-fetch
#     "current" during a real session is never equal to the most recent
#     daily_book close-reset row, so no collision). Calling these off a
#     fixed `today_08` cutoff while the market is FULLY CLOSED (weekend/
#     holiday/overnight) DOES self-collide — "today" isn't a live trading
#     session, so the most recent close-reset row's `captured_at` is
#     always < `today_08`, making it both the live-fetch "current" state
#     (broker returns the same frozen prior-session data) AND the
#     resolved "baseline" — verified empirically against real prod
#     `daily_book` data (2026-09 Day P&L audit round 3, item #3
#     follow-up). Callers off market hours must gate on
#     `_any_segment_open()` and use a closed-hours snapshot reader
#     instead — see `backend/api/routes/auth.py:_auth_nav_closed_hours_fallback`.
#   - `_positions_snapshot` (closed-hours reader): BOTH "current" (the
#     displayed batch) and "baseline" are daily_book batches, so
#     `cutoff_ts` must be anchored to the DISPLAYED batch's own trading
#     SESSION — derived purely from `latest_batch.max_at` (its own
#     `captured_at`), NEVER from the `date` column. `date` is stamped by
#     the writer from the wall-clock calendar day at write time, not the
#     trading session captured — a close_settled write that fires just
#     after midnight IST (e.g. MCX close 23:30 + a settled-offset that
#     crosses midnight) gets `date` = the NEXT calendar day, so a
#     `date`-based cutoff_ts sits a full day later than it should and lets
#     an EARLIER SAME-SESSION row (e.g. that day's own 16:00 IST NSE
#     close_settled write) slip through the `captured_at < cutoff_ts`
#     test and get picked as "baseline" — base_pnl ≈ current total_pnl,
#     collapsing Day P&L to ~0 (2026-09 Day P&L audit round 3, item #1;
#     reproduced on real prod data with a fake +307,200 on GOLD and an
#     exact 0 on a real weekend). The captured_at-derived boundary
#     (`date_trunc('day', (captured_at AT TIME ZONE 'Asia/Kolkata') -
#     INTERVAL '8 hours') + INTERVAL '8 hours'`) is immune to whatever the
#     `date` column says — it always resolves to the 08:00 IST start of
#     the [08:00, next 08:00) trading-day window `captured_at` itself
#     falls into, correctly excluding every row from that same window
#     (however late it was written) and landing on the strictly prior
#     trading day's close-reset row instead.
#
# `pnl_ranked` additionally excludes flat (`qty = 0`) rows — a fully
# closed historical row is not a "genuine continuation" of a position and
# must not serve as tomorrow's baseline for an unrelated fresh re-entry
# (audit item #5). `pnl_final` carries `kind` + `qty` alongside `total_pnl`
# so callers can detect a holdings-sourced baseline (see
# `positions_helpers._resolve_prev_settlement_pnl`) and gate/pro-rate it
# by the actual sold quantity instead of blindly promoting a holding's
# full lifetime P&L onto an unrelated same-symbol positions row (audit
# item #4).
_BASELINE_PNL_CTE_SQL = """
    latest_pnl_batch AS (
        SELECT daily_book.account, daily_book.kind,
               MAX(daily_book.captured_at) AS max_at
        FROM daily_book
        JOIN latest_batch ON latest_batch.account = daily_book.account
        WHERE daily_book.kind IN ('positions', 'holdings')
          AND daily_book.ltp IS NOT NULL AND daily_book.ltp > 0
          AND daily_book.captured_at < latest_batch.cutoff_ts
          AND daily_book.captured_at < latest_batch.max_at
        GROUP BY daily_book.account, daily_book.kind
    ),
    pnl_ranked AS (
        SELECT daily_book.account, daily_book.symbol, daily_book.kind,
               daily_book.total_pnl, daily_book.qty,
               ROW_NUMBER() OVER (
                   PARTITION BY daily_book.account, daily_book.symbol
                   ORDER BY CASE daily_book.kind WHEN 'positions' THEN 0 ELSE 1 END
               ) AS rn
        FROM daily_book
        JOIN latest_pnl_batch lpb
          ON daily_book.account = lpb.account AND daily_book.kind = lpb.kind
          AND daily_book.captured_at = lpb.max_at
        WHERE daily_book.kind IN ('positions', 'holdings')
          AND daily_book.total_pnl IS NOT NULL
          AND daily_book.qty IS NOT NULL AND daily_book.qty != 0
    ),
    pnl_final AS (
        SELECT account, symbol, total_pnl, kind, qty
        FROM pnl_ranked
        WHERE rn = 1
    )
"""


async def _fetch_baseline_pnl_map(cutoff) -> dict[tuple[str, str], float]:
    """Return base_pnl (yesterday's total_pnl) per (account, tradingsymbol),
    bound to the exact most-recent trading-day batch PER ACCOUNT PER KIND
    before `cutoff` — never an arbitrarily old stale row.

    Replaces the old unbounded `captured_at < today_08 ORDER BY DESC LIMIT 1`
    per-symbol lookup (which could walk back through days/weeks of history
    for a symbol that dropped out of recent batches) and the old 7-day
    `prev_batch` window in `_positions_snapshot` — both shared this same
    staleness risk. Symbols absent from the most-recent batch correctly
    default to base_pnl = 0 (no baseline row → new position) rather than
    reaching back further.

    kind IN ('positions', 'holdings') with a PER-KIND latest-batch anchor
    (not a single cross-kind MAX(captured_at)) — verified against
    production data that positions/holdings snapshots for the same account
    land milliseconds apart within one daily_snapshot run but are never
    exactly equal, so a single shared anchor would silently drop one kind's
    rows. When both kinds have a matching (account, symbol) row (the
    "holding sold into a CNC position" case — see CLAUDE.md "Holdings sold
    → P&L splits"), the 'positions' row wins: today's CNC row already
    contains the correct incremental base, whereas the stale 'holdings' row
    reflects yesterday's full holding.

    Returns {} on any DB error (safe to call unconditionally).
    """
    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text

    out: dict[tuple[str, str], float] = {}
    try:
        async with async_session() as session:
            result = await session.execute(_sql_text(f"""
                WITH latest_batch AS (
                    SELECT DISTINCT account,
                           CAST(:baseline_cutoff AS timestamptz) AS cutoff_ts,
                           CAST(:baseline_cutoff AS timestamptz) AS max_at
                    FROM daily_book
                    WHERE kind IN ('positions', 'holdings')
                ),
                {_BASELINE_PNL_CTE_SQL}
                SELECT account, symbol, total_pnl
                FROM pnl_ranked
                WHERE rn = 1
            """).bindparams(baseline_cutoff=cutoff))
            for account, symbol, total_pnl in result.all():
                key = (str(account), str(symbol))
                out[key] = float(total_pnl)
    except Exception as exc:
        logger.warning(f"_fetch_baseline_pnl_map failed: {exc}")
        return {}
    return out


async def _fetch_snapshot_close_map(
    raw: pd.DataFrame,
    cutoff,
) -> tuple[dict, dict, dict, dict]:
    """Query daily_book for the most-recent settlement LTP per (account, symbol).

    Returns the latest entry before today 08:00 IST — the prior-session
    settlement LTP.  Weekend/holiday startup snapshot writes are skipped by
    ``_task_daily_snapshot``; trading-day restart snapshots (00:30–08:00 IST)
    capture the correct MCX settlement LTP from the frozen tick buffer, so
    the single-query path is always correct.

    Returns ``(snapshot_map, prev_pnl_map, prev_pnl_kind_map, prev_pnl_qty_map)``.
    ``snapshot_map`` / ``prev_pnl_map`` are ``dict[tuple[str, str], float]``;
    ``prev_pnl_kind_map`` is ``dict[tuple[str, str], str]`` ('positions' /
    'holdings' — which kind the baseline came from); ``prev_pnl_qty_map`` is
    ``dict[tuple[str, str], float]`` (that winning row's `qty`). All keyed by
    ``(account, tradingsymbol)``. On any DB error logs a warning and returns
    four empty dicts.

    ``snapshot_map`` (ref_close) sourcing is UNCHANGED — governed by the
    documented "close_price / ltp invariant — DO NOT CHANGE" rule in
    CLAUDE.md (unbounded per-symbol DISTINCT ON ... ORDER BY captured_at
    DESC). ``prev_pnl_map`` (base_pnl) is sourced from the batch-anchored
    ``_BASELINE_PNL_CTE_SQL`` fragment (same logic as the standalone
    ``_fetch_baseline_pnl_map`` helper — see its docstring for the full
    staleness-fix + kind='positions'/'holdings' precedence rationale) so a
    symbol absent from the most-recent per-account trading-day batch
    correctly defaults to base_pnl = 0 instead of reaching back to an
    arbitrarily old row. ``prev_pnl_kind_map`` / ``prev_pnl_qty_map`` let
    the caller (`_backfill_prev_settlement_pnl`) detect a holdings-sourced
    baseline and gate/pro-rate it via
    `positions_helpers._resolve_prev_settlement_pnl` (audit item #4) rather
    than blindly promoting a holding's full lifetime P&L onto an unrelated
    same-symbol positions row. Both halves are combined into ONE query (a
    FULL OUTER JOIN of the two independently-keyed result sets) so this
    remains a single round trip, same as before this fix.
    """
    from datetime import datetime as _dt
    from sqlalchemy import text as _sql_text
    from backend.shared.helpers.date_time_utils import timestamp_indian

    # The CALLER's cutoff (`settlement_cutoff_for` — the last PASSED 08:00 IST
    # boundary) is authoritative. The old code ignored it and rebuilt
    # `now.replace(hour=8)`, which between 00:00 and 08:00 IST is a FUTURE
    # 08:00, so the prior session's own EOD batch counted as "before the
    # cutoff" and Day P&L collapsed to ~0 (2026-12-16 NavStrip audit D1).
    if isinstance(cutoff, _dt):
        today_08 = cutoff
    else:
        from backend.shared.helpers.session_anchor import session_anchor
        today_08 = session_anchor(timestamp_indian())

    snapshot_map: dict[tuple[str, str], float] = {}
    prev_pnl_map: dict[tuple[str, str], float] = {}
    prev_pnl_kind_map: dict[tuple[str, str], str] = {}
    prev_pnl_qty_map: dict[tuple[str, str], float] = {}
    try:
        from backend.api.database import async_session
        async with async_session() as session:
            result = await session.execute(_sql_text(f"""
                    WITH latest_batch AS (
                        SELECT DISTINCT account,
                               CAST(:today_08 AS timestamptz) AS cutoff_ts,
                               CAST(:today_08 AS timestamptz) AS max_at
                        FROM daily_book
                        WHERE kind IN ('positions', 'holdings')
                    ),
                    {_BASELINE_PNL_CTE_SQL},
                    snapshot_close AS (
                        SELECT DISTINCT ON (account, symbol)
                               account, symbol, ltp AS ref_close,
                               captured_at AS ref_at
                        FROM daily_book
                        WHERE kind = 'positions'
                          AND ltp IS NOT NULL AND ltp > 0
                          AND captured_at < :today_08
                        ORDER BY account, symbol, captured_at DESC
                    )
                    SELECT
                        COALESCE(sc.account, pf.account) AS account,
                        COALESCE(sc.symbol, pf.symbol)   AS symbol,
                        sc.ref_close,
                        pf.total_pnl,
                        pf.kind,
                        pf.qty,
                        sc.ref_at
                    FROM snapshot_close sc
                    FULL OUTER JOIN pnl_final pf
                      ON pf.account = sc.account AND pf.symbol = sc.symbol
                """).bindparams(today_08=today_08))
            ref_at_map: dict = {}
            for _row in result.all():
                account, symbol, ref_close, total_pnl, pnl_kind, pnl_qty = _row[:6]
                key = (str(account), str(symbol))
                if ref_close is not None:
                    snapshot_map[key] = float(ref_close)
                    if len(_row) > 6 and _row[6] is not None:
                        ref_at_map[key] = _row[6]
                if total_pnl is not None:
                    prev_pnl_map[key] = float(total_pnl)
                if pnl_kind is not None:
                    prev_pnl_kind_map[key] = str(pnl_kind)
                if pnl_qty is not None:
                    prev_pnl_qty_map[key] = float(pnl_qty)
    except Exception as e:
        logger.warning(f"daily_book close-override query failed: {e}")
        return {}, {}, {}, {}

    # GAP-05: batch timestamps ride on the frame (caller flags stale ones).
    raw.attrs["_snapshot_ref_at"] = ref_at_map
    return snapshot_map, prev_pnl_map, prev_pnl_kind_map, prev_pnl_qty_map


def _patch_close_from_snapshot_map(
    raw: pd.DataFrame,
    snapshot_map: dict,
) -> list:
    """Apply snapshot LTP values to ``raw`` row-by-row.

    For every row matched in *snapshot_map*:
    - Sets ``prev_close`` unconditionally (the frozen prior-session
      settlement price consumed by the frontend formula).
    - Replaces ``prev_close`` only when the snapshot LTP diverges from
      the current value by more than a tiny epsilon (0.005) — protects
      against rounding noise.

    Returns the list of indices where ``prev_close`` was actually patched.
    """
    patched_idx: list = []
    for idx in raw.index:
        key = (str(raw.at[idx, 'account']), str(raw.at[idx, 'tradingsymbol']))
        snap_ltp = snapshot_map.get(key)
        if snap_ltp is None:
            continue
        # Set prev_close for ALL matched rows regardless of epsilon check —
        # this is the frozen prior-session settlement price consumed by the
        # frontend's (ltp − prev_close) × qty formula.
        try:
            current_close = float(raw.at[idx, 'prev_close']) if pd.notna(raw.at[idx, 'prev_close']) else 0.0
        except (TypeError, ValueError):
            current_close = 0.0
        raw.at[idx, 'prev_close'] = snap_ltp
        if abs(snap_ltp - current_close) <= 0.005:
            continue
        patched_idx.append(idx)
    return patched_idx
