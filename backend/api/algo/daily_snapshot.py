"""
Daily book snapshot — captures holdings / positions / trades from every
loaded Kite account and upserts them into the daily_book table.

Called:
  - by _task_daily_snapshot in background.py (at 15:35 IST + once at startup)
  - by POST /api/admin/pnl/snapshot (manual / backfill)

NOTE on trades: kite.trades() only returns TODAY's trades. Snapshotting a
past date will produce holdings + positions rows but ZERO trades rows — the
broker SDK has no historical trades endpoint. Historical trade data must be
imported via the CSV upload path (future).
"""

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import text

from backend.api.database import async_session
from backend.api.helpers import exchange_clock as _exchange_clock
from backend.api.helpers.segment_cfg import snapshot_mid_session
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.shared.helpers.ramboq_logger import get_logger

from backend.api.algo.daily_snapshot_rows import (  # noqa: F401
    _INTRADAY_FIELDS,
    _closed_position_exit_ltp,
    _extract_snapshot_extras,
    _funds_rows,
    _is_zero_payload_row,
    _position_previous_close,
    _positions_build_row,
    _positions_load_lot_index,
    _positions_qty_fields,
    _positions_row_total_pnl,
    _row_payload_with_extras,
    _snap_compute_day_pnl,
    _snap_position_eod_vals,
    _trades_rows,
    kite_seg_from_exchange,
)
from backend.api.algo.daily_snapshot_fetch import (  # noqa: F401
    _backfill_build_df,
    _backfill_market_data_dicts,
    _backfill_patch_prices,
    _backfill_recompute_derived,
    _fetch_account_data,
    _safe_fetch,
    _snap_fetch_funds,
    _snap_patch_single_price_row,
    _snap_safe_avg_qty,
)
from backend.api.algo.daily_snapshot_misc import (  # noqa: F401
    _snap_all_filtered,
    _snap_bars_to_points,
    _snap_broadcast_book_changed,
)

logger = get_logger(__name__)


# Reuse background.py's executor when called from there; create a local one
# for the admin endpoint path.
_local_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ramboq-snap")


# ---------------------------------------------------------------------------
# Safe fetch helper
# ---------------------------------------------------------------------------

from typing import Any as _Any, Callable as _Callable


# ---------------------------------------------------------------------------
# Segment classifier
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Per-account fetch helpers (sync — run in executor)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Row builders
# ---------------------------------------------------------------------------


def _snap_holding_eod_vals(
    r: dict, mid_session: bool
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Compute (ltp_val, day_pnl_v, total_pnl_v) for one holdings row.

    Returns None for ltp/day_pnl when mid-session to prevent partial-day
    values from polluting the EOD snapshot.

    ``day_pnl_v`` is total P&L (per-share ``day_change`` × qty) so that
    ``_build_holding_row_from_snapshot`` in holdings.py can divide by
    ``close_notional = prev_close × qty`` to get the correct percentage.
    Storing only the per-share value understated the percentage for qty > 1.
    """
    last_price = r.get("last_price")
    day_change = r.get("day_change")
    total_pnl_raw = r.get("pnl")
    qty = int(r.get("quantity") or r.get("opening_quantity") or 1)
    ltp_val   = None if mid_session else (float(last_price) if last_price is not None else None)
    # Dhan and some brokers return last_price=0 on non-trading days (weekends,
    # holidays). Fall back to close_price / previous_close so the row survives
    # the _is_zero_payload_row guard and Pulse shows prior-session prices.
    if not mid_session and not ltp_val:
        _fallback = r.get("close_price") or r.get("prev_close") or r.get("previous_close")
        if _fallback:
            ltp_val = float(_fallback)
    # When close_price=0, Kite's day_change = ltp - 0 = ltp (BHAV not yet published).
    # Storing day_pnl = ltp × qty would yield 100% day P&L%. Write None so the
    # UPSERT COALESCE preserves the existing correct value from the NON-MCX snapshot.
    # Check for zero-close guard: Kite sets close_price=0 when BHAV not yet published.
    # Must check close_price explicitly (not via `or`) so close_price=0 still fires
    # the guard rather than silently falling through to prev_close.
    _raw_close_price = r.get("close_price")
    _close_price = _raw_close_price if _raw_close_price is not None else r.get("prev_close")
    _close_zero = _close_price is not None and float(_close_price) == 0.0
    day_pnl_v = None if mid_session or _close_zero else (
        float(day_change) * qty if day_change is not None else None
    )
    total_pnl_v = float(total_pnl_raw) if total_pnl_raw is not None else None
    return ltp_val, day_pnl_v, total_pnl_v


def _holdings_rows(
    account: str, target_date: date, raw: list[dict], now_ist: datetime,
    *, settled: bool = False, market_open: bool = True,
    prev_ltp_map: dict | None = None,
) -> list[dict]:
    rows = []
    skipped = 0
    for r in raw:
        symbol = r.get("tradingsymbol", "")
        if not symbol:
            continue
        exchange = r.get("exchange", "NSE")
        # When market_open=False (e.g., holiday startup), force EOD mode unconditionally.
        mid_session = snapshot_mid_session(exchange, market_open)
        ltp_val, day_pnl_v, total_pnl_v = _snap_holding_eod_vals(r, mid_session)

        # ltp=0 neutralisation (non-mid-session only):
        # Dhan returns last_price=0 for NSE holdings at MCX settlement time.
        # Set ltp_val=None so UPSERT NULLIF preserves the existing settlement
        # ltp from Friday. Do NOT use `continue` — skipping the row would
        # remove NSE holdings from the 23:45 batch and the reader would miss
        # them when max_at is driven to 23:45 by MCX rows.
        if not mid_session and ltp_val is not None and ltp_val == 0.0:
            ltp_val = None
            logger.debug(f"holdings: ltp=0 neutralised for {symbol} (non-mid-session)")

        # Bad-payload guard: broker returned all zeros for a real holding.
        # This is the fingerprint of an invalid/expired token (e.g. ZG0790
        # auth failure). Skip the row — the existing snapshot (if any) is
        # preserved untouched, which is far better than overwriting it with zeros.
        if not mid_session and _is_zero_payload_row(r, ltp_val, day_pnl_v, total_pnl_v):
            skipped += 1
            continue

        # Holdings are eq-only (no MCX), so this branch matters only on
        # mid-NSE-session snapshots — e.g. an operator triggering a manual
        # snapshot via /admin during market hours. Mid-session ltp/day_pnl
        # would feed downstream P&L summation as a partial-day value
        # masquerading as EOD, so emit None and let the next EOD pass
        # (15:35 IST default) fill them.
        _h_qty = int(r.get("quantity") or r.get("opening_quantity") or 0)
        rows.append({
            "date":         target_date,
            "account":      account,
            "segment":      kite_seg_from_exchange(exchange),
            "kind":         "holdings",
            "symbol":       symbol,
            "exchange":     exchange,
            "qty":          _h_qty,
            "lots":         _h_qty,   # Holdings are equity — 1 share = 1 unit
            "lot_size":     1,
            "avg_cost":     float(r["average_price"]) if r.get("average_price") is not None else None,
            "ltp":            ltp_val,
            "day_pnl":        day_pnl_v,
            "total_pnl":      total_pnl_v,
            "previous_close": (
                float(r.get("close_price") or r.get("prev_close"))
                if (r.get("close_price") or r.get("prev_close")) else None
            ),
            "payload_json":   _row_payload_with_extras(r, ltp_val, settled),
        })
    if skipped:
        logger.warning(
            f"Snapshot [{account}] holdings: skipped {skipped}/{skipped + len(rows)} rows "
            f"with ltp=0/day_pnl=0/total_pnl=0 (likely invalid token — prior snapshot preserved)"
        )
    return rows


def _positions_rows(
    account: str, target_date: date, raw: list[dict], now_ist: datetime,
    *, settled: bool = False, market_open: bool = True,
    prev_ltp_map: dict | None = None,
) -> list[dict]:
    _kite_lot_index = _positions_load_lot_index()

    rows: list[dict] = []
    skipped = 0
    for r in raw:
        symbol = r.get("tradingsymbol", "")
        if not symbol:
            continue
        exchange = r.get("exchange", "NFO")

        qty_contracts, lots_val, lot_size_val, r_for_pnl, pnl_mult = (
            _positions_qty_fields(r, exchange, symbol, _kite_lot_index)
        )
        # Need the raw multiplier for _closed_position_exit_ltp; re-derive cheaply.
        raw_mult   = r.get("multiplier")
        multiplier = int(float(raw_mult)) if raw_mult else 1
        if multiplier < 1:
            multiplier = 1

        # When market_open=False (e.g., holiday startup), force EOD mode unconditionally.
        mid_session = snapshot_mid_session(exchange, market_open)
        # Use broker's close_price/prev_close as prior-session settlement reference.
        # Falls back to None when absent/zero (cold-boot first day).
        # Kite raw rows use "close_price"; Dhan/Groww normalized rows use "prev_close".
        _broker_close = r.get("close_price") or r.get("prev_close")
        pos_close_ref = float(_broker_close) if _broker_close else None
        # Captured AT EOD (after the exchange closes) this is the correct
        # day_pnl. Captured MID-SESSION it's a partial-day value — skip.
        ltp_val, day_pnl, total_pnl_v, skip = _snap_position_eod_vals(
            r_for_pnl, mid_session, qty_contracts, pnl_mult, close_ref=pos_close_ref,
        )
        if skip:
            skipped += 1
            continue

        oq_raw = float(r.get("overnight_quantity") or 0)
        avg_px = float(r.get("average_price") or 0)

        rows.append(_positions_build_row(
            r, account, target_date, exchange, symbol,
            qty_contracts, lots_val, lot_size_val,
            ltp_val, day_pnl,
            oq_raw, avg_px, pos_close_ref,
            settled, multiplier,
        ))
    if skipped:
        logger.warning(
            f"Snapshot [{account}] positions: skipped {skipped}/{skipped + len(rows)} rows "
            f"with ltp=0/day_pnl=0/total_pnl=0 (likely invalid token — prior snapshot preserved)"
        )
    return rows


# ---------------------------------------------------------------------------
# Upsert helper
# ---------------------------------------------------------------------------

from backend.api.algo.daily_snapshot_upsert import _UPSERT_SQL, stamp_batch_rows, tag_prev_close_source  # noqa: E402,F401


async def _upsert_rows(rows: list[dict], *, captured_at: "datetime | None" = None) -> int:
    """Upsert a batch of row dicts. Returns count of rows processed.

    `captured_at` — explicit stamp override for every row in this batch.
    Every normal caller (the main EOD snapshot write) omits this and gets
    the default `datetime.now(timezone.utc)` stamp, byte-identical to
    this function's behaviour before this parameter existed.

    Only `run_expiry_devolve_backfill()` passes an explicit value — the
    already-persisted EOD batch's own `captured_at` for that account, so
    a backfilled row joins the SAME batch instead of becoming a later,
    exclusive "latest batch" that would mask every other row the main
    EOD write already captured correctly for that account (2026-11-28
    fix). Stamping a backfilled row with `now()` would make
    `positions.py`'s `latest_batch` CTE (`DISTINCT ON (account) ... ORDER
    BY captured_at DESC`) pick ONLY the backfilled row as "current" for
    that account — every other, correctly-captured position would drop
    out of the closed-hours grid — and would make `_fetch_baseline_pnl_map`
    / `_BASELINE_PNL_CTE_SQL`'s per-account-per-kind `MAX(captured_at)`
    anchor the NEXT session's Day P&L baseline to that one backfilled
    symbol alone, losing every other leg's baseline for the whole
    session. See `run_expiry_devolve_backfill()`'s own call site for the
    helper (`_edb_existing_captured_at_for_account`) that resolves the
    value this parameter must be passed.
    """
    if not rows:
        return 0
    explicit_stamp = captured_at is not None
    stamp = captured_at if captured_at is not None else datetime.now(timezone.utc)
    for r in rows:
        r["captured_at"] = stamp
        # Seed previous_close_backup with the same value as previous_close on first INSERT.
        # ON CONFLICT preserves the first-ever written value via COALESCE.
        # NOTE: the dict keys are still "previous_close" / "previous_close_backup" because
        # they bind to the SQL named params :previous_close / :previous_close_backup;
        # the INSERT column names are now prev_close / prev_close_backup (post-rename).
        if "previous_close_backup" not in r:
            r["previous_close_backup"] = r.get("previous_close")
    tag_prev_close_source(rows)
    async with async_session() as session:
        await session.execute(_UPSERT_SQL, rows)
        if not explicit_stamp:  # GAP-63 (the devolve backfill joins an existing batch)
            await stamp_batch_rows(session, rows, stamp)
        await session.commit()
    return len(rows)


async def _frozen_protected_symbols(
    candidates: "list[tuple[str, str, datetime]]", current_symbols: set, now_ist: datetime,
) -> set[str]:
    """Return the subset of *candidates* (symbol, exchange, captured_at)
    NOT already in *current_symbols* that are still inside their own
    expiry-day freeze window (`expiry_freeze.expiry_status(...) ==
    "frozen"`).

    Shared by both orphan-sweep variants below so the EXPIRED-vs-CLOSED
    distinction (see `expiry_freeze` module docstring) is applied
    identically regardless of which sweep is running. A candidate that
    isn't a parseable F&O contract, or whose own session-of-closure
    predates its real expiry (an ORDINARY closed position — see
    `expiry_freeze.expiry_if_closed_on_own_expiry_day`), returns
    "not_expiry" and is correctly left OUT of the protected set — the
    existing sweep behaviour for every non-expiry row is completely
    unchanged by this function's existence.
    """
    from backend.api.algo.expiry_freeze import expiry_status

    protected: set[str] = set()
    for symbol, exchange, captured_at in candidates:
        if symbol in current_symbols:
            continue
        status = await expiry_status(symbol, captured_at, exchange, now_ist)
        if status == "frozen":
            protected.add(symbol)
    return protected


async def _delete_orphan_positions(
    target_date: date, account: str, current_symbols: set
) -> int:
    """Delete daily_book positions rows no longer returned by the broker.

    Called only after a confirmed successful broker positions fetch (even if
    empty). An empty current_symbols set means all positions are closed —
    deletes all rows for (target_date, account, 'positions') EXCEPT any
    symbol still inside its own expiry-day freeze window (see
    `_frozen_protected_symbols` / `backend.api.algo.expiry_freeze` module
    docstring for the full operator rule and rationale — in short: a
    contract that expired keeps its last-minute-of-expiry-day row exactly
    as captured until the next real market-open session, whereas a
    position simply closed by normal trading with time still left on the
    contract is swept immediately, completely unchanged from before this
    fix).

    Returns the number of rows deleted.
    """
    from sqlalchemy import bindparam as _bp
    from backend.shared.helpers.date_time_utils import timestamp_indian

    async with async_session() as session:
        cand_rows = (await session.execute(text(
            "SELECT symbol, exchange, captured_at FROM daily_book "
            "WHERE date = :date AND account = :account AND kind = 'positions'"
        ), {"date": target_date, "account": account})).all()

        protected = await _frozen_protected_symbols(
            [(s, e, c) for s, e, c in cand_rows], current_symbols, timestamp_indian(),
        )
        keep_symbols = set(current_symbols) | protected

        if keep_symbols:
            stmt = text(
                "DELETE FROM daily_book "
                "WHERE date = :date AND account = :account AND kind = 'positions' "
                "AND symbol NOT IN :symbols"
            ).bindparams(_bp("symbols", expanding=True))
            result = await session.execute(
                stmt,
                {"date": target_date, "account": account, "symbols": list(keep_symbols)},
            )
        else:
            # Broker returned no positions and nothing is frozen — all
            # closed; wipe today's rows. (Unchanged from pre-fix behaviour
            # for the common case where nothing is protected.)
            stmt = text(
                "DELETE FROM daily_book "
                "WHERE date = :date AND account = :account AND kind = 'positions'"
            )
            result = await session.execute(
                stmt, {"date": target_date, "account": account}
            )
        await session.commit()
        return result.rowcount


async def _prior_orphan_anchor(session, account: str) -> "datetime | None":
    """Return the prune anchor for *account* — the most recent
    `captured_at` among TODAY's 'positions' rows OR the confirmed-empty
    'positions_empty' sentinel (see `_write_confirmed_empty_marker`).

    Including 'positions_empty' in this anchor is the fix for failure
    mode 2 (2026-09 investigation, account ZJ6294/GOLDM): an account that
    goes fully flat writes ZERO real 'positions' rows that day, so
    without the sentinel this MAX() stays NULL forever and the sweep
    below is a permanent no-op — a stale row is then "frozen forever"
    instead of "frozen until the correct 8AM-next-market-open boundary".
    The main DELETE below still only ever touches `kind = 'positions'`
    rows — the sentinel itself is a different `kind` and is never a
    delete target through this path.
    """
    row = await session.execute(text(
        "SELECT MAX(captured_at) FROM daily_book "
        "WHERE kind IN ('positions', 'positions_empty') AND account = :account "
        "AND date >= CURRENT_DATE"
    ), {"account": account})
    return row.scalar()


async def _delete_prior_orphan_positions(account: str, current_symbols: set) -> int:
    """Delete positions rows from the most-recent prior-day snapshot batch
    that are no longer returned by the broker (e.g. after overnight settlement),
    EXCEPT any symbol still inside its own expiry-day freeze window (see
    `_frozen_protected_symbols`).

    _positions_snapshot reads by MAX(captured_at) — without this cleanup,
    settled positions from the prior session persist visible during off-hours
    until the next trading-day snapshot overwrites them.
    """
    from sqlalchemy import bindparam as _bp
    from backend.shared.helpers.date_time_utils import timestamp_indian

    async with async_session() as session:
        anchor = await _prior_orphan_anchor(session, account)
        if anchor is None:
            # No anchor yet today (no real positions row AND no
            # confirmed-empty marker written yet) — nothing to prune.
            # This used to be an implicit no-op via `captured_at < NULL`
            # inside the DELETE's own WHERE clause; made explicit here so
            # the "why" is documented at the one place it actually matters.
            return 0

        cand_rows = (await session.execute(text(
            "SELECT symbol, exchange, captured_at FROM daily_book "
            "WHERE kind = 'positions' AND account = :account "
            "AND captured_at < :anchor AND captured_at >= NOW() - INTERVAL '7 days'"
        ), {"account": account, "anchor": anchor})).all()

        protected = await _frozen_protected_symbols(
            [(s, e, c) for s, e, c in cand_rows], current_symbols, timestamp_indian(),
        )
        keep_symbols = set(current_symbols) | protected

        if keep_symbols:
            stmt = text(
                "DELETE FROM daily_book "
                "WHERE kind = 'positions' AND account = :account "
                "AND captured_at < :anchor "
                "AND captured_at >= NOW() - INTERVAL '7 days' "
                "AND symbol NOT IN :symbols"
            ).bindparams(_bp("symbols", expanding=True))
            result = await session.execute(
                stmt,
                {"account": account, "anchor": anchor, "symbols": list(keep_symbols)},
            )
        else:
            stmt = text(
                "DELETE FROM daily_book "
                "WHERE kind = 'positions' AND account = :account "
                "AND captured_at < :anchor "
                "AND captured_at >= NOW() - INTERVAL '7 days'"
            )
            result = await session.execute(stmt, {"account": account, "anchor": anchor})
        await session.commit()
        return result.rowcount


async def _write_confirmed_empty_marker(account: str, target_date: date, now_ist: datetime) -> None:
    """Write a `kind='positions_empty'` sentinel row when the broker has
    CONFIRMED (not merely failed-and-defaulted) that *account* has zero
    open positions on *target_date*.

    The exact bug this closes (failure mode 2, 2026-09 investigation,
    account ZJ6294/GOLDM): `_positions_rows` produces zero rows on a
    genuinely flat day, so `_upsert_rows([])` is a no-op and NOTHING gets
    written for `kind='positions'` that day. `_delete_prior_orphan_positions`'s
    anchor (`MAX(captured_at)` for today) then stays NULL forever, so its
    `captured_at < anchor` predicate is never true, so the sweep never
    runs for that account again — a stale expired-contract row is then
    frozen FOREVER instead of frozen only until the operator's correct
    8AM-next-market-open boundary (`expiry_freeze.next_market_open_ist`).
    This marker is precisely the difference between "we checked today and
    there is genuinely nothing" (write it) and "we never successfully
    checked" (broker call raised, or returned an ambiguous non-confirming
    payload — do NOT write it). See `_fetch_account_data`'s
    `positions_confirmed` flag, and CLAUDE.md's "Alert evaluation and
    latching" missing-vs-zero convention this mirrors.

    Uses a DISTINCT `kind` ('positions_empty', not 'positions') specifically
    so this marker never collides with any of the many existing
    `kind='positions'` / `kind IN ('positions','holdings')` readers across
    the codebase (`_positions_snapshot`'s `latest_batch` CTE — which
    additionally requires `ltp > 0`, so a NULL-ltp sentinel would never
    qualify anyway — `_sparkline_universe_symbols`, NAV, symbol_summary,
    `_preload_snapshot_sentinels` in background.py, etc.). Only
    `_prior_orphan_anchor` above is taught to also look at this kind.
    """
    row = {
        "date":           target_date,
        "account":        account,
        "segment":        "none",
        "kind":           "positions_empty",
        "symbol":         "__EMPTY__",
        "exchange":       None,
        "qty":            0,
        "lots":           0,
        "lot_size":       1,
        "avg_cost":       None,
        "ltp":            None,
        "day_pnl":        None,
        "total_pnl":      None,
        "previous_close": None,
        "payload_json":   json.dumps({
            "confirmed_empty": True, "captured_at": now_ist.isoformat(),
        }),
    }
    await _upsert_rows([row])


async def fix_daily_book_prev_close(
    now_ist=None,
    *,
    settlement_map: "dict[tuple[str, str], float] | None" = None,
) -> int:
    """Update prev_close for today's daily_book rows.

    Two modes depending on the time of day (overnight or new-session mode):

    Overnight mode (now_ist < today's session open):
      Reads yesterday's daily_book.prev_close (= prior-prior-session settlement).
      Updates only rows where prev_close ≈ ltp (stale data from prior bug).
      Saves old value into prev_close_backup before overwriting.
      After fix: day_change = (today's settlement - prior-prior-session) × qty,
      showing yesterday's session performance during the closed-hours window.

    New-session mode (now_ist >= today's session open, i.e. 08:00 IST):
      When settlement_map is provided (fetched from broker at 08:00 IST), updates
      today's daily_book rows using broker close_price values from that map.
      Both ltp and prev_close are set to close_price so that
      _override_stale_close_from_snapshot reads the correct settlement price,
      making day P&L ≈ 0 at session open.
      Falls back to yesterday's daily_book.ltp when settlement_map is absent
      (empty/None, or the settlement_map UPDATE raised). In that fallback too,
      both ltp and prev_close are set to the SAME reference value together —
      matching the settlement_map path's invariant — so that LTP and P.Close
      agree immediately after the 08:00 IST transition in both cases.
    """
    # Gate: do not run on non-trading days (weekends / holidays).
    # _is_market_day_today() reads from the DB-backed exchange_schedule cache,
    # which returns False on weekends (weekday filter) and holidays (open_time=None).
    # NOT fail-open: a cold (empty) cache makes _is_market_day_today() return False, so this
    # returns 0 (GAP-60; marker handling is GAP-59).
    if not _exchange_clock._is_market_day_today():
        logger.info("[PREV-CLOSE-FIX] skipped — not a trading day today")
        return 0

    if now_ist is None:
        now_ist = timestamp_indian()
    midnight = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    today = now_ist.date()

    _open = _exchange_clock.get_nse_open_time()   # sync — set at startup and at the daily holiday refresh (05:30 IST by default)
    if _open is None:
        return 0                      # holiday — no transition fires
    today_open = midnight.replace(hour=_open.hour, minute=_open.minute, second=0, microsecond=0)

    if now_ist < today_open:
        src_tag = "broker"   # overnight: copies a stored prev_close, not a settlement ltp
        ref_col = "prev_close"
        ref_cond = "prev_close IS NOT NULL AND prev_close > 0"
        epsilon = 0.005   # only fix rows where prev_close ≈ ltp (wrong)
        mode = "overnight"
        ltp_set_clause = ""  # overnight: ltp is still live-ticking, must not be touched
    else:
        src_tag = "settlement"   # prior session's daily_book.ltp, when that batch is the last completed session
        ref_col = "ltp"
        ref_cond = "ltp IS NOT NULL AND ltp > 0"
        epsilon = 999999.0  # unconditional — transition all today's rows
        mode = "new-session"
        # New-session fallback (no settlement_map): both prev_close AND ltp must be
        # set to the SAME reference value together, matching the primary
        # (settlement_map-present) path's "both columns together" invariant —
        # otherwise today's stale/live ltp disagrees with the freshly-fixed prev_close.
        ltp_set_clause = ",\n                    ltp               = r.ref_close"

    # New-session mode with settlement_map: update rows using broker close_price directly.
    # This covers rows created between 00:30–07:59 IST (maintenance restart) where
    # the stored prev_close may be stale.
    if mode == "new-session" and settlement_map:
        try:
            updated = 0
            async with async_session() as session:
                for (account, symbol), close_price in settlement_map.items():
                    if not close_price or close_price <= 0:
                        continue
                    result = await session.execute(text("""
                        UPDATE daily_book d
                        SET prev_close        = :close_price,
                            prev_close_source = 'broker',
                            ltp               = :close_price,
                            prev_close_backup = COALESCE(d.prev_close_backup, d.prev_close)
                        WHERE d.date = :today
                          AND d.account = :account
                          AND d.symbol = :symbol
                          AND d.kind IN ('holdings', 'positions')
                    """), {"today": today, "account": account, "symbol": symbol,
                           "close_price": close_price})
                    updated += result.rowcount
                await session.commit()
                # Recompute day_pnl for rows where prev_close was 0 at snapshot time
                # (day_pnl written as NULL by _snap_holding_eod_vals / _snap_compute_day_pnl guard).
                result2 = await session.execute(text("""
                    UPDATE daily_book
                    SET day_pnl = (ltp - prev_close) * qty
                    WHERE date = :today
                      AND day_pnl IS NULL
                      AND prev_close IS NOT NULL AND prev_close > 0
                      AND ltp IS NOT NULL AND ltp > 0
                      AND kind IN ('holdings', 'positions')
                """), {"today": today})
                await session.commit()
                if result2.rowcount:
                    logger.info(
                        "[PREV-CLOSE-FIX] recomputed day_pnl for %d NULL rows (today=%s)",
                        result2.rowcount, today,
                    )
            logger.info(
                "[PREV-CLOSE-FIX] mode=%s settlement_map=%d entries updated=%d rows (today=%s)",
                mode, len(settlement_map), updated, today,
            )
            return updated
        except Exception as e:
            logger.warning("[PREV-CLOSE-FIX] settlement_map path failed: %s — falling back to daily_book", e)
            # Fall through to the standard daily_book-based path below

    src_expr = f"'{src_tag}'"
    sparams: dict = {}
    if src_tag == "settlement":  # same-session check: an older ltp batch is only a 'broker'-grade value
        from backend.api.helpers.session_bound import last_completed_session
        sparams = {"lcs_c": last_completed_session("MCX", now_ist),
                   "lcs_e": last_completed_session("NSE", now_ist)}
        src_expr = ("CASE WHEN r.ref_date >= (CASE WHEN d.exchange IN ('MCX', 'NCO') "
                    "THEN :lcs_c ELSE :lcs_e END) THEN 'settlement' ELSE 'broker' END")
    try:
        async with async_session() as session:
            result = await session.execute(text(f"""
                WITH prev_ref AS (
                    SELECT DISTINCT ON (kind, account, symbol)
                           kind, account, symbol, {ref_col} AS ref_close, date AS ref_date
                    FROM daily_book
                    WHERE date < :today
                      AND {ref_cond}
                      AND kind IN ('holdings', 'positions')
                    ORDER BY kind, account, symbol, date DESC
                )
                UPDATE daily_book d
                SET prev_close        = r.ref_close{ltp_set_clause},
                    prev_close_source = {src_expr},
                    prev_close_backup = COALESCE(d.prev_close_backup, d.prev_close)
                FROM prev_ref r
                WHERE d.kind = r.kind
                  AND d.account = r.account
                  AND d.symbol = r.symbol
                  AND d.date = :today
                  AND d.ltp IS NOT NULL AND d.ltp > 0
                  AND ABS(COALESCE(d.prev_close, 0) - d.ltp) < :epsilon
            """), {"today": today, "epsilon": epsilon, **sparams})
            await session.commit()
            updated = result.rowcount
        # Recompute day_pnl for rows where prev_close was 0 at snapshot time
        # (day_pnl written as NULL by _snap_holding_eod_vals / _snap_compute_day_pnl guard).
        try:
            async with async_session() as session2:
                result2 = await session2.execute(text("""
                    UPDATE daily_book
                    SET day_pnl = (ltp - prev_close) * qty
                    WHERE date = :today
                      AND day_pnl IS NULL
                      AND prev_close IS NOT NULL AND prev_close > 0
                      AND ltp IS NOT NULL AND ltp > 0
                      AND kind IN ('holdings', 'positions')
                """), {"today": today})
                await session2.commit()
            if result2.rowcount:
                logger.info(
                    "[PREV-CLOSE-FIX] recomputed day_pnl for %d NULL rows (today=%s)",
                    result2.rowcount, today,
                )
        except Exception as e2:
            logger.warning("[PREV-CLOSE-FIX] day_pnl recompute failed: %s", e2)
        logger.info(
            "[PREV-CLOSE-FIX] mode=%s updated=%d rows (today=%s)",
            mode, updated, today,
        )
        return updated
    except Exception as e:
        logger.warning("[PREV-CLOSE-FIX] failed: %s", e)
        return 0


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def _get_connections():
    """Thin wrapper so tests can patch this module-level name."""
    from backend.brokers.connections import Connections
    return Connections()


async def _prune_and_mark_positions(
    account: str, target_date: date, raw: dict, p_rows: list,
    market_open: bool, now_ist,
) -> None:
    """Prune stale position rows and write the confirmed-empty marker —
    the per-account post-upsert cleanup step of `snapshot_daily_book`.
    Split out of that function as a pure extract-refactor to keep its
    cyclomatic complexity under the project's D-grade CC gate.

    Prune positions rows no longer in the broker response (e.g. post-
    settlement cleanup). Only fires when the broker positions call
    succeeded (`raw["positions"]` is a list, not None). An empty list
    means all positions are closed — wipes all today's rows.

    Pruning is gated on `market_open=True`. The broker's own "day
    positions" bucket resets/clears an already-closed (qty=0) position
    some time after settlement, so a snapshot fetch firing hours late
    (a missed-window catch-up, a restart's startup snapshot, a
    SessionGuard recovery — all pass `market_open=False`) can come back
    "successfully" with a symbol set narrower than reality, not because
    the position is actually gone — live-confirmed to have silently and
    permanently deleted a real closed position's settlement row. A
    genuine live-hours fetch is always trusted as before; only the
    off-hours/late-catch-up case defers cleanup to the next real
    live-hours confirmation. Matches CLAUDE.md's "Staleness indicator
    freeze rule": a position lingering one extra day before being
    correctly pruned is safer than one irreversibly deleted on an
    untrustworthy snapshot.
    """
    if raw["positions"] is None:
        return
    _p_syms = {r["symbol"] for r in p_rows}
    if market_open and raw.get("positions_confirmed"):  # GAP-04: confirmed only
        _pruned = await _delete_orphan_positions(target_date, account, _p_syms)
        if _pruned:
            logger.info(
                "[SNAPSHOT] pruned %d stale position row(s) for %s %s",
                _pruned, account, target_date,
            )
        _prior_pruned = await _delete_prior_orphan_positions(account, _p_syms)
        if _prior_pruned:
            logger.info(
                "[SNAPSHOT] pruned %d stale position row(s) from prior snapshot for %s",
                _prior_pruned, account,
            )

    # Confirmed-empty marker — written AFTER the prune calls above (not
    # before) so it can never be swept by `_delete_orphan_positions`'s
    # same-day "wipe all" branch; it only needs to establish an anchor
    # for FUTURE prune runs (see `_write_confirmed_empty_marker` docstring
    # for the exact bug this closes). Gated on `positions_confirmed` —
    # the broker must have returned a real, well-shaped response (not an
    # ambiguous default) for today to count as a genuine "checked and
    # confirmed empty" day.
    if len(_p_syms) == 0 and raw.get("positions_confirmed"):
        await _write_confirmed_empty_marker(account, target_date, now_ist)


async def snapshot_daily_book(target_date: Optional[date] = None,
                              *, settled: bool = False, market_open: bool = True,
                              accounts: Optional[list[str]] = None) -> dict:
    """
    Capture every loaded account's holdings + positions + trades for
    target_date (defaults to today IST). Upserts into daily_book.

    ``accounts`` (2026-11-20, F12 follow-up — operator-triggered
    re-enable snapshot refresh during closed hours; see
    `backend/api/routes/brokers.py:_force_refresh_one_account_after_
    reenable`'s own docstring for the caller) scopes the capture to
    only the given account codes. Default `None` preserves the EXACT
    existing behavior (every loaded account, via `all_brokers()`) —
    every pre-existing caller (the EOD/settlement cron paths, the
    holiday-startup catch-up, `market_lifecycle_handlers`) passes no
    `accounts` kwarg at all and is completely unaffected. Filtering
    happens inside the per-broker loop below (comparing `broker.account`
    against the given set) rather than by changing `all_brokers()`
    itself, so this stays a pure additive narrowing with no risk to the
    unscoped path.

    ``settled=True`` flags the row payload's ``snapshot_extras.settled``
    field, which downstream readers (positions.py / holdings.py) use to
    prefer this row's `ltp` as the authoritative close_price. Set by
    ``market_lifecycle_handlers._handle_close_settled`` when the
    ``<exch>:close_settled`` event fires ~15 min after close and the
    broker has published its adjusted (weighted-avg-last-30-min) close.

    ``market_open=False`` forces EOD mode unconditionally, overriding the
    time-of-day check from `_is_exchange_open_at`. Used during holiday
    startups to ensure snapshots capture non-NULL ltp even if called during
    normal session hours (e.g. 09:15–15:30 IST on a holiday).

    Returns:
        {
            "accounts":       <list of account codes processed>,
            "holdings_rows":  <int>,
            "positions_rows": <int>,
            "trades_rows":    <int>,
            "errors":         <list of error strings>,
        }

    NOTE: trades are only available for today's date. Snapshots for a past
    date will produce holdings + positions rows but zero trades rows.
    """

    now_ist = timestamp_indian()
    if target_date is None:
        # Session-boundary-aware default (2026-10-20 fix) — NOT bare
        # now_ist.date(). A close/close_settled-triggered snapshot can
        # land just after midnight IST (MCX close 23:30 + settled offset
        # can cross into the next calendar day); session_date_of() shifts
        # back 8h so that write is still attributed to the trading
        # SESSION that was closing, matching the same EOD row the earlier
        # same-session 23:4x-ish write already created — never a
        # brand-new row dated "tomorrow" before tomorrow's session has
        # even opened. Mirrors _SESSION_ANCHOR_CUTOFF_TS_SQL's 08:00 IST
        # boundary convention (positions.py) applied here in Python.
        # Callers that pass an explicit target_date are untouched.
        from backend.api.algo.expiry_freeze import session_date_of
        target_date = session_date_of(now_ist)

    # `_loaded_accounts_list` ("is anything loaded at all") is deliberately
    # a distinct name from the `accounts` kwarg ("which subset to actually
    # capture") — reusing `accounts` here would shadow that kwarg.
    connections = _get_connections()
    _loaded_accounts_list = list(connections.conn.keys())
    if not _loaded_accounts_list:
        # Cutover branch — Connections is empty when conn_service owns
        # sessions; pull the canonical account list from there.
        from backend.brokers.client import is_cutover_on
        if is_cutover_on():
            from backend.brokers.client.remote_broker import list_remote_accounts
            _loaded_accounts_list = [r["account"] for r in list_remote_accounts() if r.get("account")]
    if not _loaded_accounts_list:
        logger.warning("Snapshot: no loaded broker accounts — nothing to capture")
        return {"accounts": [], "holdings_rows": 0, "positions_rows": 0,
                "trades_rows": 0, "errors": ["No loaded broker accounts"]}

    # `accounts` (the new kwarg) narrows which of the loaded accounts are
    # actually captured below. A requested account that isn't currently
    # loaded at all is simply not in `all_brokers()`'s output, so it's
    # silently a no-op for that account rather than an error — matches
    # this function's existing fail-soft convention (see the per-broker
    # try/except below).
    _scope = set(accounts) if accounts is not None else None

    loop = asyncio.get_running_loop()
    totals = {"holdings_rows": 0, "positions_rows": 0, "trades_rows": 0,
              "funds_rows": 0}
    errors: list[str] = []
    processed: list[str] = []
    # Accounts for which this call actually wrote ≥1 real daily_book row
    # (holdings/positions/trades/funds) — distinct from `processed`, which
    # also includes an account that ran cleanly but had nothing written
    # (the `_snap_all_filtered` skip-write-guard branch). Feeds the
    # book_changed broadcast below: a call that wrote nothing must never
    # fan out a "the book changed" event.
    accounts_written: list[str] = []

    from backend.brokers.registry import all_brokers
    for broker in all_brokers():
        account = broker.account
        if _scope is not None and account not in _scope:
            continue
        try:
            raw = await loop.run_in_executor(
                _local_executor, _fetch_account_data, broker, account, target_date
            )

            errors.extend(raw.get("fetch_errors") or [])  # GAP-03
            h_rows = _holdings_rows(account,  target_date, raw["holdings"],       now_ist, settled=settled, market_open=market_open)
            p_rows = _positions_rows(account, target_date, raw["positions"] or [], now_ist, settled=settled, market_open=market_open)
            t_rows = _trades_rows(account,    target_date, raw["trades"])
            f_rows = _funds_rows(account,     target_date, raw["funds"])
            from backend.api.algo.daily_snapshot_alerts import alert_zero_row_snapshot
            await alert_zero_row_snapshot(account, target_date, raw, p_rows, market_open)

            if _snap_all_filtered(account, target_date, raw, h_rows, p_rows):
                processed.append(account)
                continue

            _n_h, _n_p = await _upsert_rows(h_rows), await _upsert_rows(p_rows)
            _n_t, _n_f = await _upsert_rows(t_rows), await _upsert_rows(f_rows)
            totals["holdings_rows"]  += _n_h
            totals["positions_rows"] += _n_p
            totals["trades_rows"]    += _n_t
            totals["funds_rows"]     += _n_f
            if (_n_h + _n_p + _n_t + _n_f) > 0:
                accounts_written.append(account)

            await _prune_and_mark_positions(
                account, target_date, raw, p_rows, market_open, now_ist,
            )

            processed.append(account)

            logger.info(
                f"Snapshot [{account}] date={target_date} "
                f"holdings={len(h_rows)} positions={len(p_rows)} "
                f"trades={len(t_rows)} funds={len(f_rows)}"
            )
        except Exception as e:
            msg = f"Snapshot [{account}] failed: {e}"
            logger.error(msg)
            errors.append(msg)

    if accounts_written:
        _snap_broadcast_book_changed(accounts_written)

    return {
        "accounts":       processed,
        "holdings_rows":  totals["holdings_rows"],
        "positions_rows": totals["positions_rows"],
        "trades_rows":    totals["trades_rows"],
        "funds_rows":     totals["funds_rows"],
        "errors":         errors,
    }


# ---------------------------------------------------------------------------
# Expiry-devolvement delayed backfill (2026-11-28 live incident)
#
# Confirmed live gap: the main EOD close-snapshot (`_positions_rows` via
# `snapshot_daily_book`) does ONE point-in-time broker fetch when it fires
# (~MCX close + 15 min). On 2026-11-27, two accounts (ZG0790, ZJ6294) each
# held an ITM MCX GOLD/GOLDM option through its own expiry — the option
# physically devolved into a short future at the broker, but Kite's own
# backend had not finished processing the devolvement by the time the EOD
# snapshot ran. The resulting daily_book batch for both accounts therefore
# contains ZERO rows for the new future symbol, even though a live fetch
# minutes later confirmed the position genuinely exists. No later snapshot
# runs before the next trading session, so that future's Day P&L baseline
# would otherwise stay missing for the ENTIRE next session (a
# `baseline_stale` case — see `pnl_math.py`'s baseline-gap substitution,
# which makes this safe-but-imprecise rather than silently wrong, but a
# real baseline is strictly better).
#
# `run_expiry_devolve_backfill()` is a delayed (~30 min after MCX close,
# scheduled from `background.py:_ds_tick_expiry_devolve_backfill`)
# re-check: for every account that held an MCX option expiring TODAY per
# the already-persisted EOD batch (zero broker calls when nothing
# expired), it re-fetches LIVE positions and backfills any daily_book row
# genuinely missing for a symbol the broker now reports holding — using
# the SAME row-building/upsert machinery (`_fetch_account_data` /
# `_positions_rows` / `_upsert_rows`) the main snapshot itself uses, so a
# backfilled row is computed identically to one written on time.
#
# Candidate-account detection deliberately does NOT restrict to the
# ITM/NTM moneyness ExpiryEngine's own netting would flag `needs_close` —
# netting is OUR decision about whether to proactively close a position,
# it has no bearing on what the exchange does with a leg at physical
# settlement. Every MCX option expiring today is a candidate; an OTM one
# simply never has a devolved future to find, so its account's re-check
# is a correct, cheap no-op.
# ---------------------------------------------------------------------------

async def _edb_query_mcx_positions_rows(target_date: date) -> "list[tuple[str, str, int]]":
    """Return (account, symbol, qty) for every daily_book kind='positions'
    MCX row already captured for `target_date` by the main EOD snapshot.

    Pure DB read — zero broker calls. This is what lets the backfill
    pass skip entirely (no `all_brokers()` fetch at all) on the vast
    majority of days where nothing expired on MCX.
    """
    from sqlalchemy import select
    from backend.api.models import DailyBook

    async with async_session() as session:
        result = await session.execute(
            select(DailyBook.account, DailyBook.symbol, DailyBook.qty).where(
                DailyBook.date == target_date,
                DailyBook.kind == "positions",
                DailyBook.exchange == "MCX",
            )
        )
        return [(r[0], r[1], int(r[2] or 0)) for r in result.all()]


async def _edb_existing_symbols_for_account(target_date: date, account: str) -> set:
    """Every symbol genuinely VISIBLE to a reader in today's daily_book
    positions batch for one account — byte-for-byte matching the two
    criteria `positions.py`'s own closed-hours `_positions_snapshot()`
    query actually applies (confirmed by reading that query directly,
    not inferred):

      1. Batch membership — the row's own `captured_at` equals this
         account's latest VALID batch stamp (`MAX(captured_at)` among
         rows with `ltp IS NOT NULL AND ltp > 0` — the identical value
         `_edb_existing_captured_at_for_account()` computes, and the
         identical filter `positions.py`'s own `latest_batch` CTE uses
         to pick that one stamp per account:
         `WHERE kind='positions' AND ltp IS NOT NULL AND ltp > 0`).
      2. The reader's own per-row delivery filter, applied to every row
         joined via that batch stamp:
         `(db.ltp IS NULL OR db.ltp > 0)` — see `positions.py`'s
         `_positions_snapshot()`, the WHERE clause immediately after the
         `latest_batch`/`prev_batch` joins. A NULL-ltp row inside the
         current batch IS delivered (shown with no ltp value); a
         ZERO-ltp row inside the same batch is NOT delivered (silently
         dropped from `raw_rows`) — this asymmetry is deliberate,
         three-layer defense against MCX settlement writes stomping a
         good EOD value with a stray zero (commit `ab8ecfa5`, 2026-08-29:
         "writer neutralises ltp_val=None (not skip — row needed for
         batch join); reader CTE+WHERE filter `(ltp IS NULL OR ltp > 0)`
         excludes zero rows from snapshot delivery").

    The backfill gap-check compares a fresh live fetch against this set
    — only a symbol absent here is genuinely missing (invisible to every
    reader), matching what the gap-detector needs: a symbol the reader
    does not and will not show.

    Round 4 audit fix (2026-11-28), follow-up to the identical fix just
    applied to the sibling `_edb_existing_captured_at_for_account` in
    this same incident. Two prior, REJECTED shapes for this query, both
    found wrong during review before shipping — kept here so a future
    change does not reintroduce either:

      - A naive PER-ROW `ltp IS NOT NULL AND ltp > 0` filter (no batch
        membership at all) is too strict in the opposite direction from
        what it was meant to fix: `_positions_rows()` computes
        `mid_session` PER ROW from that row's OWN exchange
        (`_exchange_clock.is_exchange_open(exchange)`), while
        `run_expiry_devolve_backfill()`'s caller (`snapshot_daily_book()`)
        writes an account's FULL raw positions list — every exchange it
        holds — in ONE `_upsert_rows()` call stamped with a SINGLE
        shared `captured_at`. A mixed-exchange account can therefore
        have one exchange's row null-out (still mid-session for THAT
        exchange) while another exchange's row in the exact SAME batch
        is valid — e.g. the 2026-11-26 `market_lifecycle.py` DST
        incident in CLAUDE.md, where MCX stayed open 24 minutes past the
        stale 23:30 boundary while NSE had long closed. A pure per-row
        filter would wrongly flag that genuinely-visible NULL-ltp
        sibling row as "missing", firing a needless backfill write and
        the action-required "backfilled a daily_book gap" ERROR-level
        alert on an ordinary night.
      - A pure BATCH-LEVEL filter (batch membership alone, no per-row
        ltp check at all) is too loose: it would also count a ZERO-ltp
        row sharing the batch stamp as "existing", even though the
        reader's own `(ltp IS NULL OR ltp > 0)` filter actually drops
        that row from delivery — such a row genuinely IS invisible, so
        treating it as "existing" would silently leave a real,
        confirmed-bad `ltp=0` row un-backfilled forever.

    Combining both criteria is what actually matches delivery: a symbol
    is "existing" iff its row shares the account's latest-valid-batch
    stamp AND its own ltp is either NULL or a real positive value. A
    later, separate batch's null-ltp-only row (the original incident
    symptom — a devolved future with ONLY a null-ltp row, stamped AFTER
    the account's last valid batch) fails criterion 1 regardless of its
    own ltp, and is still correctly flagged missing. When no valid batch
    exists at all (`max_at` is `NULL`), criterion 1 matches nothing —
    every live row then reads as "missing", but the caller's existing
    `None`-captured_at guard already skips the write entirely in that
    case (see `_edb_existing_captured_at_for_account`'s own docstring),
    so this degrades safely rather than firing a spurious backfill.

    This helper's SOLE caller/purpose is the gap-detection comparison
    above (`missing_rows = [r for r in p_rows if r["symbol"] not in
    existing]` in `run_expiry_devolve_backfill()`) — a different,
    candidacy-style question ("did this account hold an expiring option
    today at all?") is answered separately by
    `_edb_query_mcx_positions_rows()` / `_edb_mcx_expiring_accounts()`,
    which deliberately do NOT filter on ltp or batch membership, since a
    null-ltp row still proves the account held the position. This helper
    must never be reused for that candidacy purpose.
    """
    from sqlalchemy import func, or_, select
    from backend.api.models import DailyBook

    async with async_session() as session:
        max_valid_captured_at = (
            select(func.max(DailyBook.captured_at))
            .where(
                DailyBook.date == target_date,
                DailyBook.account == account,
                DailyBook.kind == "positions",
                DailyBook.ltp.isnot(None),
                DailyBook.ltp > 0,
            )
            .scalar_subquery()
        )
        result = await session.execute(
            select(DailyBook.symbol).where(
                DailyBook.date == target_date,
                DailyBook.account == account,
                DailyBook.kind == "positions",
                DailyBook.captured_at == max_valid_captured_at,
                or_(DailyBook.ltp.is_(None), DailyBook.ltp > 0),
            )
        )
        return {r[0] for r in result.all()}


async def _edb_existing_captured_at_for_account(
    target_date: date, account: str,
) -> "datetime | None":
    """Return the already-persisted EOD batch's own `captured_at` for
    (target_date, account, kind='positions') — the stamp a backfilled
    row must reuse instead of a fresh `now()` (see `_upsert_rows`'s own
    docstring for the full incident this closes).

    `MAX(captured_at)` rather than an arbitrary row's value: the main
    EOD write stamps every row in one `_upsert_rows()` call with a
    SINGLE shared timestamp, and a later `close_settled` re-write
    (`_upsert_rows` is called again, same symbols, `ON CONFLICT ...
    captured_at = EXCLUDED.captured_at`) advances every re-touched row to
    that later shared stamp too — so by the time this backfill tick runs
    (~30 min after MCX close, after both the `close` and `close_settled`
    writes have landed), every existing row for this account+date+kind
    should already share one common `captured_at`. `MAX` is the
    defensive choice in case of any skew, so the backfill always joins
    the MOST RECENT of that account's own already-written rows rather
    than an older, stale one.

    Returns `None` when no row exists yet — should not normally happen,
    since the caller only reaches this for a candidate account, which is
    itself derived from an existing MCX positions row for `target_date`
    (see `_edb_mcx_expiring_accounts`) — but the caller must treat `None`
    as "do not write" rather than silently falling back to `_upsert_rows`'s
    own `now()` default.

    `ltp IS NOT NULL AND ltp > 0` filter (Round 3 audit fix, 2026-11-28):
    without this, a day whose NEWEST `daily_book` positions batch for this
    account happens to be a mid-session null-out batch (e.g. a stray/late
    EOD write that correctly nulled `ltp`/`day_pnl` because the market was
    still detected open — see the 2026-11-26 `market_lifecycle.py` DST
    incident in CLAUDE.md) would have this helper return THAT null batch's
    `captured_at`. The backfilled row would then be stamped with that same
    timestamp, promoting the whole null batch to "latest" in the eyes of
    `positions.py`'s `latest_batch` CTE and `_BASELINE_PNL_CTE_SQL` — both
    of which already restrict their own "latest batch" selection to
    `ltp IS NOT NULL AND ltp > 0` rows. This filter makes this helper agree
    with what those readers will actually select, closing that mismatch.
    As a consequence, `None` is now also reachable when every positions
    row for this account+date is null/zero-ltp (no valid batch to join) —
    the caller already treats `None` as "do not write" and logs a visible
    WARNING, so this degrades safely rather than silently.
    """
    from sqlalchemy import func, select
    from backend.api.models import DailyBook

    async with async_session() as session:
        result = await session.execute(
            select(func.max(DailyBook.captured_at)).where(
                DailyBook.date == target_date,
                DailyBook.account == account,
                DailyBook.kind == "positions",
                DailyBook.ltp.isnot(None),
                DailyBook.ltp > 0,
            )
        )
        return result.scalar()


def _edb_mcx_expiring_accounts(
    rows: "list[tuple[str, str, int]]", target_date: date,
) -> "dict[str, list[str]]":
    """Pure function — given (account, symbol, qty) rows already captured
    for MCX positions today, return {account: [symbol, ...]} for every
    row whose OWN tradingsymbol parses as an MCX option (CE/PE) expiring
    exactly `target_date`.

    Reuses `ExpiryEngine`'s own row parser (`expiry._opt_from_row`,
    itself built on `derivatives.parse_tradingsymbol` via
    `grammar._parsed_or_none`) rather than re-deriving option/expiry
    parsing — the identical SSOT `expiry.classify_from_context()` uses
    for the `expiry-mcx-risk-alert` condition resolver. A flat (qty==0)
    row, or one that doesn't parse as a CE/PE option, is excluded —
    matching `_opt_from_row`'s own contract.
    """
    from backend.api.algo.expiry import _opt_from_row
    from backend.api.algo.grammar import _real_expiry_date_for_symbol

    out: "dict[str, list[str]]" = {}
    for account, symbol, qty in rows:
        if not account or not symbol or qty == 0:
            continue
        opt = _opt_from_row({
            "tradingsymbol": symbol,
            "exchange": "MCX",
            "quantity": qty,
            "account": account,
            "product": "NRML",
        })
        # #115: real listed expiry first; the parser's date is a guess
        # (GOLD Dec 2026: real 31 Dec, guess 25 Dec) kept for a cache miss.
        if opt is None or (_real_expiry_date_for_symbol(symbol) or opt.expiry) != target_date:
            continue
        out.setdefault(account, []).append(symbol)
    return out


async def run_expiry_devolve_backfill(target_date: "date | None" = None) -> dict:
    """Delayed (~30 min after MCX close) re-check for a daily_book gap
    caused by post-expiry MCX option devolvement landing at the broker
    AFTER the main EOD snapshot already ran. See the module comment
    above this function for the live incident this exists to catch.

    Idempotent and safe to call even when devolvement was already
    captured correctly by the main snapshot — finds nothing to backfill
    and is a no-op (confirmed by the `existing` symbol-set diff per
    account, independent of — and in addition to — the restart-safety
    one-shot-per-day marker the caller in `background.py` applies before
    invoking this function at all).

    Makes ZERO broker calls when no account has an MCX option expiring
    `target_date` in its already-persisted daily_book batch (the common
    case on any ordinary trading day) — the candidate-account query is a
    plain DB read, and the broker loop below never runs when there are
    no candidates.

    Returns a summary dict:
        {
            "target_date":         <date>,
            "accounts_checked":    [<account>, ...],
            "accounts_backfilled": [<account>, ...],
            "symbols_backfilled":  {<account>: [<symbol>, ...]},
        }
    """
    now_ist = timestamp_indian()
    if target_date is None:
        # Same session-boundary convention `snapshot_daily_book()` itself
        # uses — this task fires well after MCX close, which can cross
        # IST midnight, so the resolved date must still land on the
        # SAME trading session the main EOD snapshot wrote, never a
        # brand-new "tomorrow" date.
        from backend.api.algo.expiry_freeze import session_date_of
        target_date = session_date_of(now_ist)

    result: dict = {
        "target_date": target_date,
        "accounts_checked": [],
        "accounts_backfilled": [],
        "symbols_backfilled": {},
    }

    mcx_rows = await _edb_query_mcx_positions_rows(target_date)
    candidate_accounts = _edb_mcx_expiring_accounts(mcx_rows, target_date)
    if not candidate_accounts:
        logger.debug(
            f"[EXPIRY-DEVOLVE-BACKFILL] no MCX option expiring {target_date} found "
            f"in today's daily_book — skipping, no broker call made"
        )
        return result

    from backend.brokers.registry import all_brokers

    loop = asyncio.get_running_loop()
    for broker in all_brokers():
        account = broker.account
        if account not in candidate_accounts:
            continue
        result["accounts_checked"].append(account)
        try:
            existing = await _edb_existing_symbols_for_account(target_date, account)
            raw = await loop.run_in_executor(
                _local_executor, _fetch_account_data, broker, account, target_date,
            )
            p_rows = _positions_rows(
                account, target_date, raw["positions"] or [], now_ist,
                settled=False, market_open=False,
            )
            missing_rows = [r for r in p_rows if r["symbol"] not in existing]
        except Exception as e:
            logger.warning(f"[EXPIRY-DEVOLVE-BACKFILL] [{account}] check failed: {e}")
            continue
        if not missing_rows:
            continue
        try:
            # Reuse the already-persisted EOD batch's own captured_at —
            # NEVER let this write pick up `_upsert_rows`'s own `now()`
            # default, which would make the backfilled row a later,
            # exclusive "latest batch" that masks every other correctly-
            # captured row for this account (see `_upsert_rows`'s own
            # docstring for the full rationale).
            existing_captured_at = await _edb_existing_captured_at_for_account(
                target_date, account,
            )
            if existing_captured_at is None:
                logger.warning(
                    f"[EXPIRY-DEVOLVE-BACKFILL] [{account}] no existing EOD "
                    f"batch captured_at found for {target_date} — skipping "
                    f"backfill write rather than risk corrupting the "
                    f"account's latest-batch anchor with a fresh now() stamp"
                )
                continue
            n = await _upsert_rows(missing_rows, captured_at=existing_captured_at)
        except Exception as e:
            logger.warning(f"[EXPIRY-DEVOLVE-BACKFILL] [{account}] backfill write failed: {e}")
            continue
        if n:
            result["accounts_backfilled"].append(account)
            result["symbols_backfilled"][account] = [r["symbol"] for r in missing_rows]

    if result["accounts_backfilled"]:
        _snap_broadcast_book_changed(result["accounts_backfilled"])
        # ERROR level (not WARNING) so this reaches ERROR_AGENT's existing
        # catch-all (`tags_for()` tags every ERROR-level record "error",
        # matching `conditions: {"log": {"tag": "error", "min_level":
        # "ERROR"}}` — see docs/reference/alerts.md "Alert evaluation" / event_agents.py)
        # with no new seeded agent or SEED_VERSION bump required. This is
        # action-required: the operator should verify the backfilled
        # Day P&L baseline for these symbols looks right.
        logger.error(
            f"[EXPIRY-DEVOLVE-BACKFILL] backfilled a daily_book gap found AFTER the "
            f"main EOD snapshot for {target_date} — likely post-expiry MCX "
            f"devolvement landing late at the broker. "
            f"accounts={result['accounts_backfilled']} "
            f"symbols={result['symbols_backfilled']} — verify the backfilled Day "
            f"P&L baseline for these symbols looks right."
        )
    else:
        logger.info(
            f"[EXPIRY-DEVOLVE-BACKFILL] checked {len(result['accounts_checked'])} "
            f"account(s) with an MCX option expiring {target_date} — no gap found"
        )
    return result


# ---------------------------------------------------------------------------
# Sparkline snapshot — per-symbol closing-bar series for closed-hours reads
# ---------------------------------------------------------------------------


async def snapshot_sparkline(*, settled: bool = False,
                             target_date: Optional[date] = None) -> dict:
    """Persist the last-N-day close-bar series for the sparkline universe
    into ``daily_book`` with ``kind='sparkline'``, one row per (account,
    symbol) using ``account='__firm__'`` as the market-wide sentinel.

    Payload is a JSON blob ``{"points": [{"t": "YYYY-MM-DD", "ltp": <float>},
    ...], "settled": <bool>, "captured_at": <iso>}``. Ordered oldest → newest.

    Trigger points:
      • ``<exch>:close`` → first-cut sparkline captured (settled=False).
      • ``<exch>:close_settled`` → final closing bar appended (settled=True).

    Frontend cell renderer reads this row when ``is_animating === false``
    (post-close, no live ticks) and draws the sparkline from `points`
    without touching the live SSE stream.

    Universe: read from ``watchlists`` + ``holdings`` + ``positions``
    tables via ``_sparkline_universe_symbols`` — matches the operator
    book (watched + owned) rather than the market-wide mover list.
    Cap 500 symbols so a single UPSERT stays under a few MB.
    """
    now_ist = timestamp_indian()
    # Session date, not calendar date (GAP-21): MCX close_settled fires at 00:10 in winter.
    from backend.api.algo.expiry_freeze import session_date_of
    target_date = target_date or session_date_of(now_ist)

    try:
        universe = await _sparkline_universe_symbols(cap=500)
    except Exception as e:
        logger.warning(f"snapshot_sparkline: universe fetch failed: {e}")
        return {"symbols": 0, "errors": [str(e)]}

    if not universe:
        return {"symbols": 0, "errors": []}

    # ── Resolve virtual MCX/CDS bare roots to front-month contracts ──────────
    # ohlcv_store keys data to the actual contract (e.g. CRUDEOIL26JULFUT),
    # not the virtual root (CRUDEOIL). Without this step symbols like
    # CRUDEOIL from old position snapshots return bars=None → skipped silently.
    try:
        from backend.api.algo.symbol_resolver import resolve_virtual_roots
        universe = await resolve_virtual_roots(universe)
    except Exception as e:
        logger.warning(f"snapshot_sparkline: virtual-root resolution failed: {e}")

    # Read close-bar series from ohlcv_store for each symbol (5-day tail).
    # DB reads are cheap and fire concurrently. Broker fallback is gated
    # by a semaphore (cap=3) so we don't hammer the broker on a cold cache.
    from backend.api.persistence import ohlcv_store as _oh
    _broker_sem = asyncio.Semaphore(3)
    from_d = target_date - timedelta(days=10)

    async def _fetch_bars(sym: str, exch: str) -> tuple[str, str, list]:
        try:
            bars = await _oh.get_or_fetch_daily(
                sym, exch,
                from_d=from_d,
                to_d=target_date,
                db_only=True,
            )
            if not bars:
                # DB miss — fetch from broker (persists result back to DB
                # so the next run hits the DB path).
                async with _broker_sem:
                    bars = await _oh.get_or_fetch_daily(
                        sym, exch,
                        from_d=from_d,
                        to_d=target_date,
                        db_only=False,
                    )
        except Exception:
            bars = None
        return sym, exch, bars or []

    results = await asyncio.gather(*[_fetch_bars(sym, exch) for (sym, exch) in universe])

    rows: list[dict] = []
    for sym, exch, bars in results:
        points = _snap_bars_to_points(bars)
        if not points:
            continue
        rows.append({
            "date":         target_date,
            "account":      "__firm__",
            "segment":      kite_seg_from_exchange(exch),
            "kind":         "sparkline",
            "symbol":       sym,
            "exchange":     exch,
            "qty":          0,
            "lots":         0,
            "lot_size":     1,
            "avg_cost":     None,
            "ltp":          points[-1]["ltp"] if points else None,
            "day_pnl":      None,
            "total_pnl":    None,
            "previous_close": None,
            "payload_json": json.dumps({
                "points":      points,
                "settled":     bool(settled),
                "captured_at": now_ist.isoformat(),
            }, default=str),
        })

    if not rows:
        return {"symbols": 0, "errors": []}

    written = await _upsert_rows(rows)
    return {"symbols": written, "errors": []}


async def _sparkline_universe_symbols(cap: int = 500) -> list[tuple[str, str]]:
    """Return de-duplicated list of (tradingsymbol, exchange) for the
    sparkline snapshot. Reads from watchlists + open holdings + open
    positions so the persisted sparkline covers the operator book.

    Cheap query — one round-trip per source table with SELECT DISTINCT.
    """
    from sqlalchemy import select as sql_select, distinct
    seen: set[tuple[str, str]] = set()

    try:
        from backend.api.models import WatchlistItem
        async with async_session() as s:
            rows = (await s.execute(
                sql_select(
                    WatchlistItem.tradingsymbol,
                    WatchlistItem.exchange,
                ).where(WatchlistItem.tradingsymbol.isnot(None))
                .distinct()
            )).all()
            for (sym, exch) in rows:
                if sym:
                    seen.add((str(sym).upper(), (str(exch).upper() if exch else "NSE")))
    except Exception:
        pass

    # Holdings + positions — join through daily_book most-recent-row lookup
    # so we don't require live broker.
    try:
        async with async_session() as s:
            rows = (await s.execute(text("""
                SELECT DISTINCT symbol, exchange
                FROM daily_book
                WHERE kind IN ('positions', 'holdings')
                  AND date = (SELECT MAX(date) FROM daily_book WHERE kind IN ('positions','holdings'))
            """))).all()
            for (sym, exch) in rows:
                if sym and exch:
                    seen.add((str(sym).upper(), str(exch).upper()))
    except Exception:
        pass

    extra: set = set()
    try:                                   # #141: the close set (winners/losers, roots)
        from backend.api.persistence import price_snapshot_store
        extra = set(await price_snapshot_store.recent_symbols()) - seen
    except Exception as e:
        logger.warning(f"sparkline universe: stored close set unreadable: {e}")

    # book and watchlist first: the cap never drops a held symbol for a close-set one
    out = (sorted(seen) + sorted(extra))[:cap]
    return out
