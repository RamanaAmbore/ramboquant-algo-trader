"""Positions endpoint — returns per-account rows and summary."""

import re
from backend.api.routes.positions_symbol_utils import _option_type
import pandas as pd
from functools import partial as functools_partial
import polars as pl
from litestar import Controller, Request, get
from litestar.exceptions import HTTPException
from backend.api.helpers.http_errors import internal_http_error
from typing import Optional

from backend.api.algo.pnl_math import (
    apply_day_change_backstop,
    decomposed_intraday_pnl,
    naive_day_pnl,
    recompute_row_percentages,
)
from backend.api.rbac import cap_guard
from backend.api.cache import get_or_fetch, invalidate
from backend.api.helpers.ltp_patch import apply_ltp_patch, positions_policy
from backend.api.helpers.price_resolver import resolve_current_price
from backend.api.helpers.settlement_peer import (
    apply_to_frame, bound_snapshot_rows, use_last_session_price,
)
from backend.api.helpers.snapshot_gate import (
    _any_segment_open, closed_hours_or_broker, is_exchange_closed_now,
    latest_snapshot_ltp_map,
)
from backend.api.routes.positions_helpers import (
    _is_broker_outage,
    apply_scope_and_mask,
    build_row_from_snapshot_raw,
    build_summary_from_rows,
    build_symbol_summary_from_rows,
    merge_paper_into_live,
)
from backend.api.schemas import (
    PositionsResponse, PositionRow, PositionsSummaryRow, PositionsSymbolSummaryRow,
)
from backend.brokers import broker_apis
from backend.shared.helpers.date_time_utils import timestamp_display
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# `PositionsResponse.theoretical_daily_loss` (the portfolio-wide aggregate)
# is NO LONGER populated from this route — 2026-12-01 redesign. The old
# wrapper `_live_theoretical_daily_loss()` read `agent_engine.
# get_live_theoretical_daily_loss()`, an in-process cache published once
# per LIVE background tick (`agent_engine._publish_live_theo_daily_loss`,
# called from `run_cycle`). That cache is process-memory-only with no DB
# persistence, so a backend restart — or simply no sim/replay driver ever
# having run this session on dev — left it permanently `None`, and it
# could never populate at all during the closed overnight/weekend window
# (no live tick is possible with no broker connection). Every OTHER
# NavStrip value is computed fresh per request from durable `daily_book`
# data and has no such restart-fragility; this field was the one
# exception.
#
# Replaced by a NEW per-ROW field, `PositionRow.model_day_pnl` (see
# schemas.py for its full semantics), computed fresh on EVERY request by
# `_enrich_model_day_pnl()` below from durable `daily_book`/
# `ohlcv_daily` data only — the same restart-proof, closed-hours-correct
# pattern the derivatives Payoff chart's own theoretical reprice already
# uses. The frontend sums the per-row values itself.
#
# `agent_engine.py`'s own `_LIVE_THEO_DAILY_LOSS_CACHE` /
# `_publish_live_theo_daily_loss()` / `get_live_theoretical_daily_loss()`
# are a SEPARATE, already-shipped, already-tested feature
# (`loss-positions-total`'s leaf 3 — a real-money loss-GUARD, not a
# display value) and are intentionally left completely untouched by this
# change; this route no longer calls them, but they are still called from
# `agent_engine.run_cycle()` for the guard's own purposes.
#
# The schema field `PositionsResponse.theoretical_daily_loss` itself is
# KEPT (not removed) — `positions_helpers.py:_apply_trader_scope()` still
# references it (nulls it for trader-scoped responses) and removing the
# field would break that unrelated, already-correct masking logic. Every
# `PositionsResponse(...)` construction below simply stops passing it, so
# it now always defaults to `None` (its own schema default) — a safe,
# additive, backward-compatible wire-shape change (see
# `test_positions_theoretical_daily_loss_field.py::TestSchemaNullSafety`).
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Lot-waterfall auto-pairing
# ---------------------------------------------------------------------------

# Matches the expiry/strike/type block at the end of a trading symbol.
# Two alternatives (applied left-to-right):
#   1. Month-code expiry: 24AUG + optional suffix → BANKNIFTY24AUGFUT, CRUDEOIL24AUGFUT
#   2. Numeric strike + type suffix → NIFTY24800CE
_EXPIRY_RE = re.compile(
    r'\d{2}[A-Z]{3,}\d*(CE|PE|FUT|OPT|BE|BEF)?$'
    r'|\d+(CE|PE|FUT|OPT|BE|BEF)$',
    re.IGNORECASE,
)


def _root_symbol(tradingsymbol: str) -> str:
    """Strip expiry / strike / type suffixes to get the underlying root name.

    Examples:
        NIFTY24800CE    → NIFTY
        BANKNIFTY24AUGFUT → BANKNIFTY
        CRUDEOIL24AUGFUT  → CRUDEOIL
        GOLDM24AUGFUT     → GOLDM
        INFY              → INFY
    """
    s = tradingsymbol.upper()
    # Step 1 — strip month-code expiry blocks (BANKNIFTY24AUGFUT → BANKNIFTY)
    #           and numeric-strike+type blocks (NIFTY24800CE → NIFTY).
    s = _EXPIRY_RE.sub('', s)
    # Step 2 — mop up any remaining trailing digits.
    s = re.sub(r'\d+$', '', s)
    return s or tradingsymbol.upper()


def _auto_pair_positions(rows: "list[PositionRow]") -> "list[PositionRow]":
    """Lot-waterfall auto-pairing.

    Groups rows by (account, root_symbol, option_type). The option_type
    dimension (CE / PE / None for futures-equity) is required so that a CE
    leg can never be waterfall-matched against a PE leg of the same
    root/account just because they happen to have opposite sign and equal
    magnitude — CE and PE are economically unrelated instruments and must
    never be treated as a "pair". Within each group, waterfall-matches
    longs vs shorts by quantity (largest first).

    Pair labels ("P1", "P2", ...) are GLOBALLY sequential across every
    group, not reset to "P1" at the start of each one (operator, 2026-10-17:
    "every group in legs and positions has p1... each group should have a
    different value"). Groups are visited in a DETERMINISTIC sort order
    (account, root, option_type) — not raw dict/insertion order, which
    depends on whatever order the broker API happened to return rows in —
    so the same position book always produces the same global numbering
    regardless of API response ordering. Unmatched remainder → is_orphan=True.

    paired_qty = lots matched into the pair
    orphan_qty = abs(quantity) - paired_qty (unmatched lots on this row)
    """
    import msgspec as _msc

    if not rows:
        return rows

    # Group rows by (account, root_symbol, option_type). We work on indices
    # so we can accumulate replacements without mutating the original list.
    from collections import defaultdict
    groups: dict[tuple[str, str, "str | None"], list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        key = (r.account, _root_symbol(r.tradingsymbol), _option_type(r.tradingsymbol))
        groups[key].append(i)

    # Build the result list pre-populated with the originals; we will
    # replace individual entries as we go.
    result: list[PositionRow] = list(rows)

    # Global pair counter — shared across every group so labels never
    # restart at "P1" for a second root/option-type bucket. Groups are
    # sorted by key (option_type's `None` coerced to '' — a bare string
    # compare, since None < str comparisons raise in Python 3) so the
    # numbering is reproducible regardless of row arrival order.
    pair_n = 1
    for (_account, _root, _opt_type), indices in sorted(
        groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or "")
    ):
        # Partition into longs, shorts, and flat (quantity == 0).
        longs: list[tuple[int, int]] = []   # (original_index, abs_qty)
        shorts: list[tuple[int, int]] = []
        for i in indices:
            q = rows[i].quantity
            if q > 0:
                longs.append((i, q))
            elif q < 0:
                shorts.append((i, abs(q)))
            # q == 0: no action — defaults (is_orphan=False, pair_group_key=None,
            # paired_qty=0, orphan_qty=0) are already correct.

        # Sort each side largest-first.
        longs.sort(key=lambda t: t[1], reverse=True)
        shorts.sort(key=lambda t: t[1], reverse=True)

        # Waterfall matching. `pair_n` is the GLOBAL counter from outside
        # this loop — intentionally not reset here (see docstring).
        # Use mutable lists of [index, remaining_qty] for in-place reduction.
        longs_q: list[list] = [[i, q] for i, q in longs]
        shorts_q: list[list] = [[i, q] for i, q in shorts]

        while longs_q and shorts_q:
            li, lq = longs_q[0]
            si, sq = shorts_q[0]
            match_qty = min(lq, sq)
            key_label = f"P{pair_n}"

            result[li] = _msc.structs.replace(
                rows[li],
                is_orphan=False,
                pair_group_key=key_label,
                paired_qty=match_qty,
                orphan_qty=lq - match_qty,
            )
            result[si] = _msc.structs.replace(
                rows[si],
                is_orphan=False,
                pair_group_key=key_label,
                paired_qty=match_qty,
                orphan_qty=sq - match_qty,
            )

            longs_q[0][1] -= match_qty
            shorts_q[0][1] -= match_qty
            if longs_q[0][1] == 0:
                longs_q.pop(0)
            if shorts_q[0][1] == 0:
                shorts_q.pop(0)
            pair_n += 1

        # Remaining entries in longs_q / shorts_q after the waterfall
        # are either:
        #   a) rows that were NEVER matched (pair_group_key still None on
        #      result[i]) → mark is_orphan=True.
        #   b) rows that were PARTIALLY matched and have leftover qty
        #      (pair_group_key already set on result[i]) → already written
        #      correctly with the right orphan_qty; only need to touch
        #      is_orphan which is already False — leave them alone.
        for entry in longs_q + shorts_q:
            i, rem_qty = entry
            if result[i].pair_group_key is None:
                # Never matched — full orphan.
                result[i] = _msc.structs.replace(
                    rows[i],
                    is_orphan=True,
                    pair_group_key=None,
                    paired_qty=0,
                    orphan_qty=rem_qty,
                )
            # else: already written in the waterfall loop with the correct
            # paired_qty / orphan_qty; is_orphan is False (correct).

    return result


def _auto_pair_same_side_hedges(rows: "list[PositionRow]") -> "list[PositionRow]":
    """Same-side CE+PE hedge detection ("S-groups").

    `_auto_pair_positions` above only matches OPPOSITE-sign legs within the
    same (account, root_symbol, option_type) — it structurally cannot
    detect a same-side hedge (operator, 2026-10-17: "sell pe, sell ce are
    week hedges" — a short strangle/straddle), because option_type is part
    of its grouping key specifically to prevent CE/PE cross-pairing, and
    same-side legs never have opposite sign within the same option_type to
    begin with. Run this function AFTER `_auto_pair_positions` on its own
    output to catch exactly that case.

    Eligibility — PURE orphans only: a row qualifies only when
    `pair_group_key is None and is_orphan is True`, i.e. `_auto_pair_positions`
    never matched any portion of it. A row that was even partially
    P-matched is left untouched — representing a row as a member of BOTH a
    P-group and an S-group at once would need two pairing fields on one
    row, which `pair_group_key` (a single string) can't hold. That's a
    separate, bigger decision (the same accumulation limitation already
    flagged for multi-pair-group rows); this function only covers the
    clean case of a leg with no opposite-side counterpart at all.

    Grouped by (account, root_symbol) — no option_type in the key this
    time, since the whole point is to bridge CE and PE. Within a group,
    split by transaction SIGN (same-side means same sign: a straddle is
    bought-CE+bought-PE or sold-CE+sold-PE, never one of each — that would
    be a directional spread, not a hedge). Within each sign bucket, CE
    orphans are waterfall-matched against PE orphans (largest-first, same
    shape as the P-pass's longs-vs-shorts loop). Futures/equity rows
    (`option_type is None`) are never eligible.

    Labels are "S1", "S2", ... — a counter entirely separate from the "P"
    counter above, so "P1"/"S1" never collide; also globally sequential,
    never reset per group.
    """
    import msgspec as _msc

    if not rows:
        return rows

    from collections import defaultdict
    groups: dict[tuple[str, str], list[int]] = defaultdict(list)
    for i, r in enumerate(rows):
        if r.pair_group_key is not None or not r.is_orphan:
            continue
        opt = _option_type(r.tradingsymbol)
        if opt is None:
            continue
        groups[(r.account, _root_symbol(r.tradingsymbol))].append(i)

    result: list[PositionRow] = list(rows)
    hedge_n = 1
    for (_account, _root), indices in sorted(groups.items(), key=lambda kv: kv[0]):
        by_sign: "dict[int, dict[str, list[tuple[int, int]]]]" = {
            1: {"CE": [], "PE": []}, -1: {"CE": [], "PE": []},
        }
        for i in indices:
            q = rows[i].quantity
            if q == 0:
                continue
            sign = 1 if q > 0 else -1
            opt = _option_type(rows[i].tradingsymbol)
            by_sign[sign][opt].append((i, abs(q)))

        for sign in (1, -1):
            ce_q = sorted(by_sign[sign]["CE"], key=lambda t: t[1], reverse=True)
            pe_q = sorted(by_sign[sign]["PE"], key=lambda t: t[1], reverse=True)
            ce_q = [[i, q] for i, q in ce_q]
            pe_q = [[i, q] for i, q in pe_q]

            while ce_q and pe_q:
                ci, cq = ce_q[0]
                pi, pq = pe_q[0]
                match_qty = min(cq, pq)
                key_label = f"S{hedge_n}"

                result[ci] = _msc.structs.replace(
                    rows[ci],
                    is_orphan=False,
                    pair_group_key=key_label,
                    paired_qty=match_qty,
                    orphan_qty=cq - match_qty,
                )
                result[pi] = _msc.structs.replace(
                    rows[pi],
                    is_orphan=False,
                    pair_group_key=key_label,
                    paired_qty=match_qty,
                    orphan_qty=pq - match_qty,
                )

                ce_q[0][1] -= match_qty
                pe_q[0][1] -= match_qty
                if ce_q[0][1] == 0:
                    ce_q.pop(0)
                if pe_q[0][1] == 0:
                    pe_q.pop(0)
                hedge_n += 1

            # Leftover (never matched at all) rows keep their existing
            # is_orphan=True / pair_group_key=None from _auto_pair_positions
            # — nothing to do; they were already correct going in.

    return result


# ---------------------------------------------------------------------------
# GTT annotation helpers
# ---------------------------------------------------------------------------

async def _fetch_gtt_set(session) -> "set[tuple[str, str]]":
    """Return {(account, symbol)} for OPEN AlgoOrders that have a gtt_order_id."""
    from sqlalchemy import text as _sql_text
    rows = await session.execute(_sql_text(
        "SELECT account, symbol FROM algo_orders "
        "WHERE status = 'OPEN' AND gtt_order_id IS NOT NULL"
    ))
    return {(r.account, r.symbol) for r in rows}


def _annotate_gtt(rows: "list[PositionRow]", gtt_set: "set[tuple[str, str]]") -> "list[PositionRow]":
    import msgspec as _msc
    return [_msc.structs.replace(r, has_gtt=(r.account, r.tradingsymbol) in gtt_set) for r in rows]


# ---------------------------------------------------------------------------
# Closed-hours snapshot helpers
# ---------------------------------------------------------------------------

# The 08:00 IST boundary of the trading SESSION that a `captured_at` value
# falls into — derived PURELY from `captured_at`, never from the `date`
# column (2026-09 Day P&L audit round 3, item #1). Lifted to a module
# constant (not inlined per call site) so `_positions_snapshot`'s
# `latest_batch` CTE and the regression test that proves its behavior
# against a real Postgres instance both execute the EXACT same SQL text —
# a hand-copied test mirror can silently drift from the real query.
#
# `date_trunc('day', (captured_at AT TIME ZONE 'Asia/Kolkata') -
# INTERVAL '8 hours') + INTERVAL '8 hours'` shifts captured_at back 8h,
# truncates to the calendar day, then shifts forward 8h again — landing on
# the 08:00 IST start of the `[08:00, next 08:00)` trading-day window
# `captured_at` itself falls into, regardless of whichever calendar day
# the `date` column happens to carry.
from backend.shared.helpers.session_anchor import session_anchor_sql as _session_anchor_sql  # noqa: E402
_SESSION_ANCHOR_CUTOFF_TS_SQL = _session_anchor_sql()

async def _union_and_filter_expiry_frozen_rows(
    raw_rows: list, now_ist: "object", frozen_out: "set | None" = None,
) -> list:
    """Layer the expiry-day-final freeze onto `_positions_snapshot`'s raw
    rows. See `backend.api.algo.expiry_freeze` module docstring for the
    full operator rule and the "why 08:00 IST" precedent this reuses.
    Two independent operations, both keyed off the SAME per-row
    classification (`expiry_status`):

      1. UNION IN a row this query's own `latest_batch` join would
         otherwise mask. That join selects only ONE `captured_at` per
         ACCOUNT (`db.captured_at = lb.max_at`) — an account holding both
         a still-actively-traded symbol (fresh batch every day, e.g.
         CRUDEOIL) and an expired-but-still-frozen symbol (older batch,
         e.g. GOLD/GOLDM) only ever has the fresher batch selected, so the
         expired symbol's row is silently hidden every single night even
         though it still exists in the DB and is still inside its freeze
         window (2026-09 investigation, account ZG0790). This is a
         genuine bug independent of whether the market is open or closed
         — the dedicated `frozen_candidates` lookup below finds each
         (account, symbol)'s own most-recent row directly, sidestepping
         the account-level `latest_batch` join entirely.

      2. FILTER OUT a row (from EITHER source) whose freeze window has
         ALREADY ended (`expiry_status == "refresh_eligible"`). This is a
         DEFENSIVE BACKSTOP, not the primary refresh mechanism — the
         primary mechanism is `closed_hours_or_broker` switching back to
         the live broker fetch the instant any segment reopens, which
         naturally stops returning an expired contract with zero code
         here. This backstop only matters for (a) a broker outage DURING
         market-open hours, which falls back to this same snapshot reader
         (`source='snapshot-fallback'`) and could otherwise resurface an
         already-obsolete row, and (b) a delayed/failed daily_snapshot
         prune run. Excluded outright rather than flagged stale — see
         CLAUDE.md's "Staleness indicator freeze rule": past its own
         refresh boundary the correct state is "this position no longer
         exists", which is different from "degraded data for an existing
         position" (what `stale_accounts` denotes elsewhere in this
         route) — marking it stale would wrongly imply the whole ACCOUNT
         is degraded when only this one already-obsolete row is affected.

      3. SECOND, GENERAL-PURPOSE exclusion check for rows `expiry_status`
         classifies as `"not_expiry"` (2026-09-29 second GOLDM finding,
         account ZJ6294): `expiry_status` only recognises a row as a
         freeze candidate when its OWN `captured_at` session matches the
         contract's expiry-day session exactly
         (`expiry_if_closed_on_own_expiry_day`). It has no answer for "the
         write cadence for this account/symbol stalled some days BEFORE
         the contract's own expiry, then the contract expired without a
         fresh write ever landing on its expiry day" — ZJ6294's GOLDM legs
         last wrote a `kind='positions'` row on 2026-09-18, seven days
         before the contract's real 2026-09-25 expiry, so
         `expiry_if_closed_on_own_expiry_day` returns `None` and
         `expiry_status` returns `"not_expiry"` — the row is never even
         considered a freeze candidate and sails through unfiltered,
         served as an ordinary current position indefinitely. This is a
         distinct gap from the `"frozen"`/`"refresh_eligible"` path above,
         which requires that expiry-day capture to exist at all.
         `is_live_row_past_freeze_window` (the live-fetch-path predicate,
         `expiry_freeze.py`) answers a strictly more general question —
         "has this contract's OWN expiry passed, and has the next-
         market-open freeze boundary after that expiry also elapsed" —
         with no dependency on any particular row's capture session, so it
         correctly covers this stalled-cadence case too. Applied ONLY when
         `expiry_status` already said `"not_expiry"`; the existing
         `"frozen"` / `"refresh_eligible"` branches above are completely
         untouched. Safe for the "closed, not expired" case (module
         docstring): a row captured while the contract still has time left
         has `expiry >= now_ist.date()` at the moment this check runs (the
         contract genuinely hasn't expired yet), so
         `is_live_row_past_freeze_window`'s fast, no-I/O path returns
         `False` immediately regardless of how stale the row's own capture
         is — this only ever fires once the contract's OWN expiry date is
         in the past relative to `now_ist` AND the freeze boundary has
         elapsed.

    Every row is a 10..16-column tuple matching the main query's SELECT
    shape (see `_positions_snapshot`'s inline column comment); frozen
    candidates unioned in here are padded to that same shape with
    `prev_ltp` / `prev_settlement_pnl` / `prev_settlement_kind` /
    `prev_settlement_qty` left `None` — this row's own already-frozen
    `total_pnl` / `day_pnl` / `previous_close` (all captured at expiry)
    are shown VERBATIM per the operator's "preserve exactly" rule; no
    baseline-diff re-derivation is meaningful for a contract that can no
    longer trade.
    """
    from backend.api.algo.expiry_freeze import expiry_status, is_live_row_past_freeze_window
    from backend.api.database import async_session as _async_session
    from sqlalchemy import text as _sql_text

    already_seen = {(r[0], r[1]) for r in raw_rows}  # (account, symbol)
    frozen_candidates: list = []
    try:
        async with _async_session() as session:
            frozen_result = await session.execute(_sql_text("""
                SELECT DISTINCT ON (account, symbol)
                       account, symbol, exchange, qty, avg_cost, ltp, day_pnl,
                       total_pnl, payload_json, captured_at,
                       prev_close AS previous_close, prev_close_backup
                FROM daily_book
                WHERE kind = 'positions'
                  AND qty != 0
                  AND ltp IS NOT NULL AND ltp > 0
                  AND captured_at >= NOW() - INTERVAL '45 days'
                ORDER BY account, symbol, captured_at DESC
            """))
            frozen_candidates = frozen_result.all()
    except Exception as exc:
        logger.warning(f"positions snapshot: expiry-freeze candidate query failed: {exc}")

    union_rows = list(raw_rows)
    for fc in frozen_candidates:
        f_account, f_symbol, f_exchange = fc[0], fc[1], fc[2]
        if (f_account, f_symbol) in already_seen:
            continue
        status = await expiry_status(f_symbol, fc[9], f_exchange, now_ist)
        if status == "frozen":
            union_rows.append((
                fc[0], fc[1], fc[2], fc[3], fc[4], fc[5], fc[6],
                fc[7], fc[8], fc[9], fc[10], None, None, fc[11], None, None,
            ))
            already_seen.add((f_account, f_symbol))

    filtered_rows = []
    for r in union_rows:
        status = await expiry_status(r[1], r[9], r[2], now_ist)
        if status == "refresh_eligible":
            continue
        if status == "not_expiry" and await is_live_row_past_freeze_window(r[1], r[2], now_ist):
            continue
        if status == "frozen" and frozen_out is not None:
            frozen_out.add((r[0], r[1]))  # GAP-30: caller tags these price_estimated
        filtered_rows.append(r)
    return filtered_rows


async def _filter_expired_live_rows(raw: "pd.DataFrame", now_ist: "object") -> "pd.DataFrame":
    """Live-fetch-path counterpart to `_union_and_filter_expiry_frozen_rows`
    — fixes the 2026-09-29 incident (account ZJ6294) where the LIVE broker
    fetch (`_fetch()`, this function's caller) kept returning expired MCX
    GOLDM SEP option contracts as non-zero-qty positions with real, wrong
    P&L attached, well past their own freeze boundary. `daily_book` had no
    row for GOLDM newer than the prior Friday's settlement snapshot, so
    `_positions_snapshot` (the closed-hours DB path) was never the source
    and was already confirmed correct — this function hardens the OTHER
    path, the live broker fetch, which had no expiry filter at all.

    See `backend.api.algo.expiry_freeze.is_live_row_past_freeze_window`'s
    docstring for why this is a live-fetch-specific predicate, distinct
    from `expiry_status`/`expiry_if_closed_on_own_expiry_day` (those
    require a `daily_book` capture-session `captured_at` to compare
    against a contract's own expiry-day session; a live-fetched row has
    no such history — it's a "right now" broker read).

    Operates on the UNIQUE `(tradingsymbol, exchange)` pairs present in
    *raw*, not per-row, so two accounts holding the same expired symbol
    (this incident: both ZJ6294 and ZG0790 held overlapping GOLDM
    strikes) only check each pair once. Checks run concurrently via
    `asyncio.gather` since the check set is small (one poll's positions
    book) and each check may need a DB round-trip (holiday calendar) only
    for the rare past-expiry symbol.

    Called from `_fetch()` BEFORE `backfill_market_data` /
    `_override_stale_ltp_from_ticker` / `_patch_raw_positions` /
    `_apply_flat_row_hygiene` all run, so a filtered-out row never reaches
    `_build_polars_summary` / `_build_polars_symbol_summary` either — this
    matters because the bug also corrupts account/symbol P&L ROLLUPS, not
    just the per-row display.

    No-ops (returns *raw* unchanged) when *raw* is empty or lacks a
    `tradingsymbol` column — mirrors this file's other defensive
    DataFrame-column guards (e.g. `_apply_flat_row_hygiene`).
    """
    if raw.empty or 'tradingsymbol' not in raw.columns:
        return raw

    from backend.api.algo.expiry_freeze import is_live_row_past_freeze_window
    import asyncio as _asyncio

    has_exchange = 'exchange' in raw.columns
    pair_list = list({
        (str(raw.at[i, 'tradingsymbol']), str(raw.at[i, 'exchange']) if has_exchange else None)
        for i in raw.index
    })
    if not pair_list:
        return raw

    results = await _asyncio.gather(*(
        is_live_row_past_freeze_window(sym, exch, now_ist) for sym, exch in pair_list
    ))
    stale_pairs = {pair for pair, is_stale in zip(pair_list, results) if is_stale}
    if not stale_pairs:
        return raw

    def _row_key(i) -> tuple:
        return (str(raw.at[i, 'tradingsymbol']), str(raw.at[i, 'exchange']) if has_exchange else None)

    keep_mask = [_row_key(i) not in stale_pairs for i in raw.index]
    filtered = raw.loc[keep_mask].reset_index(drop=True)
    dropped_n = len(raw) - len(filtered)
    if dropped_n:
        logger.warning(
            "positions live-fetch: filtered %d row(s) past their own "
            "expiry freeze window (stale symbol/exchange pairs=%s)",
            dropped_n, sorted(stale_pairs),
        )
    return filtered


async def _positions_snapshot() -> Optional[PositionsResponse]:
    """Read the most-recent pre-today daily_book[kind='positions'] snapshot
    and reconstruct a PositionsResponse from it.

    Returns None when:
      - no snapshot exists yet (first ever deploy)
      - the DB query fails

    The response's `as_of` field carries the UTC ISO-8601 string of the
    most-recent captured_at so the frontend can surface "as of <time>".
    """
    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text
    from backend.shared.helpers.date_time_utils import timestamp_indian as _ts_indian

    _now_ist = _ts_indian()
    # Floor-date, not bare now_ist.date() (2026-10-20 fix, D1a follow-up).
    # daily_snapshot.py's EOD writer now stamps a post-midnight close/
    # close_settled row's `date` column via session_date_of() (the 08:00
    # IST trading-session boundary), so a write landing at e.g. 23:46 IST
    # is dated THAT calendar day — never "tomorrow". Comparing the qty=0
    # keep-filter below against bare now_ist.date() during the 00:00-08:00
    # IST closed window meant a flat (qty=0) position closed in
    # yesterday's own EOD batch (now correctly dated yesterday, post-D1a)
    # silently failed `db.date = :today_ist` and vanished from the
    # closed-hours grid — a genuine regression D1a exposed (CLAUDE.md's
    # Staleness-indicator-freeze rule treats a disappearing flat/closed
    # position the same as any other blanked-out surface).
    #
    # A single session_date_of(now) substitution only covers the first
    # 8 hours after midnight — it does NOT survive a full weekend or
    # holiday, because session_date_of() advances to a NEW "session day"
    # at every 08:00 IST boundary even when no genuinely new trading
    # session exists that day (Saturday, Sunday, an NSE holiday). Fixed
    # properly: walk the floor date BACK from session_date_of(now) while
    # it's not a real NSE trading day (bounded to 10 iterations, mirroring
    # expiry_freeze.next_market_open_ist's own bound), then compare
    # `db.date >= :today_ist` (not `=`) — `>=` is required, not just the
    # floor walk alone, because a batch CAN legitimately be dated on a
    # holiday itself (e.g. MCX's own evening-session EOD write on an NSE
    # holiday) — stepping the floor back past that holiday while still
    # requiring exact equality would incorrectly exclude that same-day
    # batch. is_trading_day() is called WITHOUT exchange=/now= so this
    # never triggers a live Kite probe.
    import asyncio as _asyncio
    from datetime import timedelta
    from backend.brokers.broker_apis import fetch_holidays as _fetch_holidays
    from backend.shared.helpers.date_time_utils import is_trading_day as _is_trading_day
    from backend.api.algo.expiry_freeze import session_date_of
    try:
        _nse_holidays = await _asyncio.to_thread(_fetch_holidays, "NSE")
    except Exception:
        _nse_holidays = set()
    _floor_date = session_date_of(_now_ist)
    for _ in range(10):
        if _is_trading_day(_floor_date, _nse_holidays):
            break
        _floor_date -= timedelta(days=1)
    from backend.shared.helpers.session_anchor import eod_snapshot_cutoff, session_anchor
    # prev_batch_cutoff: used by prev_batch CTE to exclude same-session rows.
    # 08:00 IST boundary is correct here — it prevents today's intraday rows
    # from appearing in the "prior session" reference batch.
    _prev_batch_cutoff = session_anchor(_now_ist)  # [SESSION_RESET] boundary, one definition (#39)
    # snapshot_cutoff: used by latest_batch CTE to select the most-recent EOD
    # snapshot.  Weekday-aware so Friday's 15:45 EOD snapshot is included when
    # the query runs on a Friday afternoon (old today-08:00 cutoff would exclude
    # it because 15:45 > 08:00, causing Thursday's data to be served instead).
    #   Mon–Fri : tomorrow midnight — includes any EOD snapshot written today
    #   Saturday: today 02:00 IST  — includes MCX 00:15 settlement, excludes Sat sessions (09:00+)
    #   Sunday  : Saturday 02:00   — same boundary as Saturday path
    _snapshot_cutoff = eod_snapshot_cutoff(_now_ist)

    try:
        async with async_session() as session:
            # Single combined query — latest_batch anchors the current
            # snapshot, prev_batch finds the most-recent prior row per
            # (account, symbol) using captured_at < max_at (not date < today)
            # so UTC/IST date-column edge cases can't drop yesterday's rows.
            # prev_batch lookback window is 7 days to cover MCX's 23:30 IST
            # close and multi-day holiday gaps.
            # qty=0 rows (positions closed intraday) are included only when
            # db.date is on/after the floor date (:today_ist — the most
            # recent REAL trading day on/before now's session, walked back
            # over weekends/holidays; see the computation above) so they
            # show with 'closed' decoration in the derivatives legs grid
            # through the whole closed window, including weekends and
            # holidays. `>=`, not `=` — a batch dated a holiday itself
            # (e.g. MCX's own evening-session EOD write) must still match
            # even though that holiday date was stepped PAST when computing
            # the floor. On the next REAL trading day (before market
            # opens), yesterday's closed legs are correctly excluded
            # (floor has advanced past their date) leaving only the
            # carried-overnight open positions.
            # INTENTIONALLY not `snapshot_sql.latest_batch_cte`: this variant
            # is DISTINCT ON + a per-batch cutoff_ts (see helpers/snapshot_sql.py).
            result = await session.execute(_sql_text(f"""
                WITH latest_batch AS (
                    -- cutoff_ts: the 08:00 IST boundary of the trading
                    -- SESSION that THIS batch's own `captured_at` falls
                    -- into — derived purely from `captured_at`, never from
                    -- the `date` column.
                    --
                    -- Round-2 fix (superseded) anchored cutoff_ts to the
                    -- `date` column (`date + 08:00 IST`). That still broke:
                    -- the *writer* (daily_snapshot.py) stamps `date` from
                    -- the wall-clock calendar day at write time, not the
                    -- trading session captured. A close_settled write that
                    -- fires just after midnight IST (e.g. MCX close 23:30 +
                    -- a 30 min settled-offset = 00:00 next calendar day)
                    -- gets `date` = the NEXT day, so `date`-based cutoff_ts
                    -- (next day's 08:00) sits WELL AFTER this same batch's
                    -- own earlier same-session writes (e.g. an NSE
                    -- close_settled write at 16:00 the PRIOR calendar day)
                    -- — those earlier-same-session rows then satisfy
                    -- `captured_at < cutoff_ts` and get picked as "baseline"
                    -- even though they're the SAME trading session as
                    -- "current", collapsing Day P&L to ~0 (2026-09 Day P&L
                    -- audit round 3, item #1).
                    --
                    -- Fix: compute cutoff_ts as the 08:00 IST boundary of
                    -- the 24h trading-day window [08:00, next 08:00) that
                    -- `captured_at` itself falls into. This is immune to
                    -- whichever calendar day the `date` column happens to
                    -- carry — a post-midnight write's captured_at still
                    -- resolves to ITS trading session's own 08:00 start,
                    -- correctly excluding every row from that same
                    -- session (however late it was written) and landing
                    -- on the strictly prior trading day's close-reset row.
                    SELECT DISTINCT ON (account) account, captured_at AS max_at,
                           {_SESSION_ANCHOR_CUTOFF_TS_SQL} AS cutoff_ts
                    FROM daily_book
                    WHERE kind = 'positions' AND ltp IS NOT NULL AND ltp > 0
                      AND captured_at < :snapshot_cutoff
                    ORDER BY account, captured_at DESC
                ),
                prev_batch AS (
                    -- prev_ltp ONLY (prev_close / prev_ltp sourcing is governed
                    -- by the "close_price / ltp invariant — DO NOT CHANGE" rule
                    -- in CLAUDE.md; kept exactly as-is, 7-day lookback window).
                    -- prev_settlement_pnl (base_pnl) is sourced from the
                    -- batch-anchored pnl_ranked CTE below (_BASELINE_PNL_CTE_SQL —
                    -- same fragment used by _fetch_baseline_pnl_map /
                    -- _fetch_snapshot_close_map), which fixes the same staleness
                    -- risk this loose 7-day window has, plus the
                    -- kind IN ('positions','holdings') CNC-split precedence.
                    SELECT DISTINCT ON (db.account, db.symbol)
                        db.account,
                        db.symbol,
                        db.ltp       AS prev_ltp
                    FROM daily_book db
                    JOIN latest_batch lb ON db.account = lb.account
                    WHERE db.kind = 'positions'
                      AND db.captured_at < lb.max_at
                      AND db.captured_at >= lb.max_at - INTERVAL '7 days'
                      AND db.ltp IS NOT NULL AND db.ltp > 0
                      AND db.captured_at < :prev_batch_cutoff
                    ORDER BY db.account, db.symbol, db.captured_at DESC
                ),
                settle_batch AS (
                    -- prior SESSION's settlement LTP per symbol (Day P&L reference)
                    SELECT DISTINCT ON (db.account, db.symbol)
                        db.account, db.symbol, db.ltp AS settle_ltp,
                        db.captured_at AS settle_at
                    FROM daily_book db
                    JOIN latest_batch lb ON db.account = lb.account
                    WHERE db.kind = 'positions' AND db.qty != 0
                      AND db.ltp IS NOT NULL AND db.ltp > 0
                      AND db.captured_at < lb.cutoff_ts
                      AND db.captured_at >= lb.cutoff_ts - INTERVAL '7 days'
                    ORDER BY db.account, db.symbol, db.captured_at DESC
                ),
                {_BASELINE_PNL_CTE_SQL}
                SELECT db.account, db.symbol, db.exchange, db.qty, db.avg_cost,
                       db.ltp, db.day_pnl, db.total_pnl, db.payload_json,
                       db.captured_at, db.prev_close AS previous_close,
                       pb.prev_ltp, pf.total_pnl AS prev_settlement_pnl, db.prev_close_backup,
                       pf.kind AS prev_settlement_kind, pf.qty AS prev_settlement_qty,
                       db.lot_size AS row_lot_size, sb.settle_ltp, sb.settle_at
                FROM daily_book db
                JOIN latest_batch lb
                  ON db.account = lb.account AND db.captured_at = lb.max_at
                LEFT JOIN prev_batch pb
                  ON pb.account = db.account AND pb.symbol = db.symbol
                LEFT JOIN settle_batch sb
                  ON sb.account = db.account AND sb.symbol = db.symbol
                LEFT JOIN pnl_final pf
                  ON pf.account = db.account AND pf.symbol = db.symbol
                WHERE db.kind = 'positions'
                  AND (db.qty != 0 OR db.date >= :today_ist)
                  AND (db.ltp IS NULL OR db.ltp > 0)
                ORDER BY db.account, db.symbol
            """).bindparams(
                today_ist=_floor_date, prev_batch_cutoff=_prev_batch_cutoff,
                snapshot_cutoff=_snapshot_cutoff,
            ))
            raw_rows = result.all()
    except Exception as exc:
        logger.warning(f"positions snapshot query failed: {exc}")
        return None

    if not raw_rows:
        return None

    _frozen_keys: set = set()
    raw_rows = await _union_and_filter_expiry_frozen_rows(raw_rows, _now_ist, _frozen_keys)
    if not raw_rows:
        return None

    raw_rows = await bound_snapshot_rows(raw_rows, settle=17, settle_at=18)  # #186

    snap_captured_at_dt = max((r[9] for r in raw_rows if r[9] is not None), default=None)  # newest, not [0]
    snap_captured_at: str = snap_captured_at_dt.isoformat() if snap_captured_at_dt else ""

    # Log when the snapshot predates the most recent real trading-day floor
    # (_floor_date — not necessarily bare "today", since it's walked back
    # over weekends/holidays). This fires every Sat/Sun/holiday morning by
    # design (the floor has advanced to the next real trading day while the
    # served snapshot is still dated the prior one) — not an anomaly, just
    # informational.
    if snap_captured_at_dt and snap_captured_at_dt.date() != _floor_date:
        logger.info(
            f"positions snapshot: no rows for the current trading-day floor "
            f"({_floor_date}), serving prior snapshot from "
            f"{snap_captured_at_dt.date()}"
        )

    # base_pnl (prev_settlement_pnl) is already the batch-anchored value
    # (pnl_final / pnl_ranked CTE in the query above, positions-over-holdings
    # precedence) — no separate Python-side patch needed.
    rows: list[PositionRow] = [build_row_from_snapshot_raw(r) for r in raw_rows]
    rows = _tag_expiry_frozen_estimates(rows, _frozen_keys)
    from backend.api.routes.positions_session_close import with_session_close  # #172
    rows = await with_session_close(rows, {(r[0], r[1]): r[9] for r in raw_rows})
    rows = _auto_pair_positions(rows)
    rows = _auto_pair_same_side_hedges(rows)
    try:
        async with async_session() as _gtt_session:
            _gtt_set = await _fetch_gtt_set(_gtt_session)
        rows = _annotate_gtt(rows, _gtt_set)
    except Exception as _gtt_exc:
        logger.warning(f"positions snapshot: gtt_set fetch failed: {_gtt_exc}")

    summary = build_summary_from_rows(rows)
    symbol_summary = build_symbol_summary_from_rows(rows)

    return PositionsResponse(
        rows=rows,
        summary=summary,
        refreshed_at=timestamp_display(),
        as_of=snap_captured_at,
        symbol_summary=symbol_summary,
    )

_ROW_COLS = [
    'account', 'tradingsymbol', 'exchange', 'product',
    'quantity', 'average_price', 'last_price',
    'pnl', 'pnl_percentage', 'unrealised', 'realised',
    'day_change', 'day_change_val', 'day_change_percentage',
    # Intraday split — used by Candidates grid to detect closed-then-
    # reopened activity and render the leg as two separate rows.
    'overnight_quantity', 'day_buy_quantity', 'day_sell_quantity',
    'day_buy_value', 'day_sell_value',
    # Contracts per lot (2026-12-16: was never shipped, so every consumer that
    # preferred `row.lot_size` silently fell back to the instruments cache).
    'lot_size',
    # Staleness flag — True when last_price came from the last-known-good
    # cache rather than a live broker or ticker source.
    'last_price_stale',
    # Account-level staleness — True when the entire row was substituted
    # from broker_apis' LKG frame cache because the account's circuit
    # breaker was OPEN. Preserves DH6847 rows across breaker-open cycles.
    'account_stale',
    # Yesterday's total_pnl from daily_book — None for positions opened today.
    'prev_settlement_pnl',
    # Frozen prior-session settlement price — set by _override_stale_close_from_snapshot
    # for every matched row.
    'prev_close',
    # True when prev_settlement_pnl is None because of a daily_book
    # snapshot-writer gap (broker-confirmed overnight carry-over, no
    # resolved baseline) rather than a genuine new position — see
    # pnl_math.is_baseline_gap / _backfill_prev_settlement_pnl.
    'baseline_stale',
    # Entry lot count for a closed (quantity == 0) F&O row — see
    # PositionRow.lots / _restore_closed_position_lots.
    'lots',
    # GAP-31/18/30: True when last_price is a best-estimate or proxy (render with a "*" suffix).
    'price_estimated',
]

from backend.shared.helpers.cadence import POSITIONS_TTL_S as _TTL  # noqa: E402

# Fields that must remain None when absent rather than being coerced to 0
# by the general None-guard in the row-building comprehension.

# Pass-through de-dup anchor (perf fix 2026-10-02 — collapse stacked
# position caches). The raw per-account frame LIST OBJECT that this
# route's cached PositionsResponse (get_or_fetch("positions", ..., ttl=
# _TTL) below) was last built from. broker_apis.fetch_positions() is
# the single TTL owner for raw broker data on this path (it's the
# shared SSOT also read by NAV/background/algo.expiry/sim, and the one
# `force_refresh=True` / `_raw_cache_invalidate("positions")` actually
# target) — this route cache must never impose its OWN additional
# staleness window on top of that, or the two 30s TTLs compound to up
# to ~60s worst case instead of one bounded ~30s window. Tracked by
# object IDENTITY, not a timestamp: `_raw_cache_invalidate("positions")`
# clears broker_apis's cached object without ever touching its
# `_positions_ssot_refresh_at` timestamp, so only an identity
# comparison can detect that invalidation from this side. See
# `_resolve_positions_source._broker_fn` for the read/write sites.
_route_cache_built_from: "list | None" = None


def _replace_row_price(r, live_ltp: float, exchange_open: bool, snap_ltp: "float | None"):
    """Apply resolve_current_price to *r* and return a replaced struct.

    When *exchange_open* is True, *snap_ltp* is ignored.
    When *exchange_open* is False, *snap_ltp* may supply the settled close
    price; None means no snapshot is available (pre-settle state).
    Also overlays last_price on the settled path so legacy consumers that
    read last_price see the frozen close price.
    """
    import msgspec as _msc
    has_snapshot = exchange_open is False and snap_ltp is not None and snap_ltp > 0
    price, source, animating = resolve_current_price(
        exchange_open=exchange_open,
        live_ltp=live_ltp,
        **({} if exchange_open else dict(
            snapshot_close=(float(snap_ltp) if has_snapshot else None),
            snapshot_last_ltp=live_ltp,
            settled=has_snapshot,
        )),
    )
    replace_kwargs: dict = {
        "price_source": source,
        "current_price": price if price is not None else live_ltp,
        "is_animating": animating,
    }
    if has_snapshot and price is not None:
        replace_kwargs["last_price"] = float(price)
    if source == "snapshot_unsettled" and hasattr(r, "price_estimated"):
        # GAP-18: no stored close yet, the price is the broker's last value
        # (a proxy for the exchange close) -> flag as an estimate.
        replace_kwargs["price_estimated"] = True
    return _msc.structs.replace(r, **replace_kwargs)


async def _fetch_ref_close_map(
    closed_pairs: list[tuple[str, str]],
    kind: str,
    exchange_of: "dict[tuple[str, str], str] | None" = None,
) -> dict[tuple[str, str], float]:
    """Query daily_book for the prior-session settlement LTP for the given
    (account, symbol) pairs.  Only called for rows whose exchange is
    currently closed, to avoid DB hits for live MCX rows.

    Uses the same cutoff as `_override_stale_close_from_snapshot`:
    `settlement_cutoff_for("NON-MCX")`, the last PASSED 08:00 IST boundary
    (yesterday's 08:00 between 00:00 and 08:00 IST — NOT today's future
    08:00), so the reference price is the true prior-session settlement LTP,
    not any mid-session or same-session value.

    Returns {} on error so callers fall through to the existing broker value.
    """
    if not closed_pairs:
        return {}

    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text
    from backend.api.helpers.exchange_clock import settlement_cutoff_for

    cutoff = await settlement_cutoff_for("NON-MCX")

    out: dict[tuple[str, str], float] = {}
    # Split pairs into two parallel arrays for asyncpg-compatible UNNEST binding.
    # (account, symbol) IN :pairs fails asyncpg with tuple-of-tuples — UNNEST avoids it.
    accts = [p[0] for p in closed_pairs]
    syms  = [p[1] for p in closed_pairs]
    params: dict = {"kind": kind, "cutoff": cutoff, "accts": accts, "syms": syms}
    try:
        async with async_session() as session:
            result = await session.execute(_sql_text("""
                SELECT DISTINCT ON (account, symbol)
                       account, symbol, ltp AS ref_close, captured_at
                FROM daily_book
                WHERE kind = :kind
                  AND qty <> 0
                  AND ltp IS NOT NULL AND ltp > 0
                  AND captured_at < :cutoff
                  AND (account, symbol) IN (
                      SELECT a, s FROM UNNEST(CAST(:accts AS text[]), CAST(:syms AS text[])) AS t(a, s)
                  )
                ORDER BY account, symbol, captured_at DESC
            """), params)
            ref_at: dict = {}
            for _r in result.all():
                account, symbol, ref_close = _r[:3]
                v = float(ref_close) if ref_close is not None else 0.0
                if v > 0:
                    out[(str(account), str(symbol))] = v
                    if len(_r) > 3:
                        ref_at[(str(account), str(symbol))] = _r[3]
    except Exception as exc:
        logger.warning(f"_fetch_ref_close_map({kind}) failed: {exc}")
        return out
    if exchange_of:
        await use_last_session_price(out, ref_at, exchange_of, cutoff)
    return out


def _row_is_settled_flat(row) -> bool:
    """Case 3: flat intraday row (qty==0) — settled regardless of exchange state."""
    try:
        return int(getattr(row, "quantity", 0) or 0) == 0
    except (TypeError, ValueError):
        return False


def _exchange_closed_cached(exchange: str, cache: dict[str, bool]) -> bool:
    """Per-call exchange-closed probe with memoisation to avoid N×holiday lookups."""
    e = (exchange or "").upper()
    if e not in cache:
        cache[e] = is_exchange_closed_now(e)
    return cache[e]


async def _process_overlay_row(r, kind: str, snap_map: dict, ref_close_map: dict,
                               exchange_closed: dict) -> object:
    """Resolve price/source/animation for one row under the closed-exchange overlay.

    Handles the three cases: flat (settled), open exchange (live), closed exchange
    (snapshot path + optional day-change overlay for positions).
    """
    import msgspec as _msc
    broker_ltp = float(getattr(r, "last_price", 0.0) or 0.0)
    if _row_is_settled_flat(r):
        return _msc.structs.replace(
            r, price_source="snapshot_settled",
            current_price=broker_ltp, is_animating=False,
        )
    if not _exchange_closed_cached(getattr(r, "exchange", ""), exchange_closed):
        return _replace_row_price(r, broker_ltp, exchange_open=True, snap_ltp=None)

    key = (getattr(r, "account", ""), getattr(r, "tradingsymbol", ""))
    snap_val     = snap_map.get(key)
    snap_ltp     = snap_val[0] if isinstance(snap_val, tuple) else snap_val
    snap_day_pnl = snap_val[1] if isinstance(snap_val, tuple) else None
    replaced = _replace_row_price(r, broker_ltp, exchange_open=False, snap_ltp=snap_ltp)
    if kind == "positions":
        ref_close = ref_close_map.get(key, 0.0)
        if snap_ltp is not None:
            snap_ltp_f = float(snap_ltp)
            qty = int(getattr(r, "quantity", 0) or 0)
            if snap_day_pnl is not None and snap_day_pnl != 0.0:
                dcv = snap_day_pnl
            elif ref_close > 0:
                dcv = (snap_ltp_f - ref_close) * qty
            else:
                dcv = None
            if dcv is not None:
                prev_val = abs(ref_close * qty) if (ref_close > 0 and qty) else 0.0
                dcp = (dcv / prev_val * 100.0) if prev_val else 0.0
                # R4 (2026-12-16): only overwrite prev_close with a REAL prior
                # settlement. A row opened today has no ref_close; stamping 0.0
                # would erase the row's own prev_close and make the frontend's
                # prev_mv/Chg% denominator fall to null.
                _kw = {"prev_close": ref_close} if ref_close > 0 else {}
                replaced = _msc.structs.replace(
                    replaced, day_change_val=dcv, day_change_percentage=dcp, **_kw,
                )
    return replaced


async def _overlay_snapshot_for_closed_exchanges(rows: list, *, kind: str) -> list:
    """Per-exchange close-snapshot overlay under the unified animation model
    (Jul 2026 refactor).

    Delegates the per-row (current_price, price_source, is_animating)
    decision to `price_resolver.resolve_current_price` so movers /
    watchlist / positions all share ONE branch matrix. The overlay layer
    itself only owns:
      1. per-exchange closed-check caching (avoid N×holidays lookups)
      2. one-shot snapshot-map lookup (via latest_snapshot_ltp_map)
      3. mapping resolver outputs back into the msgspec Struct row
      4. holdings-only recompute of cur_val when the snapshot LTP wins
         (positions' pnl is broker-owned and stays as-is)
      5. (positions only) day_change_val / day_change_percentage / close_price
         overlay for closed-exchange rows using the prior-session settlement
         LTP from daily_book so the values are consistent with the snapshot path

    The `settled` flag we pass to the resolver is a presence heuristic:
    when the snapshot map has an LTP for this key we treat it as settled
    (the daily_book close_settled writer null-guards `ltp`, so a value in
    the map came from a close_settled cut). When the map has no key we
    pass settled=False and the resolver returns "snapshot_unsettled".

    Args:
        rows: list of PositionRow / HoldingRow structs.
        kind: 'positions' or 'holdings' — routes the snapshot query.
    Returns:
        new list (rows are msgspec Structs — replaced not mutated).
    """
    if not rows:
        return rows

    import msgspec as _msc

    exchange_closed: dict[str, bool] = {}
    snap_map = await latest_snapshot_ltp_map(kind)

    closed_pairs: list[tuple[str, str]] = [
        (str(getattr(r, "account", "")), str(getattr(r, "tradingsymbol", "")))
        for r in rows
        if _exchange_closed_cached(getattr(r, "exchange", ""), exchange_closed)
        and not _row_is_settled_flat(r)
    ]
    ref_close_map: dict[tuple[str, str], float] = {}
    if kind == "positions" and closed_pairs:
        exch = {(str(getattr(r, "account", "")), str(getattr(r, "tradingsymbol", ""))):
                getattr(r, "exchange", "") for r in rows}
        ref_close_map = await _fetch_ref_close_map(
            closed_pairs, kind, {k: exch[k] for k in closed_pairs})

    out = []
    for r in rows:
        out.append(await _process_overlay_row(
            r, kind, snap_map, ref_close_map, exchange_closed,
        ))
    return out


from backend.api.routes.positions_aggregate import (  # noqa: F401,E402  (no-behaviour extraction; re-exported)
    _accounts_flagged_stale,
    _apply_flat_row_hygiene,
    _build_polars_summary,
    _build_polars_symbol_summary,
    _build_stale_since_map,
    _extract_per_account_signal,
    _is_positions_outage,
    _polars_df_to_structs,
    _positions_partial_outage_accounts,
    _restore_closed_position_avg_cost,
    _restore_closed_position_lots,
    _with_baseline_diff_day_change,
)


async def _patch_raw_positions(raw: "pd.DataFrame") -> "pd.DataFrame":
    """Apply the close-price override, day P&L backstop, and pending-open
    pin to the raw positions DataFrame, in that order.

    Ordering invariant (tested):
      1. _override_stale_close_from_snapshot — patches close_price so
         day_change_val is computed against yesterday's real close rather
         than Kite's stale overnight price.
      2. apply_day_change_backstop — rescues Case 1 (new position,
         overnight_quantity=0) and Case 3 (flat intraday, quantity=0)
         where Kite omits day_change_val.
      3. _pin_pending_open_rows — Item 1 (2026-10-22): pins last_price to
         prev_close for any row whose exchange segment hasn't genuinely
         opened yet, overriding whatever the backstop derived above. Must
         run LAST so it has final authority.

    Extracted from _fetch() as part of the CC-reduction refactor so the
    sequence can be tested independently without running a full broker call.
    """
    # Override stale close_price with yesterday's daily_book snapshot.
    # See docs/reference/nav-pnl.md §"Kite close_price stale overnight" and the
    # 2026-06-19 +1.33L phantom gain incident.
    await _override_stale_close_from_snapshot(raw)
    # Cross-session baseline fix (2026-12-16): re-derive `prev_settlement_pnl`
    # for carried rows from the settlement-price ledger. See the helper.
    _rebase_prev_settlement_pnl_from_decomposition(raw, raw.attrs.get("_prev_pnl_kind_map"))

    # Case 1 + Case 2 + Case 3 Day P&L backstop — restores day_change_val
    # for new intraday positions (oq=0, ltp=0 pre-first-tick), overnight
    # positions where LTP gate zeroed dcv (Case 2), and fully-closed
    # intraday round-trips (qty=0, oq=0; Case 3 — overnight closures use
    # Case 2 so only today's session gain is returned, not total-from-entry).
    # SSOT: backend.api.algo.pnl_math.apply_day_change_backstop. The
    # background performance task calls the same helper so NavStrip P
    # "today" slot agrees with the /api/positions route.
    raw = apply_day_change_backstop(raw)

    # Item 1 pending-open pin — see _pin_pending_open_rows's own docstring.
    # Runs on the raw frame (not just the final PositionRow structs) so the
    # account/symbol summary rollups built from this same `raw` a few lines
    # later in _fetch() also reflect the pin — that NavStrip P-badge rollup
    # was exactly what the live incident surfaced.
    #
    # Prewarm special-sessions BEFORE the sync _resolve_pending_open_
    # exchanges() → is_segment_pending_open() → _segment_is_open() call
    # chain — this coroutine already runs on the main loop (no
    # asyncio.to_thread between _fetch() and here), so a cold cache would
    # silently fail open to `[]` and miss a real Muhurat/MCX-evening
    # special session on the first check of the day.
    if not raw.empty and 'exchange' in raw.columns:
        from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
        await prewarm_pending_open_segments(
            {str(e).upper() for e in raw['exchange'].dropna().unique()}
        )
    pending_exchanges = _resolve_pending_open_exchanges(raw)
    _pin_pending_open_rows(raw, pending_exchanges)
    return raw


async def _fetch(force_refresh: bool = False) -> PositionsResponse:
    # Three sync broker_apis calls below — each holds the event loop
    # (~50ms each typical, up to 500-1000ms on cold UDS hits). Wrap
    # in asyncio.to_thread so concurrent SSE heartbeats + other
    # routes keep responding while the cache misses are in flight.
    # cache.py awaits this coroutine directly (not via to_thread)
    # since it's already async — we do the off-loop hop here.
    #
    # force_refresh threads _broker_fn's `fresh` flag (an operator-
    # explicit ?fresh=1) all the way into broker_apis.fetch_positions(),
    # which under RAMBOQ_USE_CONN_SERVICE=1 forwards it to conn_service's
    # OWN independent _POSITIONS_SSOT_TTL cache — see broker_apis.py's
    # fetch_positions() docstring. Default False so every other caller
    # of get_or_fetch("positions", ...) keeps today's cadence-only
    # behaviour unchanged.
    import asyncio as _asyncio
    per_acct = await _asyncio.to_thread(broker_apis.fetch_positions, force_refresh=force_refresh)
    # Outage detection: raise when every per-account call failed OR when
    # per_acct itself is an empty list while accounts are configured. An
    # empty result with neither shape is a legitimate "no positions"
    # state — e.g. operator placed a LIMIT order that hasn't filled yet,
    # simply has no open positions today, or the box has zero broker
    # accounts configured. Surfacing either as a 503 produced a false
    # "Positions feed unavailable" banner on /admin/derivatives — see
    # `_is_positions_outage` for the exact shapes covered (A2, 2026-09).
    if _is_positions_outage(per_acct):
        raise Exception("Broker (Kite) returned no positions data — upstream Bad Gateway / outage")

    # Build stale-since map + failed/stale account set BEFORE concat
    # (attrs dropped after concat).
    _acct_stale_since = _build_stale_since_map(per_acct)
    _stale_flagged_accounts = _accounts_flagged_stale(per_acct)

    raw = pd.concat(per_acct, ignore_index=True) if per_acct else pd.DataFrame()
    # Legitimate empty book — no positions on any account. Return a
    # well-formed empty response so /admin/derivatives renders zero
    # candidates instead of the false "Positions feed unavailable"
    # banner (which only fires on actual outage 5xx now). Still carries
    # stale_accounts when a partial failure contributed zero rows (R1) —
    # e.g. one account failed with no LKG to substitute while a sibling
    # succeeded with a genuinely empty book.
    if raw.empty:
        return PositionsResponse(
            rows=[], summary=[], refreshed_at=timestamp_display(),
            stale_accounts=sorted(_stale_flagged_accounts),
        )

    # Filter out contracts past their own expiry freeze window (2026-09-29
    # GOLDM incident, account ZJ6294) — the live broker fetch has no
    # expiry awareness of its own; Kite kept reporting expired MCX GOLDM
    # options as live positions with real (wrong) P&L attached well past
    # their freeze boundary. Same "now" derivation as _positions_snapshot
    # (single consistent wall-clock source across both the snapshot and
    # live paths). Must run BEFORE backfill/patch/hygiene/summary below so
    # a dropped row never contributes to account/symbol P&L rollups.
    from backend.shared.helpers.date_time_utils import timestamp_indian as _ts_indian_live
    raw = await _filter_expired_live_rows(raw, _ts_indian_live())
    if raw.empty:
        return PositionsResponse(
            rows=[], summary=[], refreshed_at=timestamp_display(),
            stale_accounts=sorted(_stale_flagged_accounts),
        )

    # Backfill missing market data (close_price + last_price) for
    # adapters that don't populate them (Dhan v2 positions endpoint
    # omits close_price, sometimes last_price too). One batched
    # PriceBroker.quote() across every missing-field row from every
    # account — not N per N accounts. Source brokers keep their
    # account-specific facts (avg_price, qty, realised); market data
    # routes through Kite. Day_change_val + pnl on patched rows are
    # recomputed inside the helper.
    await _asyncio.to_thread(broker_apis.backfill_market_data, raw)

    # Refresh stale last_price from the live KiteTicker tick_map.
    # Kite's /positions REST endpoint sometimes lags behind the WS
    # feed by minutes — observed on 2026-06-22 around 09:30 IST where
    # CRUDEOIL options showed last_price === close_price (stuck on
    # yesterday's EOD) even though MCX had been open 30 min.
    #
    # NOTE (2026-09-24, positions/holdings poll-only redesign): this
    # call is NOT the "between-poll tick patch" the redesign removed
    # from the frontend (`livePositionDayPnl` in nav.js) — it runs
    # INSIDE this poll (_fetch()) itself, once per poll, correcting
    # stale/wrong data that THIS poll's broker REST call returned,
    # using the ticker only as the correction source for that single
    # poll. Removing it reintroduces the 2026-06-22 incident and drops
    # the last-known-good fallback (positions_policy's consider_cache)
    # for Dhan/Groww rows still at last_price=0 after
    # backfill_market_data. Do not remove without an explicit, separate
    # operator decision — see holdings.py's equivalent call for the
    # symmetric holdings-side correction.
    _override_stale_ltp_from_ticker(raw)

    raw = await _patch_raw_positions(raw)

    # Flat-row hygiene (route-only): rows with quantity == 0 should not
    # report a per-share day_change delta (LTP is meaningless for a closed
    # position). Separate from the day_change_val backstop above.
    _apply_flat_row_hygiene(raw)

    # 2026-11-05 live fix — restore average_price for a closed (qty=0)
    # row before the fillna(0) below would otherwise make Kite's own
    # broker-zeroed value permanent-looking. Must run before the numeric
    # fillna so a row this can't derive an entry price for still falls
    # through to the same 0 it would have shown anyway.
    _restore_closed_position_avg_cost(raw)
    _restore_closed_position_lots(raw)

    numeric = raw.select_dtypes(include='number').columns
    numeric = numeric.drop('lots', errors='ignore')
    raw[numeric] = raw[numeric].fillna(0)
    df = pl.from_pandas(raw)

    row_cols = [c for c in _ROW_COLS if c in df.columns]
    df_rows = df.select(row_cols)
    summary_df = _build_polars_summary(df)
    symbol_summary_df = _build_polars_symbol_summary(df)

    rows = [_dict_to_position_row(r) for r in df_rows.to_dicts()]

    # Auto-pair positions by lot-waterfall within (account, root_symbol) groups.
    rows = _auto_pair_positions(rows)
    rows = _auto_pair_same_side_hedges(rows)
    try:
        from backend.api.database import async_session as _async_session
        async with _async_session() as _gtt_session:
            _gtt_set = await _fetch_gtt_set(_gtt_session)
        rows = _annotate_gtt(rows, _gtt_set)
    except Exception as _gtt_exc:
        logger.warning(f"positions live: gtt_set fetch failed: {_gtt_exc}")

    # Thread account_stale_since into stale rows so the frontend can
    # render "STALE @ HH:MM" next to the account name without a separate
    # endpoint. _acct_stale_since is built before concat (attrs survive).
    if _acct_stale_since:
        import msgspec as _msc
        rows = [
            _msc.structs.replace(r, account_stale_since=_acct_stale_since[r.account])
            if r.account_stale and r.account in _acct_stale_since
            else r
            for r in rows
        ]
    # Enrich option rows with position-Greeks (Δ × qty, Θ × qty) so the
    # /performance + /dashboard grids can surface them as columns without
    # round-tripping through /api/options/analytics per symbol.
    await _asyncio.to_thread(_enrich_position_greeks, rows)
    # Per-row model Day P&L (2026-12-01 redesign) — fresh every
    # request from durable data, replacing the old process-memory-cache
    # `theoretical_daily_loss` aggregate. Must run AFTER
    # `_enrich_position_greeks` so option rows already carry
    # `underlying_ltp`; reuses it as S_now rather than a second broker
    # quote call. Awaited directly (not `to_thread`) since it does its
    # own async DB reads — see the function's own docstring.
    await _enrich_model_day_pnl(rows)
    # Request-path ticker backstop (2026-12-01) — live path only, never
    # the closed-hours snapshot path below. See
    # `_subscribe_mcx_anchor_contracts_nowait`'s own docstring.
    _subscribe_mcx_anchor_contracts_nowait(rows)
    # Per-exchange close-snapshot overlay (Jul 2026 unified animation model).
    rows = await _overlay_snapshot_for_closed_exchanges(rows, kind="positions")
    # Item 1 (2026-10-22) — the overlay above tags every broad-window-open
    # row as price_source="live"/is_animating=True; numeric fields were
    # already pinned at the raw-DataFrame stage (_pin_pending_open_rows),
    # so last_price/current_price already read prev_close by this point —
    # this only corrects the two display-tag fields the overlay sets
    # independently of that pin. Prewarm (same rationale as the
    # _patch_raw_positions call site above — cheap no-op on an
    # already-warm cache from that earlier call in this same request).
    if rows:
        from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
        await prewarm_pending_open_segments(
            {str(getattr(r, "exchange", "")).upper() for r in rows}
        )
    rows = _apply_pending_open_tag(rows)
    summary = _polars_df_to_structs(PositionsSummaryRow, summary_df)
    symbol_summary = _polars_df_to_structs(PositionsSymbolSummaryRow, symbol_summary_df)
    stale_accts = sorted(
        {r.account for r in rows if r.account_stale} | _stale_flagged_accounts
    )
    return PositionsResponse(
        rows=rows,
        summary=summary,
        refreshed_at=timestamp_display(),
        stale_accounts=stale_accts,
        symbol_summary=symbol_summary,
    )


from backend.api.routes.positions_prev_settlement import (  # noqa: F401,E402  (no-behaviour extraction; re-exported)
    _NULLABLE_COLS,
    _INTRADAY_FIELDS,
    _backfill_prev_settlement_pnl,
    _compute_day_change_val,
    _dict_to_position_row,
    _rebase_prev_settlement_pnl_from_decomposition,
)


def _override_stale_ltp_from_ticker(raw: pd.DataFrame) -> None:
    """Patch `last_price` from the live KiteTicker tick_map for any
    row whose tradingsymbol the ticker is currently subscribed to.
    Kite's /positions REST API can lag the WS feed by minutes after
    market open for less-liquid contracts (observed on 2026-06-22 at
    09:30 IST, CRUDEOIL options stuck on yesterday's EOD ~30 min
    after MCX open). Without this override day_change_val collapses
    to 0 because (stale_LTP - close_price) === 0.

    Idempotent — only writes when the ticker LTP differs from the
    current row value by > 0.005. After patching, recomputes
    `day_change_val` + `day_change` on the affected rows using the
    canonical decomposed formula so the value stays in sync with
    the new LTP.

    Bookkeeping (ticker pull + LKG fallback + stale flag) is owned
    by `helpers/ltp_patch.apply_ltp_patch`. This route only owns the
    decomposed pnl recompute (positions-specific).

    Scope note (2026-09-24, positions/holdings poll-only redesign):
    an earlier pass of this redesign mistakenly removed this
    function's call sites in `_fetch()` and
    `background._fetch_positions_direct`, on the premise that it was
    the same "between-poll tick patch" mechanism the redesign
    intentionally removed from the frontend. That premise was wrong —
    this function runs INSIDE each poll, correcting that poll's own
    stale broker REST data using the ticker as the correction source;
    it is unrelated to the frontend's between-poll live-delta removal
    (`nav.js`'s `livePositionDayPnl`). The call sites were restored.
    This function is called from three places: `_fetch()` (live
    positions), `background._fetch_positions_direct` (NavStrip poll),
    and `_build_paper_positions_response` (paper positions, which
    have no broker book to poll at all — the ticker is their only
    live mark-to-market source).
    """
    res = apply_ltp_patch(raw, positions_policy)
    if res is None or not res.any_patched:
        return

    # Recompute day_change_val on patched rows — same decomposed
    # formula `broker_apis._enrich_positions` uses. Without this
    # the row's day_change_val would still hold Kite's stale value
    # (computed against the pre-patch LTP === close_price, i.e. zero).
    _sel = pd.Index(res.patched_idx)
    _ltp = pd.to_numeric(raw.loc[_sel, 'last_price'], errors='coerce').fillna(0)
    _cls = pd.to_numeric(raw.loc[_sel, 'prev_close'], errors='coerce').fillna(0)
    _dcv_calc = _compute_day_change_val(raw, _sel)
    raw.loc[_sel, 'day_change_val'] = _dcv_calc.where(_ltp > 0, raw.loc[_sel, 'day_change_val'])
    raw.loc[_sel, 'day_change'] = _ltp - _cls
    # Additive pnl patch — preserves broker-side adjustments (fees,
    # corporate-action P&L, intraday tax) that the simple `(LTP − avg)
    # × qty + realised` reconstruction would silently drop. Math:
    #
    #   pnl_broker = (old_LTP − avg) × qty + realised + adjustments
    #   pnl_new    = (new_LTP − avg) × qty + realised + adjustments
    #              = pnl_broker + (new_LTP − old_LTP) × qty
    #
    # Without this patch, frontend's `_livePositionsPnl = Σ p.pnl + delta`
    # double-misses: pnl uses stale-REST-LTP and the live delta is ~0
    # (because patched_LTP ≈ SSE live_ltp). Operator: P showed ₹4.6L
    # vs broker's ₹6.27L on a day when illiquid MCX options were
    # stuck on yesterday's close in Kite's REST.
    if 'pnl' in raw.columns:
        _old_ltp_s = pd.Series(
            [res.patched_old_ltp[i] for i in res.patched_idx],
            index=_sel, dtype='float64',
        )
        _qty = pd.to_numeric(raw.loc[_sel, 'quantity'], errors='coerce').fillna(0)
        _pnl_delta = (_ltp - _old_ltp_s) * _qty
        _pnl_current = pd.to_numeric(raw.loc[_sel, 'pnl'], errors='coerce').fillna(0)
        raw.loc[_sel, 'pnl'] = (_pnl_current + _pnl_delta).where(
            _ltp > 0, raw.loc[_sel, 'pnl']
        )
        # Mirror the same additive delta onto `unrealised` — since Day P&L
        # now sources from `realised + unrealised` (baseline-diff SSOT),
        # not `pnl`, leaving `unrealised` stale here silently drops this
        # LTP correction from Day P&L even though `pnl` was fixed (regresses
        # the 2026-06-22 illiquid-MCX-options fix — see module history).
        # `realised` is untouched: the ticker only corrects LTP/mark-to-
        # market, never a realised trade.
        if 'unrealised' in raw.columns:
            _unrealised_current = pd.to_numeric(
                raw.loc[_sel, 'unrealised'], errors='coerce'
            ).fillna(0)
            raw.loc[_sel, 'unrealised'] = (_unrealised_current + _pnl_delta).where(
                _ltp > 0, raw.loc[_sel, 'unrealised']
            )
    # Recompute day_change_percentage + pnl_percentage on patched rows.
    # day_change_val and pnl were updated above; without this step the
    # percentage columns still carry the pre-override broker values and
    # will disagree with the absolute columns by a visible margin.
    recompute_row_percentages(raw, _sel)
    n_stale = len(res.stale_idx)
    logger.info(
        f"positions: ltp-override patched {len(res.patched_idx)}/{len(raw)} rows "
        f"from KiteTicker"
        + (f" ({n_stale} via last-known-good cache)" if n_stale else "")
    )


from backend.api.routes.positions_snapshot_close import (  # noqa: F401,E402  (no-behaviour extraction; re-exported)
    _BASELINE_PNL_CTE_SQL,
    _fetch_baseline_pnl_map,
    _fetch_snapshot_close_map,
    _patch_close_from_snapshot_map,
)


async def _apply_second_pass_fallback(raw: pd.DataFrame, cutoff=None) -> list:
    """Fallback for rows whose ``prev_close`` is still 0 after the first pass.

    Reads ``daily_book.ltp`` directly because the snapshot at 23:45 IST is
    captured before the MCX BHAV publishes at 00:15 IST, so the stored
    ``prev_close`` at that time equals last-traded ≈ ltp (stale).
    ``daily_book.ltp`` in the settlement snapshot IS the settlement price.

    ``cutoff`` is the caller's last-passed-08:00 boundary; only snapshots
    with ``captured_at < :cutoff`` count (the prev_close invariant — a
    same-session row must never become "previous close"). When omitted it is
    resolved via ``settlement_cutoff_for("NON-MCX")``.

    Only fires when at least one row still has ``prev_close == 0.0``.
    Returns the list of indices patched.  On any DB error logs a warning and
    returns ``[]``.
    """
    from backend.api.database import async_session
    from sqlalchemy import text as _sql_text

    patched_idx2: list = []
    zero_mask = raw['prev_close'] == 0.0
    if not zero_mask.any():
        return patched_idx2

    zero_indices = raw.index[zero_mask].tolist()
    syms_needing_fallback = list({str(raw.at[i, 'tradingsymbol']) for i in zero_indices})
    try:
        if cutoff is None:
            from backend.api.helpers.exchange_clock import settlement_cutoff_for
            cutoff = await settlement_cutoff_for("NON-MCX")
        async with async_session() as session:
            result2 = await session.execute(_sql_text("""
                SELECT DISTINCT ON (account, symbol) account, symbol, ltp AS prev_close,
                       captured_at
                FROM daily_book
                WHERE kind = 'positions'
                  AND qty <> 0
                  AND ltp IS NOT NULL AND ltp > 0
                  AND symbol = ANY(:syms)
                  AND captured_at < :cutoff
                ORDER BY account, symbol, captured_at DESC
            """), {"syms": syms_needing_fallback, "cutoff": cutoff})
            fallback_map: dict[tuple[str, str], float] = {}
            fb_at: dict = {}
            for _r in result2.all():
                fallback_map[(str(_r[0]), str(_r[1]))] = float(_r[2])
                if len(_r) > 3 and _r[3] is not None:
                    fb_at[(str(_r[0]), str(_r[1]))] = _r[3]
            raw.attrs.setdefault("_snapshot_ref_at", {}).update(fb_at)
        for idx in zero_indices:
            key2 = (str(raw.at[idx, 'account']), str(raw.at[idx, 'tradingsymbol']))
            fallback_close = fallback_map.get(key2)
            if fallback_close is None:
                continue
            raw.at[idx, 'prev_close'] = fallback_close
            patched_idx2.append(idx)
    except Exception as e:
        logger.warning(f"positions: close-override second-pass query failed: {e}")
    return patched_idx2


async def _override_stale_close_from_snapshot(raw: pd.DataFrame) -> None:
    """Set ``prev_close`` from the most-recent daily_book snapshot LTP per
    (account, tradingsymbol). When found, recomputes the decomposed
    day_change_val so the row reflects the actual move since the prior
    session's authoritative close.

    Uses ``daily_book.ltp`` directly — the actual settlement LTP captured
    at session end and the canonical prior-session reference price.

    All matched rows have ``prev_close`` set unconditionally."""
    if raw.empty or 'tradingsymbol' not in raw.columns or 'account' not in raw.columns:
        return

    # Ensure prev_close column exists; do NOT clobber broker-supplied values.
    # Old code wrote to a separate 'previous_close' scratch column; after the
    # rename to 'prev_close', zeroing unconditionally would wipe the
    # broker-supplied prior-close value for rows that get no snapshot match.
    if 'prev_close' not in raw.columns:
        raw['prev_close'] = 0.0

    if not (raw["account"].notna() & raw["tradingsymbol"].notna()).any():
        return

    # Cutoff = last passed 08:00 IST boundary (the prev_close invariant).
    # Use NON-MCX gate; MCX gate has the same reset time (08:00 IST) so one
    # cutoff covers all exchanges.  Both daily_book snapshots (NSE ~15:45 and
    # MCX ~00:15) fall before the 08:00 boundary and are included by this query.
    from backend.api.helpers.exchange_clock import settlement_cutoff_for
    today_ist_cutoff = await settlement_cutoff_for("NON-MCX")

    (snapshot_map, prev_pnl_map, prev_pnl_kind_map,
     prev_pnl_qty_map) = await _fetch_snapshot_close_map(raw, today_ist_cutoff)
    patched_idx = _patch_close_from_snapshot_map(raw, snapshot_map)
    patched_idx2 = await _apply_second_pass_fallback(raw, today_ist_cutoff)
    # #186: an own row missing or older than the last session takes the contract's.
    own = dict(snapshot_map)
    own.update({(str(raw.at[i, 'account']), str(raw.at[i, 'tradingsymbol'])):
                float(raw.at[i, 'prev_close']) for i in patched_idx2})
    peer_idx = await apply_to_frame(raw, own, today_ist_cutoff)

    # Backfill prev_settlement_pnl — yesterday's total_pnl for each position
    # that exists in the daily_book snapshot.  Rows opened today have no entry
    # and remain None (the PositionRow default). Holdings-sourced baselines
    # are gated/pro-rated by kind+qty — see _backfill_prev_settlement_pnl.
    _backfill_prev_settlement_pnl(raw, prev_pnl_map, prev_pnl_kind_map, prev_pnl_qty_map)
    # Handed to `_patch_raw_positions`, which rebases the baseline once the
    # whole frame is final (kept out of this function so the baseline
    # PLUMBING stays a plain pass-through of the daily_book value).
    raw.attrs["_prev_pnl_kind_map"] = prev_pnl_kind_map

    all_patched = list(dict.fromkeys(patched_idx + patched_idx2 + peer_idx))
    if not all_patched:
        return

    # GAP-05 / OBS-03: a close batch older than the exchange's last completed
    # session is still used, but flagged price_estimated ("*"), never silent.
    from backend.api.helpers.session_bound import flag_stale_close
    _stale = flag_stale_close(raw, raw.attrs.get("_snapshot_ref_at") or {}, only=all_patched)
    if _stale:
        logger.warning(f"positions: {len(_stale)} row(s) priced off a close batch older "
                       f"than the last completed session (price_estimated)")

    # Recompute day_change_val on patched rows only — same decomposed
    # formula broker_apis uses, kept in sync. Non-patched rows keep
    # broker_apis' value untouched so backfilled Dhan rows (where the
    # backfill computes day_chg = (LTP - close) × qty as a fallback for
    # missing intraday fields) stay correct.
    # (Uses module-level _INTRADAY_FIELDS via _compute_day_change_val.)
    _sel = pd.Index(all_patched)
    _ltp = pd.to_numeric(raw.loc[_sel, 'last_price'], errors='coerce').fillna(0)
    _cls = pd.to_numeric(raw.loc[_sel, 'prev_close'], errors='coerce').fillna(0)
    _dcv_calc = _compute_day_change_val(raw, _sel)
    raw.loc[_sel, 'day_change_val'] = _dcv_calc.where(_ltp > 0, raw.loc[_sel, 'day_change_val'])
    raw.loc[_sel, 'day_change'] = _ltp - _cls
    # Recompute day_change_percentage + pnl_percentage on patched rows.
    # prev_close was set above and day_change_val just recomputed;
    # without this step the percentage columns lag the absolute columns
    # (same fix applied to _override_stale_ltp_from_ticker above).
    recompute_row_percentages(raw, _sel)
    if patched_idx:
        logger.info(f"positions: close-override patched {len(patched_idx)}/{len(raw)} rows from daily_book")
    if patched_idx2:
        logger.info(
            f"positions: close-override second-pass (MCX option fallback) patched "
            f"{len(patched_idx2)}/{len(raw)} rows from daily_book.prev_close"
        )


def _resolve_pending_open_exchanges(raw: pd.DataFrame) -> set:
    """Return the subset of *raw*'s ``exchange`` values whose configured
    `market_segments` session has not genuinely opened yet (Item 1,
    2026-10-22). See `snapshot_gate.is_segment_pending_open`'s docstring
    for the live incident this closes — the system's broad broker-
    connectivity window (08:00-23:31 IST) is wider than each exchange's
    real session hours (MCX 09:00, NSE 09:15), so a row can carry a live
    `last_price` genuinely diverging from `prev_close` purely from that
    gap, with no real local trade behind it.
    """
    if raw.empty or 'exchange' not in raw.columns:
        return set()
    from backend.api.helpers.snapshot_gate import is_segment_pending_open
    from backend.shared.helpers.date_time_utils import timestamp_indian
    now = timestamp_indian()
    exchanges = {str(e).upper() for e in raw['exchange'].dropna().unique()}
    return {e for e in exchanges if is_segment_pending_open(e, now)}


from backend.api.routes.positions_pending_open import (  # noqa: F401,E402  (no-behaviour extraction; re-exported)
    _apply_pending_open_tag,
    _pending_open_mask,
    _split_preopen_estimates,
    _tag_expiry_frozen_estimates,
    tag_position_rows_price_source,
)


def _pin_pending_open_rows(raw: pd.DataFrame, pending_exchanges: set) -> None:
    """In-place: for any row on a *pending_exchanges* exchange with a
    resolved ``prev_close`` > 0, pin last_price to prev_close and
    recompute unrealised/pnl/day_change(_val/_percentage) so the row
    reads as "no move yet" — both Day P&L AND lifetime P&L, since no
    real local trade has happened during this pre-open gap (Item 1,
    2026-10-22).

    Must run AFTER `apply_day_change_backstop` so this pin has final
    authority — the backstop's Case 1/3 rescues would otherwise re-derive
    a nonzero day_change_val from this row's (now-pinned) pnl.

    `price_source='pending_open'` tagging happens separately, at the
    PositionRow-struct level (`_apply_pending_open_tag`) — this raw-
    DataFrame step runs before `_build_polars_summary`, so the
    account/symbol rollups (the NavStrip P badge the live incident
    surfaced) see the pinned numbers too, not just the per-row display.
    """
    if raw.empty or not pending_exchanges or 'exchange' not in raw.columns:
        return
    if 'prev_close' not in raw.columns:
        return
    mask = _pending_open_mask(raw, pending_exchanges)
    # GAP-31: NSE pre-open rows with a live ltp != prev_close keep that
    # ltp as a flagged best estimate (`price_estimated`) instead of the pin.
    mask = _split_preopen_estimates(raw, mask)
    if not mask.any():
        return
    sel = raw.index[mask]
    cls = pd.to_numeric(raw.loc[sel, 'prev_close'], errors='coerce').fillna(0)
    raw.loc[sel, 'last_price'] = cls
    avg = pd.to_numeric(raw.loc[sel, 'average_price'], errors='coerce').fillna(0)
    qty = pd.to_numeric(raw.loc[sel, 'quantity'], errors='coerce').fillna(0)
    unreal = (cls - avg) * qty
    if 'unrealised' in raw.columns:
        raw.loc[sel, 'unrealised'] = unreal
    if 'realised' in raw.columns:
        realised = pd.to_numeric(raw.loc[sel, 'realised'], errors='coerce').fillna(0)
    else:
        realised = pd.Series(0.0, index=sel)
    raw.loc[sel, 'pnl'] = realised + unreal
    raw.loc[sel, 'day_change'] = 0.0
    raw.loc[sel, 'day_change_val'] = 0.0
    raw.loc[sel, 'day_change_percentage'] = 0.0
    recompute_row_percentages(raw, sel)
    logger.info(
        f"positions: pending_open pin applied to {len(sel)}/{len(raw)} rows "
        f"(exchanges={sorted(pending_exchanges)})"
    )


async def _build_paper_positions_response() -> PositionsResponse:
    """Synthesize paper positions from filled AlgoOrder rows and mark-to-market
    them using the KiteTicker tick map + daily_book close_price snapshot.

    Returns a PositionsResponse whose rows all carry mode='paper'.
    """
    from backend.api.algo.paper import synthesize_paper_positions

    raw_dicts = await synthesize_paper_positions()
    if not raw_dicts:
        return PositionsResponse(rows=[], summary=[], refreshed_at=timestamp_display())

    # Convert to DataFrame for vectorised LTP + close patches.
    raw = pd.DataFrame(raw_dicts)

    # Patch last_price from KiteTicker (same path as live positions).
    # We want the freshest LTP; fall through to LKG cache if ticker
    # has no sample.  The policy matches positions_policy from ltp_patch.
    _override_stale_ltp_from_ticker(raw)

    # Patch close_price from daily_book (prior-session authoritative close).
    # Paper rows carry close_price=0.0 from the synthesis step; this
    # replaces them so day_change_val can be computed correctly.
    await _override_stale_close_from_snapshot(raw)

    # Day P&L baseline (prev_settlement_pnl) for paper rows — computed
    # DIRECTLY from the paper fill ledger (synthesize_paper_positions()'s
    # `_prev_net_qty`/`_prev_notional` scratch columns), not from
    # daily_book. Paper positions have no daily_book snapshot lineage of
    # their own, so the generic `_backfill_prev_settlement_pnl` call
    # inside `_override_stale_close_from_snapshot` above almost always
    # finds no match for a genuine paper-only position — and when the
    # same (account, symbol) ALSO happens to carry a real LIVE position,
    # it would wrongly borrow that live baseline for this paper row.
    # This always overwrites with the paper-specific value once
    # `prev_close` (real market settlement price) is known. A position
    # with no fills before today's session boundary (prev_qty == 0) gets
    # `prev_settlement_pnl = NaN` here — converted to None below, the
    # same "no baseline yet" convention the live-position path uses for
    # a position opened today (base_pnl=0 in the frontend formula, so
    # today's full lifetime P&L correctly IS the Day P&L).
    if {'_prev_net_qty', '_prev_notional', 'prev_close'}.issubset(raw.columns):
        _prev_qty = pd.to_numeric(raw['_prev_net_qty'], errors='coerce').fillna(0)
        _prev_notional = pd.to_numeric(raw['_prev_notional'], errors='coerce').fillna(0)
        _cls_p = pd.to_numeric(raw['prev_close'], errors='coerce').fillna(0)
        _had_overnight = _prev_qty != 0
        _prev_pnl_calc = _cls_p * _prev_qty - _prev_notional
        raw['prev_settlement_pnl'] = _prev_pnl_calc.where(_had_overnight, other=float('nan'))

    # Lifetime + day P&L from the paper ledger (#83): realised from the
    # fills, an unresolved ltp unmarked and flagged, never priced at 0.
    from backend.api.algo.paper_positions import apply_paper_pnl
    apply_paper_pnl(raw)

    # Item 1 (2026-10-22) pending-open pin — paper positions are
    # mark-to-market against the SAME live broker/ticker LTP as live
    # positions (`_override_stale_ltp_from_ticker` above), so they carry
    # the identical pre-open-gap exposure `_pin_pending_open_rows` fixes
    # for the live path. Must run AFTER the paper-specific pnl/
    # day_change_val recompute above (that block unconditionally
    # overwrites both columns for every row) so this pin has final
    # authority, same ordering invariant as `_patch_raw_positions`.
    if not raw.empty and 'exchange' in raw.columns:
        from backend.api.helpers.snapshot_gate import prewarm_pending_open_segments
        await prewarm_pending_open_segments(
            {str(e).upper() for e in raw['exchange'].dropna().unique()}
        )
        pending_exchanges = _resolve_pending_open_exchanges(raw)
        _pin_pending_open_rows(raw, pending_exchanges)

    # prev_settlement_pnl is deliberately excluded from the blanket
    # numeric fillna(0) below — NaN there means "no overnight baseline"
    # (every fill happened today) and must reach PositionRow as None,
    # not a coerced 0/NaN (msgspec/JSON can't serialize a float NaN).
    numeric = raw.select_dtypes(include='number').columns
    numeric = numeric.drop('prev_settlement_pnl', errors='ignore')
    raw[numeric] = raw[numeric].fillna(0)

    rows: list[PositionRow] = []
    valid = set(PositionRow.__struct_fields__)
    for r in raw.to_dict(orient='records'):
        kwargs = {k: (r[k] if r[k] is not None else 0) for k in r}
        # pandas represents a missing float as NaN, not None, so the
        # generic `is not None` check above doesn't catch it here.
        if 'prev_settlement_pnl' in kwargs and pd.isna(kwargs['prev_settlement_pnl']):
            kwargs['prev_settlement_pnl'] = None
        kwargs.setdefault('last_price_stale', False)
        kwargs['mode'] = 'paper'
        kwargs = {k: v for k, v in kwargs.items() if k in valid}
        rows.append(PositionRow(**kwargs))

    # Item 1 (2026-10-22) tag correction — this function has no
    # `_overlay_snapshot_for_closed_exchanges` call of its own (paper
    # rows default to price_source="live"/is_animating=True unconditionally
    # at construction above), so the pending_open tag never gets applied
    # by anything else on this path.
    rows = _apply_pending_open_tag(rows)

    summary = build_summary_from_rows(rows)
    symbol_summary = build_symbol_summary_from_rows(rows)
    return PositionsResponse(
        rows=rows, summary=summary, refreshed_at=timestamp_display(),
        symbol_summary=symbol_summary,
    )


from backend.api.routes.positions_spots import (  # noqa: F401,E402  (no-behaviour extraction; re-exported)
    _batch_fetch_spots,
    _build_sim_positions_response,
    _frozen_spots,
    _subscribe_mcx_anchor_contracts_nowait,
)


def _enrich_position_greeks(rows: list, *, closed_hours: bool = False) -> None:
    """In-place: compute Δ-exposure (delta × qty) and Θ-per-day (theta × qty)
    for every row whose tradingsymbol parses as an option (CE / PE). Non-
    option rows leave both at 0.0 (PositionRow defaults).

    Underlying spots are fetched once per unique underlying via the price
    broker (~1 round-trip total, not per-row). IV is calibrated from each
    row's last_price using the existing bisection solver. A row's Greeks
    are silently skipped (delta_pos / theta_pos stay 0) when:
      - last_price is non-positive (closed-out row)
      - the underlying spot resolves to 0 (broker quote failed)
      - parse_tradingsymbol returns None (not a recognised F&O sym)
    """
    if not rows:
        return
    from backend.api.algo.derivatives import (
        parse_tradingsymbol, implied_vol, greeks, option_underlying_quote_key,
        DEFAULT_RISK_FREE, is_mcx_underlying, implied_vol_76, greeks_76,
    )

    # Pass 1 — parse + collect unique underlying keys we need spots for.
    # option_underlying_quote_key() returns the right key shape for both
    # equity options (NSE:RELIANCE / NSE:NIFTY 50) AND MCX commodity
    # options (MCX:CRUDEOIL26JUNFUT — the matching-month future, which
    # serves as the spot proxy for MCX since the exchange has no separate
    # spot ticker). Falling back to a naked NSE:<name> for MCX would
    # always 404 and silently zero out the Greeks for every commodity row.
    parsed_by_idx: dict[int, tuple[dict, str]] = {}
    underlying_keys: set[str] = set()
    today = pd.Timestamp.now().normalize().date()
    for i, r in enumerate(rows):
        if r.quantity == 0 or r.last_price <= 0:
            continue
        p = parse_tradingsymbol(r.tradingsymbol)
        if not p or p.get("kind") != "opt":
            continue
        u_key = option_underlying_quote_key(r.tradingsymbol)
        if not u_key:
            continue
        parsed_by_idx[i] = (p, u_key)
        underlying_keys.add(u_key)

    if not parsed_by_idx:
        return

    # Pass 2 — single batched broker.quote() for every underlying.
    spot_by_key = _batch_fetch_spots(underlying_keys, closed_hours=closed_hours)

    # Pass 3 — per-option IV calibration + greeks compute.
    for i, (p, u_key) in parsed_by_idx.items():
        row = rows[i]
        S = spot_by_key.get(u_key, 0.0)
        # SSOT: publish the underlying spot on the row itself. Frontend
        # NavStrip P.expiry, Snapshot Exp P&L, payoff overlay all consume
        # this instead of reconstructing it via multi-source client-side
        # fallbacks. Operator 2026-07-01: "use ssot."
        #
        # MCX commodity options resolve underlying spot as the matching
        # futures contract (option_underlying_quote_key above) — price
        # that via Black-76, not cash-spot BS (see derivatives.py
        # module comment on `_gbs_price`'s cost-of-carry `b`). Computed
        # here (before the stamp below) so both the Greeks branch AND
        # the underlying_anchor_contract stamp share one answer.
        is_mcx = is_mcx_underlying(p.get("root") or "")
        # P2-B fix (2026-11-29 audit): only stamp when S is genuinely
        # positive. A failed/zero quote (broker outage, underlying not
        # in the batch response) must leave `row.underlying_ltp` at its
        # schema default (`None`, since schemas.py's P2-B fix), never a
        # fabricated 0.0 — so a downstream consumer can distinguish
        # "quote failed" from "quote genuinely resolved to zero" (which
        # cannot happen for a real price anyway, but the distinction
        # matters for "quote never attempted/failed" vs "resolved").
        if S > 0:
            row.underlying_ltp = S
            # 2026-12-01 fix — stamp the REAL resolved futures contract
            # `S` was priced against (MCX only; see schemas.py's field
            # comment for why NSE/NFO is skipped). `u_key` is always
            # "EXCHANGE:SYMBOL" (option_underlying_quote_key's own
            # contract) — split off the exchange prefix.
            if is_mcx and ":" in u_key:
                row.underlying_anchor_contract = u_key.split(":", 1)[1]
        if S <= 0:
            continue
        K = float(p.get("strike") or 0.0)
        if K <= 0:
            continue
        expiry = p.get("expiry")
        if not expiry:
            continue
        T_days = max((expiry - today).days, 0)
        T_years = max(T_days, 1) / 365.0   # never let T hit zero
        try:
            iv_fn, g_fn = (implied_vol_76, greeks_76) if is_mcx else (implied_vol, greeks)
            sigma = iv_fn(row.last_price, S, K, T_years, DEFAULT_RISK_FREE, p["opt_type"])
            g = g_fn(S, K, T_years, DEFAULT_RISK_FREE, sigma, p["opt_type"])
            row.delta_pos = g["delta"] * row.quantity
            row.theta_pos = g["theta"] * row.quantity
        except Exception:
            # Single-row failures must NOT poison the whole positions
            # response — the operator gets 0/0 for this row and keeps
            # going. Log at debug, not error.
            logger.debug(f"Greeks compute failed for {row.tradingsymbol}", exc_info=True)


from backend.api.routes.positions_model_pnl import (  # noqa: F401,E402  (no-behaviour extraction; re-exported)
    _model_actual_day_pnl,
    _model_avg_entry,
    _model_classify_rows,
    _model_fetch_unheld_anchor_baseline,
    _model_flatten_entry_rows,
    _model_leg_has_resolved_baseline,
    _model_option_portions,
    _model_price_futures_leg,
    _model_price_futures_leg_now,
    _model_price_option_leg,
    _model_prior_trading_day,
    _model_resolve_entry_map,
    _model_resolve_leg_baseline_inputs,
    _model_session_boundary_cutoff,
    _model_sibling_anchor_closes,
    _model_stamp_non_option_rows,
)

async def _model_resolve_option_s_base_map(
    rows: list, anchor_pairs_needed: set, ref, prior_trading_day,
) -> dict:
    """Resolve S_base for every needed anchor pair — tier (a) sibling row
    first (no DB), tier (b)/(c) DB fallback for whatever's left — both
    anchored to *ref*'s own trading session (never wall-clock now when
    *ref* is a closed-hours `anchor_ts`; see `_enrich_model_day_
    pnl`'s own `anchor_ts` docstring). Extracted to keep that function
    under the radon complexity gate.

    *prior_trading_day* — the caller's own already-resolved
    `_model_prior_trading_day(ref)` result, passed straight through to
    tier (c)'s exact-date match (`_model_fetch_unheld_anchor_baseline`).
    Threaded in from the caller (fixed 2026-12-03) rather than this
    function deriving its own `session_date_of(ref)` value, so S_base's
    own resolved date and the σ-calibration `baseline_ts` anchor built
    from the SAME `prior_trading_day` in `_enrich_model_day_pnl` can
    never independently disagree about which prior session is meant."""
    sibling_close = _model_sibling_anchor_closes(rows, anchor_pairs_needed)
    missing = anchor_pairs_needed - sibling_close.keys()
    db_close: dict = {}
    if missing:
        cutoff = _model_session_boundary_cutoff(ref)
        db_close = await _model_fetch_unheld_anchor_baseline(
            missing, cutoff, prior_trading_day,
        )
    return {**db_close, **sibling_close}
def _model_price_one_option_candidate(r, p: dict, anchor_exch: str, anchor_sym: str,
                                     S_base_map: dict, baseline_ts, now,
                                     entry_map: "dict | None" = None) -> "tuple[float | None, float | None]":
    """One option candidate's pricing. Returns `(model_price_now,
    model_day_pnl)` — both `None` together on any gate, calibration or
    reprice failure ("skip, never fabricate").

    2026-12-16 lifecycle fix. `model_day_pnl = actual_day_pnl + sum over
    the open portions of qty_portion x (model_price_portion - last_price)`.
    The ACTUAL Day P&L (`_model_actual_day_pnl`) already contains every
    cash flow of today — the realised part of a partial or full close, the
    fills of an add-to or a reopen — so nothing is dropped or double
    counted. The correction term re-marks ONLY the still-open quantity from
    the market price to the frozen-vol model price, each portion against its
    own baseline (`_model_option_portions`): the carried part against the
    prior-session settlement, the part acquired today against its real
    fill. Before this, the whole current quantity was re-priced from
    `prev_close`, so a partial close lost its realised part, an add-to
    priced today's lots against yesterday's close, and a reopen/flip used a
    stale overnight baseline.

    `model_price_now` is the per-unit model price of the larger portion."""
    from backend.api.algo.derivatives import is_mcx_underlying
    actual = _model_actual_day_pnl(r)
    if actual is None:
        return None, None
    carried, today = _model_option_portions(r)
    S_now = getattr(r, "underlying_ltp", None)
    if not S_now or S_now <= 0:
        return None, None
    try:
        ltp = float(r.last_price or 0.0)
    except (TypeError, ValueError):
        return None, None
    if ltp <= 0:
        return None, None
    is_mcx = is_mcx_underlying(p.get("root") or "")
    correction = 0.0
    best_qty, best_price = 0, None
    for portion, q in (("carried", carried), ("today", today)):
        if q == 0:
            continue
        resolved = _model_resolve_leg_baseline_inputs(
            r, anchor_exch, anchor_sym, S_base_map, baseline_ts, entry_map, portion,
        )
        if resolved is None:
            return None, None
        S_base, ltp_base, ts_eff = resolved
        try:
            price_now, _delta = _model_price_option_leg(
                p, S_base, ltp_base, q, is_mcx, ts_eff, float(S_now), now,
            )
        except Exception as exc:
            logger.debug(f"[MODEL-DAY-PNL] option reprice failed for {r.tradingsymbol}: {exc}")
            return None, None
        if price_now is None:
            return None, None
        correction += q * (price_now - ltp)
        if abs(q) > abs(best_qty):
            best_qty, best_price = q, price_now
    if best_price is None:
        return None, None
    return best_price, actual + correction


async def _enrich_model_day_pnl(rows: list, *, anchor_ts=None) -> None:
    """In-place: stamp `model_day_pnl` AND `model_price` on every non-flat
    F&O position row, computed FRESH on every call from durable data only —
    no process-memory cache, no dependency on any live background tick
    having ever run this session. See the module-comment block above this
    function for the full rationale (2026-12-01 redesign of the HTTP
    display path; the SEPARATE `loss-positions-total` loss-guard feature
    in `agent_engine.py`/`grammar.py` is untouched).

    Called directly (awaited, NOT wrapped in `asyncio.to_thread`) right
    after `_enrich_position_greeks` at both call sites (`_fetch()` — live
    path; the closed-hours snapshot branch of `_resolve_positions_source`)
    — unlike that sync function, this one does its own async DB reads, so
    it can't run inside a worker thread with no event loop.

    `anchor_ts` — the trading SESSION every row's baseline resolution is
    anchored to. `None` (the live-path default) means "today, right
    now" — wall-clock `now` doubles as both the baseline anchor AND the
    repricing "now". On the CLOSED-HOURS snapshot path this MUST instead
    be the displayed batch's own `captured_at` (e.g. Friday ~15:30 when a
    Saturday request serves Friday's frozen snapshot) — never wall-clock
    "today". Concretely, on a weekend: `row.prev_close` (`ltp_base`) is
    ALREADY Friday-session's own baseline (Thursday's close, frozen at
    write time); if S_base/`baseline_ts` were instead resolved against
    wall-clock Saturday, they would resolve to FRIDAY's close (one
    session too late) — σ would calibrate `black(S_fri, T_fri, σ) ==
    ltp_thu`, collapsing the reprice to pure weekend theta decay with
    Friday's REAL spot move silently discarded. Passing `anchor_ts=
    captured_at` fixes `S_base`/`baseline_ts` resolution to Friday's OWN
    session (i.e. the close BEFORE Friday — Thursday), matching
    `ltp_base` exactly. 2026-12-24 (#25 OBS-04): T_now is `anchor_ts` too (frozen); below = live path.
    `S_now`/T_now (the repricing-"now" side) deliberately stay anchored
    to REAL wall-clock `now` regardless of `anchor_ts` — same convention
    the derivatives Payoff chart's own `days_to_expiry()` calls use
    (never pass `ref=`), the operator's own named precedent for this
    redesign. Consequence, by design, not a defect: during a closed
    weekend this field keeps decaying by theta from the snapshot's own
    session onward even though the regular Day P&L (`PositionsSummaryRow`
    etc.) stays frozen — flagged in this change's own final report for
    an explicit operator decision if that divergence is undesired.

    Pipeline:
      1. `_model_classify_rows` — pure Pass-1 classification (futures vs.
         option candidates, which underlying-anchor closes are needed).
      2. Futures legs: `model_price` is stamped from `_model_price_
         futures_leg_now` (= `last_price`, no baseline needed at all —
         see that function's own docstring), and `model_day_pnl` from
         `_model_price_futures_leg` (unchanged, still gated on `_model_
         leg_has_resolved_baseline`). These two are DELIBERATELY gated
         differently — `model_price` is available strictly MORE often.
      3. One shared `prior_trading_day` resolved ONCE
         (`_model_prior_trading_day(ref)`) — reused for BOTH step 4's
         tier (c) exact-date match AND step 5's approximate `baseline_ts`
         (`datetime.combine(prior_trading_day, time(15, 30))`), so S_base's
         own resolved date and the σ-calibration time anchor can never
         independently disagree about which prior session is meant
         (fixed 2026-12-03 — see `_model_fetch_unheld_anchor_baseline`'s
         own docstring for the staleness bug this closes).
      4. Option-candidate underlyings' baseline close (S_base) resolved,
         anchored to `ref = anchor_ts or now`: tier (a) sibling row in
         this batch (`_model_sibling_anchor_closes`, no DB — a sibling
         row's own `prev_close` is ALREADY anchored to the same session
         by construction), else tier (b)/(c) DB fallback (`_model_fetch_
         unheld_anchor_baseline`, ONE batched round trip per tier, never
         per-row), tier (b) bounded by `_model_session_boundary_cutoff(ref)`,
         tier (c) bounded by the exact `prior_trading_day` from step 3.
      5. Each option leg priced via `_model_price_one_option_candidate`,
         gated on `_model_leg_has_resolved_baseline` (same new-position
         guard as futures) — returns `(model_price, model_day_pnl)`
         TOGETHER from the SAME σ calibration (an option leg's raw price
         has no existence apart from a resolved baseline, unlike a
         futures leg's — see `PositionRow.model_price`'s own docstring),
         reusing `row.underlying_ltp` (already stamped by `_enrich_
         position_greeks` moments earlier) as S_now — no second broker
         quote call — and real wall-clock `now` for T_now.

    A leg that can't be priced (no resolved baseline, missing S_base,
    calibration failure, reprice failure) is simply left at the schema
    default `None` for whichever field(s) couldn't resolve — never a
    fabricated 0. Any unexpected exception at the top level is caught and
    logged; these fields are additive and must never 500 (or blank) the
    whole positions response."""
    if not rows:
        return
    try:
        from backend.shared.helpers.date_time_utils import timestamp_indian, INDIAN_TIMEZONE
        from datetime import datetime as _dt, time as _time

        now = timestamp_indian()
        # `anchor_ts` (when supplied) is `PositionsResponse.as_of`,
        # documented as an ISO-8601 UTC timestamp — `.astimezone(IST)`
        # normalises it (and `now`, a harmless no-op since it's already
        # IST) BEFORE any session-date/cutoff derivation below. Without
        # this, `session_date_of()`/`_model_session_boundary_cutoff()`
        # would compute against the WRONG calendar day/hour for a UTC
        # timestamp (e.g. Friday 15:30 IST arrives as 10:00 UTC — a bare
        # `.replace(hour=8)` on that UTC value would land on 08:00 UTC =
        # 13:30 IST, not 08:00 IST), reopening the exact mis-anchoring bug
        # `anchor_ts` exists to fix.
        ref = (anchor_ts or now).astimezone(INDIAN_TIMEZONE)
        fut_idx, opt_candidates, anchor_pairs_needed = _model_classify_rows(rows)

        from backend.api.algo.expiry_freeze import session_date_of as _sdo
        _model_stamp_non_option_rows(rows, fut_idx, opt_candidates, _sdo(ref))

        if not opt_candidates:
            return

        # Resolved ONCE and reused for BOTH the tier (c) exact-date match
        # inside `_model_resolve_option_s_base_map` AND `baseline_ts`
        # below — never two independent calls that could disagree about
        # which prior session is meant (fixed 2026-12-03).
        prior_day = await _model_prior_trading_day(ref)

        S_base_map = await _model_resolve_option_s_base_map(
            rows, anchor_pairs_needed, ref, prior_day,
        )
        # Same-session entry-baseline tier (2026-12-03 addition) — a leg
        # with NO daily_book settlement baseline (opened/added-to THIS
        # session) still prices via a real fill captured earlier today.
        # Fetched regardless of whether S_base_map resolved anything —
        # the two tiers cover DIFFERENT legs (settlement-baseline legs
        # vs. same-session legs), so one being present/absent says
        # nothing about the other.
        entry_map = await _model_resolve_entry_map(rows, opt_candidates, ref)
        # Fixed 2026-12-03 — the blanket `if not S_base_map: return`
        # used to skip the WHOLE per-leg loop (including this new tier)
        # on a book where every leg opened today (no daily_book baseline
        # for ANY of them, so S_base_map is legitimately empty even
        # though entry_map may have everything needed).
        if not S_base_map and not entry_map:
            return

        from backend.shared.helpers.market_times import nse_close_on  # GAP-82
        baseline_ts = _dt.combine(prior_day, nse_close_on(prior_day), tzinfo=ref.tzinfo)
        reprice_now = ref if anchor_ts is not None else now  # #25 OBS-04: snapshot freezes T_now

        for i, (p, anchor_exch, anchor_sym) in opt_candidates.items():
            if rows[i].model_day_pnl_basis == "settled":
                continue
            price_now, delta = _model_price_one_option_candidate(
                rows[i], p, anchor_exch, anchor_sym, S_base_map, baseline_ts, reprice_now, entry_map,
            )
            if price_now is not None:
                rows[i].model_price = price_now
            if delta is not None:
                rows[i].model_day_pnl = delta
                rows[i].model_day_pnl_basis = "model"
    except Exception as exc:
        logger.warning(f"[MODEL-DAY-PNL] per-row enrichment failed: {exc}")


async def _resolve_positions_source(
    request: Request,
    fresh: bool,
    skip_ltp: bool,
) -> PositionsResponse:
    """Resolve whether to serve a DB snapshot or a live broker fetch.

    Encapsulates the closed_hours_or_broker gate, ?fresh=1 cache invalidation,
    ?skip_ltp=1 bypass, and the first-deploy fallback (snapshot returns None).
    Returns a PositionsResponse — caller applies scope/mask afterwards.
    """
    async def _snapshot_fn() -> PositionsResponse:
        snap = await _positions_snapshot()
        if snap is None:
            return PositionsResponse(rows=[], summary=[], refreshed_at=timestamp_display())
        return snap

    # ?fresh=1 bypasses the closed-hours gate by design (operator-explicit
    # refresh) — but only inside the SAME trading session. Closed in a
    # different session (overnight past the 08:00 reset, weekend, holiday) a
    # live broker call would pair the new session's frame with the frozen
    # prior-session baselines (Day P&L collapses). Mirror funds.py: downgrade
    # to the normal gated path (2026-12-16 NavStrip audit D1).
    if fresh:
        from backend.api.helpers.snapshot_gate import fresh_live_call_allowed
        if not await fresh_live_call_allowed():
            fresh = False

    async def _broker_fn() -> PositionsResponse:
        if fresh:
            invalidate("positions")
            try:
                from backend.brokers.broker_apis import (
                    _raw_cache_invalidate, dhan_next_poll_clear,
                    _use_conn_service,
                )
                _raw_cache_invalidate("positions")
                # Reset the Dhan interval gate so ?fresh=1 bypasses
                # cold/warm cadence and always hits the broker.
                # Under conn-service the _dhan_next_poll dict lives in
                # conn_service's process — proxy the reset over UDS.
                if _use_conn_service():
                    from backend.brokers.client.api import dhan_poll_reset_remote
                    await dhan_poll_reset_remote()
                else:
                    dhan_next_poll_clear()
            except Exception:
                pass

        # Collapse the stacked caches (perf fix 2026-10-02). PEEK at
        # broker_apis's own raw-frame cache — a plain dict .get(), no
        # network/thread hop, and critically NOT a call into the
        # public fetch_positions() wrapper, which resets its
        # _positions_ssot_refresh_at TTL clock on EVERY successful
        # call (cache-hit or not) — calling that wrapper once per poll
        # would starve its own periodic auto-refresh for every OTHER
        # consumer (NAV, background tasks, algo.expiry, sim) that
        # shares it, since the "due for refresh" window would never
        # elapse. The peeked object is compared BY IDENTITY against
        # the frame this route's cached PositionsResponse was last
        # built from (_route_cache_built_from — object identity, not
        # a timestamp, because _raw_cache_invalidate("positions")
        # clears broker_apis's cached object without ever touching
        # that timestamp). A mismatch means broker_apis already holds
        # a newer (or invalidated/absent) frame than the one backing
        # this route's cached response — e.g. its own TTL fired, a
        # postback called _raw_cache_invalidate, or an explicit
        # force_refresh=True ran — so the route cache is provably
        # stale and must be rebuilt now via the real fetch inside
        # _fetch_scoped, instead of being served for up to another
        # full ttl_seconds=_TTL window on top of that staleness.
        from backend.shared.helpers.ssot_fetch import peek_raw
        global _route_cache_built_from
        _raw_peek = peek_raw(broker_apis._fetch_positions_cached, "positions")
        if _raw_peek is not _route_cache_built_from:
            invalidate("positions")

        # get_or_fetch() calls `fetcher()` with no args and checks
        # asyncio.iscoroutinefunction(fetcher) to decide whether to await
        # it directly or offload to a thread — a plain lambda wrapping
        # _fetch(...) would fail that check (it's a sync callable
        # returning a coroutine object) and get sent through
        # asyncio.to_thread, caching the un-awaited coroutine itself as
        # the "result". Must be a real `async def` closure.
        async def _fetch_scoped() -> PositionsResponse:
            resp = await _fetch(force_refresh=fresh)
            global _route_cache_built_from
            _route_cache_built_from = peek_raw(broker_apis._fetch_positions_cached, "positions")
            return resp

        return await get_or_fetch("positions", _fetch_scoped, ttl_seconds=_TTL)

    # ?skip_ltp=1 — RefreshButton's both-closed click. Runs the
    # normal broker path so metadata (qty / avg_cost / product /
    # intraday split) refreshes; the row-level overlay tags every
    # closed-exchange row as price_source='snapshot_*' and freezes
    # its last_price to the daily_book close_settled value.
    #
    # Guard: skip_ltp only bypasses the snapshot gate when the market
    # is actually open. Off-market, the broker may return an empty
    # positions frame (post-settlement clearing) which would blank
    # pulsePositionsStore. ?fresh=1 always bypasses (operator-explicit
    # refresh); ?skip_ltp=1 requires market to be open.
    if fresh:
        return await _broker_fn()
    import asyncio as _asyncio
    mkt_open = await _asyncio.to_thread(_any_segment_open)
    if skip_ltp and mkt_open:
        return await _broker_fn()

    resp, source = await closed_hours_or_broker(
        exchange="NSE",
        snapshot_fn=_snapshot_fn,
        broker_fn=_broker_fn,
        fallback_to_snapshot_on_broker_error=True,
        route_key="positions",
    )
    # R1 (2026-12-16): carry the gate's source tag on the response so the
    # frontend can tell a normal snapshot from a snapshot-fallback / stale-live
    # frame (degraded). Replaced on a COPY — the cached object is never mutated.
    try:
        import msgspec as _msc_src
        if getattr(resp, "source", "live") != source:
            resp = _msc_src.structs.replace(resp, source=str(source))
    except Exception:
        pass
    # When market is closed and the DB has a genuine snapshot (as_of
    # is set), return it directly — scope/mask applied by caller.
    if source not in ("live", "stale-live") and getattr(resp, "as_of", None):
        logger.debug(
            f"positions: market closed ({source}) — serving daily_book snapshot"
        )
        await _asyncio.to_thread(
            functools_partial(_enrich_position_greeks, resp.rows, closed_hours=True))   # stamp underlying_ltp on snapshot rows (no broker REST while closed)
        # Per-row model Day P&L — closed-hours path too. `anchor_ts`
        # MUST be the displayed batch's own session (`resp.as_of`), never
        # wall-clock now — see `_enrich_model_day_pnl`'s own
        # `anchor_ts` docstring for the Saturday-serving-Friday's-snapshot
        # mismatch this avoids.
        _model_anchor_ts = None
        if resp.as_of:
            try:
                from datetime import datetime as _model_dt
                _model_anchor_ts = _model_dt.fromisoformat(resp.as_of)
            except (TypeError, ValueError) as _model_exc:
                logger.warning(
                    f"[MODEL-DAY-PNL] couldn't parse snapshot as_of={resp.as_of!r}: {_model_exc}"
                )
        await _enrich_model_day_pnl(resp.rows, anchor_ts=_model_anchor_ts)
        return resp
    # Market is open or stale-live — resp is already the broker response.
    if source in ("live", "stale-live"):
        return resp
    # Market closed but no snapshot yet (first deploy) — fall back live.
    return await _broker_fn()


async def _resolve_auto_swap_mode() -> Optional[str]:
    """Return 'paper' / 'sim' when `GET /api/positions` (no explicit
    `?mode=` param) should automatically swap to that engine's own
    synthetic book, else None.

    Sprint 23. Hard-gated on `not is_prod_branch()` FIRST, before any
    session read — prod never reaches `current_mode_session()` at all,
    regardless of whatever session-existence invariant happens to hold
    true today (an explicit guard, not an implicit "no session can
    exist on prod" safety net — see this sprint's dedicated prod-
    regression test).

    Reads `execution.current_mode_session()` (a fresh, uncached DB
    read) for the one globally-active mode-session. `shadow` and
    `replay` — and "no session at all" — all resolve to None: shadow
    makes a real broker call against real state (nothing synthetic to
    swap in) and replay's own fills are purely informational (no real
    qty), so neither has a positions book worth showing in place of the
    real one. Only `paper` and `sim` have a genuine synthetic book.
    """
    from backend.shared.helpers.utils import is_prod_branch
    if is_prod_branch():
        return None
    from backend.api.routes.execution import current_mode_session
    try:
        session = await current_mode_session()
    except Exception as e:
        logger.warning(f"[POSITIONS-AUTO-SWAP] current_mode_session() failed: {e}")
        return None
    active_mode = (session or {}).get("mode")
    return active_mode if active_mode in ("paper", "sim") else None


class PositionsController(Controller):
    # RBAC Wave 1 / W6 fix (2026-12-06): this controller carried NO guard
    # at all — confirmed by an AST-level route inventory. Because no
    # guard ever ran, `connection.state.token_payload` was never
    # populated, so `rbac.resolve_role_from_connection` always fell
    # back to the anonymous default role and every `role == "trader"`
    # branch in `apply_scope_and_mask`/`_apply_trader_scope`
    # (positions_helpers.py) was dead code — an anonymous OR
    # `partner` caller saw every firm account's positions (account
    # codes masked, but full P&L/greeks detail, including the
    # firm-wide `theoretical_daily_loss` that `_apply_trader_scope`
    # was specifically written to null for a trader).
    #
    # `view_all_books` is the pre-existing (previously unused)
    # capability in rbac.py built for exactly this: demo-eligible
    # (`auth_or_demo_guard` stamps `token_payload={"role": "demo", ...}`
    # for a genuinely anonymous caller, so the real public `/performance`
    # page — confirmed via `frontend/src/routes/(public)/performance` —
    # keeps working unauthenticated) but excludes `partner`, matching
    # both the frontend's own `FALLBACK_CAPS` mirror (rbac.js) and the
    # fact that no per-account LP-linkage mechanism exists anywhere in
    # this codebase for `partner` — a partner's correctly-scoped view is
    # the units-based `/api/nav/me`, a completely separate surface.
    guards = [cap_guard("view_all_books")]
    path = "/api/positions"

    @get("/")
    async def get_positions(
        self,
        request: Request,
        fresh: bool = False,
        mode: Optional[str] = None,
        skip_ltp: bool = False,
    ) -> PositionsResponse:
        """Return positions.

        ?mode=paper — synthesized paper rows only (from filled AlgoOrder rows)
        ?mode=live  — broker-fetched rows only (current default behaviour)
        ?mode=both  — union of live + paper; each row carries a `mode` field
        ?skip_ltp=1 — force daily_book snapshot path even when a segment is
                     open (RefreshButton uses this during both-markets-closed
                     click so cash/margins refresh without a broker LTP fetch).
        (no param)  — same as 'live' for backward compatibility UNLESS an
                     active paper/sim session is running on a non-prod
                     branch (Sprint 23), in which case that engine's own
                     synthetic book is served automatically and tagged
                     `non_live_mode` — see `_resolve_auto_swap_mode()`.
                     Never fires when the caller passes an explicit
                     `?mode=` of any kind — those paths are unchanged.
        """
        # ── Automatic paper/sim swap (Sprint 23) ─────────────────────────────
        # Only when no explicit ?mode= was passed. Never touches the
        # route-level cache (`cache.py:get_or_fetch`, keyed "positions")
        # — _resolve_positions_source()/_fetch() are never called on
        # this branch, so a swapped response can neither read nor
        # populate that cache.
        if mode is None:
            auto_mode = await _resolve_auto_swap_mode()
            if auto_mode is not None:
                try:
                    import msgspec as _msc
                    if auto_mode == "paper":
                        resp = await _build_paper_positions_response()
                    else:
                        resp = await _build_sim_positions_response()
                    resp = _msc.structs.replace(resp, non_live_mode=auto_mode)
                    return await apply_scope_and_mask(resp, request)
                except Exception as e:
                    logger.error(f"Auto-swap ({auto_mode}) positions API error: {e}")
                    raise internal_http_error(e, context="positions")

        # ── Paper-only fast path ─────────────────────────────────────────────
        if mode == "paper":
            try:
                resp = await _build_paper_positions_response()
                # Set non_live_mode here too (not only on the automatic-swap
                # branch above) — EVERY row in an explicit ?mode=paper
                # response is synthetic, same as the auto-swap case, and
                # the frontend's publish-guard contract
                # (marketDataStores.svelte.js:shouldPublishPositionsRows)
                # is "non_live_mode means every row in THIS response is
                # fabricated" — it must hold for this path too, or a
                # caller of this pre-existing explicit opt-in would
                # publish fabricated LTPs into symbolStore under the
                # real tradingsymbol key. ?mode=both is deliberately NOT
                # tagged below — that response is a MIX of live and
                # paper rows, so "every row is synthetic" would be false.
                import msgspec as _msc
                resp = _msc.structs.replace(resp, non_live_mode="paper")
                return await apply_scope_and_mask(resp, request)
            except Exception as e:
                logger.error(f"Paper positions API error: {e}")
                raise internal_http_error(e, context="positions")

        try:
            resp = await _resolve_positions_source(request, fresh, skip_ltp)

            # ── mode=both — merge paper rows into the live response ─────────
            # Paper rows tagged mode='paper'; live rows default mode='live'.
            # Summary is recomputed over the combined set so totals are correct.
            if mode == "both":
                paper_resp = await _build_paper_positions_response()
                resp = merge_paper_into_live(resp, paper_resp)

            # Horizontal scoping + masking.
            # MUST run BEFORE masking — once accounts are masked to `ZG####`
            # the trader's assigned-account match can't run.
            # CRITICAL: apply_scope_and_mask uses msgspec.structs.replace so
            # the cached object reference is never mutated in place.
            return await apply_scope_and_mask(resp, request)
        except Exception as e:
            logger.error(f"Positions API error: {e}")
            if _is_broker_outage(e):
                raise HTTPException(
                    status_code=503,
                    detail="Broker (Kite) is temporarily unavailable. Try again shortly.",
                )
            raise internal_http_error(e, context="positions")

