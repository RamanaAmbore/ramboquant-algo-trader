"""Fetch-phase helpers, realized-P&L resolvers and the per-account row builder
split out of `nav.py` (verbatim move, no behaviour change). `nav.py` re-exports
every name here; the patched/stateful entry points stay in `nav.py`.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Optional

from backend.api.algo.nav_frames import (
    _funds_from_df,
    _funds_kite_cash_from_df,
    _funds_null_cash_accounts,
    _positions_from_df,
    _positions_unrealised_only_from_df,
    _positions_realised_only_from_df,
    _positions_kite_mtm_from_df,
    _UNDERSTATED_TAG,
    _substitute_degraded_frames,
    _merge_accounts,
    _accumulate_by_account,
)

logger = logging.getLogger("backend.api.algo.nav")


def _recover_missing_margins_accounts(
    expected_accounts: Optional[list[str]], seen: set,
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]],
    kite_cash_by_account: Optional[dict[str, float]] = None,
) -> float:
    """Diff `expected_accounts` (every configured broker account) against
    `seen` (accounts that actually produced a margins row this phase) and
    attempt an LKG recovery for each gap.

    Exists because margins is the ONE broker-fetch shape where an
    account's contribution being silently absent is otherwise
    UNDETECTABLE by attrs alone. `_substitute_degraded_frames` (attrs-
    based) is fully reliable for margins in the SAME-process case
    (`RAMBOQ_USE_CONN_SERVICE` unset) — margins never passes through
    `_apply_backfill_to_list`'s concat, so per-account `fetch_failed`
    attrs survive intact. But under `RAMBOQ_USE_CONN_SERVICE=1` (prod),
    an empty `fetch_failed=True` per-account frame crosses the
    conn_service UDS boundary via `conn_sync.fetch_margins()`, and
    `DataFrame.attrs` is NOT guaranteed to survive that RPC
    serialization — this check is deliberately boundary-agnostic: it
    works from expected-vs-actual ACCOUNT PRESENCE instead of attrs, so
    it closes the gap regardless of whether attrs made it across. The
    `_peek("funds")` cached-closed-hours branch has the identical hole
    (a no-LKG account is simply absent from `cached_funds.rows`, with
    no `stale_accounts` entry either) — this helper covers both call
    sites.

    Every configured margins account always produces exactly one row on
    a healthy fetch (unlike positions/holdings, which can legitimately
    be flat/empty) — so "expected but never seen" unambiguously means a
    masked failure, never a legitimate empty state. No-op when
    `expected_accounts` is falsy (caller didn't resolve the account
    list — e.g. existing tests/call sites that predate this check).

    `kite_cash_by_account` (2026-12-03 fix — optional, additive):
    mutated in place with each recovered account's
    `_funds_kite_cash_from_df()` leg, the same LKG substitute frame
    `by_account` already uses, so a recovered account is not silently
    left out of the NEW Kite cash term either.
    """
    if not expected_accounts:
        return 0.0
    missing = sorted(set(expected_accounts) - seen - {"TOTAL"})
    if not missing:
        return 0.0
    from backend.brokers.broker_apis import _stale_substitute_frame
    total = 0.0
    for acct in missing:
        sub = _stale_substitute_frame("margins", acct)
        if sub.empty or sub.attrs.get("fetch_failed"):
            errors.append(
                f"{_UNDERSTATED_TAG}margins: {acct} missing from fetch result, "
                f"no last-known-good available"
            )
            continue
        chunk, accts = _funds_from_df(sub)
        total += chunk
        _merge_accounts(accounts_in, accts)
        if by_account is not None:
            _accumulate_by_account(sub, by_account, _funds_from_df)
        if kite_cash_by_account is not None:
            _accumulate_by_account(sub, kite_cash_by_account, _funds_kite_cash_from_df)
        errors.append(f"margins: {acct} degraded — served last-known-good")
    return total


def _fetch_funds_from_cache(
    cached_funds, accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]],
    expected_accounts: Optional[list[str]],
    kite_cash_by_account: Optional[dict[str, float]] = None,
) -> Optional[float]:
    """Extract cash_total from an already-cached FundsResponse (the
    closed-hours branch of `_fetch_funds_phase`). Returns None on any
    internal failure so the caller falls through to the live broker path
    — mirrors the original inline try/except exactly, just extracted to
    keep `_fetch_funds_phase`'s cyclomatic complexity under the project's
    D-grade gate.

    `kite_cash_by_account` (2026-12-03 fix — optional, additive):
    mutated in place with each account's `cash − option_premium` leg
    (the sign-flipped sibling of the `cash + option_premium` leg this
    function has always computed into `by_account`) — see
    `_funds_kite_cash_from_df()`'s own docstring for why the sign
    differs. `FundsRow.cash` is the schema name for raw Kite's
    `avail opening_balance` (see `routes/funds.py`'s `_COL_MAP`), so
    this is the exact same SOD figure, just via the already-built
    response row instead of a fresh DataFrame read.
    """
    try:
        total = 0.0
        accts: list[str] = []
        for row in (cached_funds.rows or []):
            acct = str(getattr(row, "account", "") or "")
            if acct == "TOTAL":
                continue
            _raw_cash = getattr(row, "cash", None)
            cash = float(_raw_cash or 0)
            premium = float(getattr(row, "option_premium", 0) or 0)
            total += cash + premium
            if acct:
                accts.append(acct)
                if by_account is not None:
                    by_account[acct] = by_account.get(acct, 0.0) + cash + premium
                if kite_cash_by_account is not None:
                    kite_cash_by_account[acct] = (
                        kite_cash_by_account.get(acct, 0.0) + cash - premium
                    )
                # 2026-10 audit fix — sibling to the broker-path check in
                # `_fetch_funds_from_broker`: a FundsRow.cash of None
                # (the missing-vs-zero convention — see CLAUDE.md) means
                # the cached route itself never resolved a cash figure
                # for this account, not a confirmed real ₹0. Deliberately
                # NOT applied to `premium` — see `_funds_null_cash_accounts`.
                if _raw_cash is None:
                    errors.append(
                        f"{_UNDERSTATED_TAG}funds: {acct} cash figure "
                        f"missing (cached)"
                    )
        _merge_accounts(accounts_in, accts)
        _stale_accts = getattr(cached_funds, "stale_accounts", None)
        if isinstance(_stale_accts, (list, tuple, set)) and _stale_accts:
            # The funds route already froze these accounts to its own LKG
            # (see funds.py's stale_since_map) — values above are real (if
            # slightly old). Surface it (informational only — NOT
            # `_UNDERSTATED_TAG`-prefixed) so write_nav_snapshot()'s note
            # captures the degradation without skipping the write (see
            # `_UNDERSTATED_TAG`'s docstring for why a "degraded but has
            # real values" entry never blocks, only a genuinely
            # understated one does).
            errors.append(
                "funds: stale (cached) for "
                + ", ".join(sorted(str(a) for a in _stale_accts))
            )
        total += _recover_missing_margins_accounts(
            expected_accounts, set(accts), accounts_in, errors, by_account,
            kite_cash_by_account,
        )
        return total
    except Exception as e:
        logger.warning(f"nav: cached funds extraction failed ({e}) — falling through to broker")
        return None


async def _fetch_funds_from_broker(
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]],
    expected_accounts: Optional[list[str]],
    kite_cash_by_account: Optional[dict[str, float]] = None,
) -> float:
    """Live broker margins fetch + LKG substitution + missing-account
    recovery. Extracted from `_fetch_funds_phase` to keep its own
    cyclomatic complexity under the project's D-grade gate.

    `kite_cash_by_account` (2026-12-03 fix — optional, additive): see
    `_funds_kite_cash_from_df()`'s own docstring.
    """
    from backend.brokers.broker_apis import fetch_margins
    try:
        funds_dfs = await asyncio.to_thread(fetch_margins)
        funds_dfs = _substitute_degraded_frames(funds_dfs, "margins", errors)
        total = 0.0
        # `attempted` (distinct from `seen`/`accts`, which only tracks
        # accounts that actually CONTRIBUTED a row) also counts an
        # account whose frame carries `attrs['account']` even when
        # EMPTY/failed — `_substitute_degraded_frames` already handled
        # and reported that shape, so `_recover_missing_margins_accounts`
        # must not re-flag it a second time. Only accounts with ZERO
        # trace anywhere (the UDS-attrs-lost shape) should reach the
        # recovery helper.
        attempted: set = set()
        for df in funds_dfs or []:
            _df_attrs = getattr(df, "attrs", {}) or {}
            if _df_attrs.get("account"):
                attempted.add(str(_df_attrs["account"]))
            chunk, accts = _funds_from_df(df)
            total += chunk
            attempted.update(accts)
            _merge_accounts(accounts_in, accts)
            if by_account is not None:
                _accumulate_by_account(df, by_account, _funds_from_df)
            if kite_cash_by_account is not None:
                _accumulate_by_account(df, kite_cash_by_account, _funds_kite_cash_from_df)
            # 2026-10 audit fix: `_funds_from_df` fills a missing cash
            # figure to 0.0 for arithmetic — tag it UNDERSTATED here so a
            # genuine broker-side gap (e.g. Dhan's sodLimit key absent
            # from a response that otherwise succeeded) defers the NAV
            # write instead of silently landing as a confirmed ₹0. See
            # `_funds_null_cash_accounts`'s docstring for why this is
            # scoped to cash only, not option_premium.
            for _null_acct in _funds_null_cash_accounts(df):
                errors.append(
                    f"{_UNDERSTATED_TAG}funds: {_null_acct} cash figure "
                    f"missing from broker response"
                )
        total += _recover_missing_margins_accounts(
            expected_accounts, attempted, accounts_in, errors, by_account,
            kite_cash_by_account,
        )
        return total
    except Exception as e:
        # Whole-leg failure (not a single account) — total is genuinely
        # understated (0.0), not merely degraded-but-frozen.
        errors.append(f"{_UNDERSTATED_TAG}funds: {e}")
        return 0.0


async def _fetch_positions_from_snapshot(
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]] = None,
    today_realised_by_account: Optional[dict[str, float]] = None,
    positions_mtm_v4_by_account: Optional[dict[str, float]] = None,
    kite_positions_mtm_by_account: Optional[dict[str, float]] = None,
) -> float:
    """Compute the v5 `unrealised_live` leg when every segment is closed,
    using the positions route SSOT. Delegates to _positions_snapshot() from
    positions.py — the exact same path GET /api/positions uses in its
    closed-hours branch. Sibling to `_fetch_holdings_from_snapshot`
    below; never calls the live broker.

    SSOT: converts `snap.rows` into a DataFrame and routes through the
    SAME `_positions_unrealised_only_from_df` / `_accumulate_by_account`
    the live-fetch branch uses, instead of re-deriving the
    `unrealised[qty!=0]` formula inline — a second, independently-
    maintained copy of that formula is exactly the drift risk
    `_accumulate_by_account`'s own docstring exists to rule out
    (`sum(by_account) == firm_total` by construction, not by convention).

    `today_realised_by_account` (v5, optional — added alongside
    `cumulative_realized_pnl`): when passed, mutated in place with each
    account's SAME-DAY-FULL-EXIT realised leg (`_positions_realised_only_from_df`
    — `realised` summed ONLY where `quantity == 0`, see that function's
    own docstring for why it is NOT the ungated leg) — this is the SAME
    df, so computing both legs here costs one extra vectorized pass,
    never a second broker/snapshot read. Feeds
    `_fetch_realized_pnl_phase()`'s fallback/freshness-gap addition.

    `positions_mtm_v4_by_account` (2026-11-30, operator-approved
    per-account formula fix — see nav.py's module docstring): when
    passed, mutated in place with each account's OLD v4 COMBINED
    positions leg (`_positions_from_df` — `unrealised[qty!=0] +
    realised`, UNCHANGED, never reimplemented a second time). This is
    the positions term `compute_firm_nav()` uses for every NON-KITE
    account (today: Dhan/Groww) — see `_nav_account_row()`'s own
    docstring for the exact per-account branch, keyed on broker
    identity since the 2026-12-03 Kite real-cash NAV fix (previously
    keyed on `broker_pnl_history` coverage — that framing is now
    stale; coverage no longer determines which formula any account
    uses).

    `kite_positions_mtm_by_account` (2026-12-03 fix — optional,
    additive): mutated in place with each account's
    `_positions_kite_mtm_from_df()` leg. Requires `tradingsymbol` and
    `last_price` on the synthetic frame below (added alongside `pnl`)
    so the closed-hours snapshot path classifies options vs. futures
    identically to the live-fetch branch — `PositionRow` (the snapshot
    schema) already carries all four fields.
    """
    from backend.api.routes.positions import _positions_snapshot
    import pandas as pd
    try:
        snap = await _positions_snapshot()
        if snap is None:
            errors.append("positions_snapshot: no snapshot available")
            return 0.0
        rows = snap.rows or []
        if not rows:
            return 0.0
        from backend.api.algo.nav_write_policy import stale_baseline_error
        _stale = stale_baseline_error("positions", getattr(snap, "as_of", "") or "")
        if _stale:
            errors.append(_stale)  # GAP-06: estimate, flagged, never blank
        df = pd.DataFrame([
            {
                "account": str(getattr(r, "account", "") or ""),
                "tradingsymbol": getattr(r, "tradingsymbol", "") or "",
                "quantity": getattr(r, "quantity", 0) or 0,
                "last_price": getattr(r, "last_price", 0) or 0,
                "unrealised": getattr(r, "unrealised", 0) or 0,
                "realised": getattr(r, "realised", 0) or 0,
                "pnl": getattr(r, "pnl", None),
                # `overnight_quantity`/`day_change_val` feed
                # `_kite_nonoption_term()`'s today-only-M2M branch for a
                # carried future — PositionRow carries both (no raw
                # `m2m` field on this schema; `day_change_val` is the
                # enriched, snapshot-persisted substitute).
                "overnight_quantity": getattr(r, "overnight_quantity", 0) or 0,
                "day_change_val": getattr(r, "day_change_val", None),
                # Broker m2m when the stored split is sound, else day P&L
                # (never None in a float column, which pandas turns into NaN).
                "m2m": getattr(r, "day_change_val", None)
                       if getattr(r, "m2m", None) is None else r.m2m,
            }
            for r in rows
        ])
        total, accts = _positions_unrealised_only_from_df(df)
        _merge_accounts(accounts_in, accts)
        if by_account is not None:
            _accumulate_by_account(df, by_account, _positions_unrealised_only_from_df)
        if today_realised_by_account is not None:
            _accumulate_by_account(df, today_realised_by_account, _positions_realised_only_from_df)
        if positions_mtm_v4_by_account is not None:
            _accumulate_by_account(df, positions_mtm_v4_by_account, _positions_from_df)
        if kite_positions_mtm_by_account is not None:
            _accumulate_by_account(df, kite_positions_mtm_by_account, _positions_kite_mtm_from_df)
        return total
    except Exception as exc:
        errors.append(f"{_UNDERSTATED_TAG}positions_snapshot: {exc}")
        return 0.0


async def _fetch_positions_phase(
    accounts_in: list[str], errors: list[str],
    by_account: Optional[dict[str, float]] = None,
    today_realised_by_account: Optional[dict[str, float]] = None,
    positions_mtm_v4_by_account: Optional[dict[str, float]] = None,
    kite_positions_mtm_by_account: Optional[dict[str, float]] = None,
) -> float:
    """Fetch positions data and return the v5 `unrealised_live` leg
    (OPEN positions only); mutates accounts_in and errors.

    Market-hours gate (2026-10-30 fix — this phase was the one leg of
    compute_firm_nav() missing the closed-hours branch its siblings
    `_fetch_funds_phase`/`_fetch_holdings_phase` already have, so every
    cache-miss on the PUBLIC, unauthenticated `/api/auth/firm-nav` route
    called the live broker regardless of day/hour — live-reported
    repeated kite.positions 502s on a closed Saturday). `_any_segment_open()`
    is used (not the NSE-only check `_fetch_holdings_phase` uses) because
    positions span both NSE and MCX. When closed, uses the positions
    route's own closed-hours snapshot and never falls through to the
    broker on a snapshot miss — operator: "it is not supposed to do any
    broker activity ... during market close hours."

    `by_account`, when passed, is mutated in place with each account's
    `unrealised_live` leg only (v5 — `unrealised[qty!=0]`, per
    `_positions_unrealised_only_from_df`). The `realised` leg that used to
    live here under v4 (`_positions_from_df`) is dropped from this
    return value entirely — see nav.py's module docstring. It is NOT
    lost for the same-day-full-exit case: `today_realised_by_account`,
    when passed, is mutated in place with the SAME dataframes'
    same-day-full-exit realised leg (`_positions_realised_only_from_df`
    — gated to `quantity == 0`, see that function's own docstring for
    why), feeding `_fetch_realized_pnl_phase()`'s `cumulative_realized_pnl`
    term.

    `positions_mtm_v4_by_account` (2026-11-30, operator-approved
    per-account formula fix): when passed, mutated in place with each
    account's OLD v4 COMBINED positions leg (`_positions_from_df`,
    unchanged) — see `_fetch_positions_from_snapshot()`'s own docstring
    for why this feeds `compute_firm_nav()`'s per-account v4 fallback.

    `kite_positions_mtm_by_account` (2026-12-03 fix — optional,
    additive): mutated in place with each account's
    `_positions_kite_mtm_from_df()` leg — see that function's own
    docstring. Threaded through both the closed-hours snapshot branch
    and the live-fetch branch below.
    """
    from backend.api.helpers.snapshot_gate import _any_segment_open

    mkt_open: bool = await asyncio.to_thread(_any_segment_open)
    if not mkt_open:
        return await _fetch_positions_from_snapshot(
            accounts_in, errors, by_account, today_realised_by_account,
            positions_mtm_v4_by_account, kite_positions_mtm_by_account,
        )

    from backend.brokers.broker_apis import fetch_positions
    try:
        pos_dfs = await asyncio.to_thread(fetch_positions)
        pos_dfs = _substitute_degraded_frames(pos_dfs, "positions", errors)
        total = 0.0
        for df in pos_dfs or []:
            chunk, accts = _positions_unrealised_only_from_df(df)
            total += chunk
            _merge_accounts(accounts_in, accts)
            if by_account is not None:
                _accumulate_by_account(df, by_account, _positions_unrealised_only_from_df)
            if today_realised_by_account is not None:
                _accumulate_by_account(df, today_realised_by_account, _positions_realised_only_from_df)
            if positions_mtm_v4_by_account is not None:
                _accumulate_by_account(df, positions_mtm_v4_by_account, _positions_from_df)
            if kite_positions_mtm_by_account is not None:
                _accumulate_by_account(df, kite_positions_mtm_by_account, _positions_kite_mtm_from_df)
        return total
    except Exception as e:
        errors.append(f"{_UNDERSTATED_TAG}positions: {e}")
        return 0.0


async def _resolve_net_cash_flows(account: str, as_of_date: date) -> float:
    """v5 forward-ready extension point for real investor capital
    deposit/withdrawal tracking. ALWAYS returns 0.0 today — there is no
    real deposit/withdrawal ledger data to read yet (confirmed via a live
    prod query of `broker_pnl_history`'s `report_type='ledger'` rows,
    2026-11-30: every row observed is a routine margin block/reversal,
    net-obligation/net-settlement voucher, or broker charge — NOT an LP
    capital deposit or withdrawal).

    IMPORTANT, honesty flag: the ledger DOES contain at least one row
    whose `raw_row->>'particulars'` reads "Funds auto-settled to the
    primary bank account ..." — a real CASH-LEAVING-THE-ACCOUNT event.
    This is a routine broker-side auto-settlement (money that was never
    "deployed" moving back to the linked bank account), not a
    discretionary LP capital withdrawal — but it IS a real cash flow this
    stub does not yet classify or account for. Do NOT read this
    docstring as "no cash-movement rows exist in the ledger"; read it as
    "no rows have been identified as INVESTOR CAPITAL flows, and no
    parsing/classification logic exists yet to tell the two apart."

    Future wiring point (NOT implemented here, deliberately — a
    FIFO-matching or ledger-classification engine is a separate feature
    with real accounting-correctness risk, out of scope for this
    change): `backend/api/models.py`'s `BrokerPnlHistory`
    (`report_type='ledger'`) rows, keyed by `account` (masked —
    `mask_account(account)`) and `trade_date` <= `as_of_date`, with
    `raw_row->>'particulars'` classified into "LP capital deposit" /
    "LP capital withdrawal" / "routine broker/settlement activity" (the
    auto-settlement row above would need a real operator decision on
    which bucket it belongs in). Async signature chosen (even though
    today's body does no I/O) so this function's call sites never need a
    signature change once that classification logic lands.

    Deliberately `float`, not `Decimal` — nav.py's existing convention
    (`_funds_from_df`, `_positions_from_df`, `_holdings_from_df`, etc.)
    is uniformly `float` throughout; introducing `Decimal` for only this
    one term would force every downstream `nav = ... + cash_flows_net`
    addition to either coerce types or risk a `TypeError`, for no
    present benefit (there is no real monetary value flowing through
    this term yet).
    """
    return 0.0


def _count_missing_trading_sessions(coverage_end: date, today: date) -> int:
    """Counts dates STRICTLY between `coverage_end` and `today`
    (exclusive of both ends) that are trading days — i.e. the number of
    real sessions `broker_pnl_history`'s coverage has not yet reached,
    EXCLUDING `today` itself (today's gap is always covered separately
    by `today_realised_by_account`'s fallback leg).

    Deliberately weekday-only (`is_trading_day(d)` called with NO
    `holiday_set`/`exchange`/`now` — see that function's own docstring:
    omitting all three keeps it a pure, synchronous, zero-I/O calendar
    check that never probes the broker). A real NSE/MCX holiday inside
    the gap is therefore still counted as a "missing session" here —
    a KNOWN, accepted imprecision (this under-reports the freshness as
    slightly better than it would be with the real holiday calendar,
    on the ~15 holiday-days/year this can occur), chosen over the much
    more common and more severe false-positive this replaces: a bare
    calendar-day subtraction flagged `_UNDERSTATED_TAG` on EVERY single
    Monday (and every day after a multi-day holiday break), even though
    no trading session was actually missed over a weekend. The
    direction of the remaining imprecision (count a holiday that never
    traded) matches this module's "never silently lose realized P&L"
    bias — it occasionally OVER-flags understated on a holiday rather
    than ever silently under-counting a genuine gap.
    """
    from backend.shared.helpers.date_time_utils import is_trading_day
    from datetime import timedelta

    count = 0
    d = coverage_end + timedelta(days=1)
    while d < today:
        if is_trading_day(d):
            count += 1
        d += timedelta(days=1)
    return count


def _rpp_colliding_masks(accounts_in: list[str], mask_account) -> set:
    """Builds the set of masked forms shared by 2+ distinct accounts in
    `accounts_in` this cycle — extracted from `_fetch_realized_pnl_phase`
    purely to keep that function's own cyclomatic complexity under the
    project's radon D-grade gate; no behaviour split from what that
    function's own docstring describes."""
    mask_counts: dict[str, int] = {}
    for acct in accounts_in:
        if not acct or acct == "TOTAL":
            continue
        try:
            m = mask_account(acct)
        except Exception:
            m = acct
        mask_counts[m] = mask_counts.get(m, 0) + 1
    return {m for m, n in mask_counts.items() if n > 1}


def _rpp_resolve_account_total(
    acct: str, today_leg: float, mask_account, colliding_masks: set,
    cumulative_by_mask: dict, latest_end_by_mask: dict, today: date,
    errors: list[str], coverage_query_failed: bool = False,
) -> "tuple[float, bool]":
    """Resolves ONE account's `cumulative_realized_pnl` contribution AND
    its `covered` boolean — extracted from `_fetch_realized_pnl_phase`'s
    per-account loop purely to keep that function's own cyclomatic
    complexity under the project's radon D-grade gate; no behaviour
    split from what that function's own docstring describes
    (covered/no-coverage/mask-collision/query-failure resolution, the
    freshness-gap understated tag).

    Returns `(value, covered)`. `value` is ALWAYS a correctly-computed
    informational figure, regardless of `covered` — it is what
    `compute_firm_nav()` writes into `by_account[acct]
    ["cumulative_realized_pnl"]` for display. `covered` itself is STILL
    computed and returned (feeds `_nav_account_row()`'s unused-but-kept
    parameter and the realized-pnl understated-flagging logic above),
    but it is NO LONGER what decides which formula drives that
    account's `nav` — since the 2026-12-03 Kite real-cash NAV fix, that
    is `_resolve_broker_kind_for_account()` alone (see nav.py's module
    docstring's "Kite real-cash NAV fix" section for why).

    2026-11-30 (operator-approved): the "no broker_pnl_history coverage"
    case — a genuine, deliberate, currently-permanent per-account state
    for any broker with no historical P&L sync (today: Dhan/Groww) — no
    longer appends an `_UNDERSTATED_TAG` entry. An earlier version of
    this function flagged it every cycle, which permanently disabled
    `write_nav_snapshot()`'s never-poison-a-clean-row freeze for any firm
    with an uncovered broker — this was a real defect in that earlier
    version, not the deliberate behaviour. A GENUINE ambiguity (mask
    collision) or a GENUINE transient failure (the coverage query itself
    raised this cycle) still gets flagged — see the two branches below.
    """
    try:
        masked = mask_account(acct)
    except Exception:
        masked = acct

    if masked in colliding_masks:
        # Genuine ambiguity, not a deliberate per-broker choice — two
        # distinct accounts share one masked form this cycle, so a
        # broker_pnl_history row cannot be safely attributed to either.
        # Falls back to the v4 formula (via `covered=False`) exactly
        # like "no coverage" below, but IS flagged — this is a real,
        # if rare, data-integrity gap that should self-resolve once the
        # account-mask registry is populated.
        errors.append(
            f"{_UNDERSTATED_TAG}realized_pnl: {acct} shares an identical "
            f"masked account form with another active account (mask "
            f"registry not populated this cycle) — only today's realized "
            f"P&L is included; prior realized gains/losses are not "
            f"reflected in cumulative_realized_pnl"
        )
        return today_leg, False

    if masked not in cumulative_by_mask:
        if coverage_query_failed:
            # The coverage query itself raised this cycle — a genuine,
            # transient fetch failure (see `_fetch_pnl_coverage()`'s own
            # docstring for the `None`-vs-`{}` distinction). Flagged,
            # unlike the deliberate "no coverage at all" case below.
            errors.append(
                f"{_UNDERSTATED_TAG}realized_pnl: {acct} broker_pnl_history "
                f"coverage query failed this cycle — only today's realized "
                f"P&L is included; prior realized gains/losses are not "
                f"reflected in cumulative_realized_pnl"
            )
        # else: no broker_pnl_history coverage at all for this account —
        # the deliberate, equally-valid v4-fallback formula choice (see
        # nav.py's module docstring). Never flagged understated for this
        # reason alone.
        return today_leg, False

    base = cumulative_by_mask[masked]
    max_end = latest_end_by_mask.get(masked)
    if max_end is not None and max_end >= today:
        return base, True

    if max_end is not None:
        missing_sessions = _count_missing_trading_sessions(max_end, today)
        if missing_sessions > 0:
            errors.append(
                f"{_UNDERSTATED_TAG}realized_pnl: {acct} broker_pnl_history "
                f"coverage ends {max_end.isoformat()}, {missing_sessions} "
                f"trading session(s) between then and today are not yet "
                f"synced and are not reflected in NAV"
            )
    return base + today_leg, True


def _nav_account_row(
    acct: str, cash: float, unrealised_live: float, holdings_mtm: float,
    cumulative_realized_pnl: float, cash_flows_net: float,
    positions_mtm_v4: float, covered: bool,
    broker_kind: str = "kite",
    kite_cash: float = 0.0, kite_positions_mtm: float = 0.0,
) -> dict:
    """Builds ONE account's `by_account` row — extracted from
    `compute_firm_nav()` purely to keep that function's own cyclomatic
    complexity under the project's radon D-grade gate.

    2026-12-03 (Kite real-cash NAV fix — see nav.py module docstring's
    "Kite real-cash NAV fix" section for the full defect and live
    before/after numbers; SUPERSEDES the 2026-11-30 `covered`-keyed
    branch below for which FORMULA drives `nav` — `covered` is kept as
    a parameter purely because `compute_firm_nav()` still needs it for
    the UNRELATED realized-pnl understated-flagging logic, and the
    `"v5"` tag string is UNCHANGED so existing route/test consumers
    that branch on it need no change):

      - `broker_kind == "kite"` → `holdings_mtm + kite_positions_mtm +
        kite_cash`, where `kite_cash` is
        `_funds_kite_cash_from_df()`'s `opening_balance −
        option_premium` and `kite_positions_mtm` is
        `_positions_kite_mtm_from_df()`'s per-row classified leg
        (`quantity × last_price` for options, `pnl` ungated for
        everything else). `cumulative_realized_pnl`/`cash_flows_net`
        no longer drive `nav` for ANY account — see the module
        docstring for why relying on the Console-synced
        `cumulative_realized_pnl` figure in place of real cash was
        Defect A. Tagged `"v5"` (string unchanged; its MEANING changed).
      - `broker_kind != "kite"` (today: Dhan/Groww) → UNCHANGED, the
        exact pre-fix v4 formula, verbatim: `cash + positions_mtm_v4 +
        holdings_mtm`, where `positions_mtm_v4` is
        `_positions_from_df`'s `unrealised[qty!=0] + realised`
        (ungated) combined leg. Tagged `"v4_fallback"`.

    Every informational field (`cash`, `pos_m2m`=`unrealised_live`,
    `holdings_mtm`, `cumulative_realized_pnl`, `cash_flows_net`) is
    returned UNCONDITIONALLY, regardless of branch — an operator
    inspecting `by_account` can see every component either way; only
    the final `nav` value (and the `nav_formula` tag) differ by branch.

    `nav_cash`/`nav_positions` (2026-12-04 addition, coordinator-
    requested decomposition): the EXACT two terms THIS row's own `nav`
    was actually built from, broker-agnostic by name so a consumer can
    always verify `nav == nav_cash + nav_positions + holdings_mtm`
    without branching on `nav_formula` itself — for a Kite row these
    ARE `kite_cash`/`kite_positions_mtm`; for a non-Kite row they ARE
    `cash`/`positions_mtm_v4`. Unlike `cash`/`pos_m2m` above (which stay
    fixed informational aggregates regardless of branch, so a Kite
    row's `cash`/`pos_m2m` deliberately do NOT sum to `nav` — see those
    fields' own docstrings), `nav_cash`/`nav_positions` DO always sum to
    `nav` alongside `holdings_mtm`, by construction.
    """
    if broker_kind == "kite":
        nav_cash = kite_cash
        nav_positions = kite_positions_mtm
        formula = "v5"
    else:
        nav_cash = cash
        nav_positions = positions_mtm_v4
        formula = "v4_fallback"
    nav_value = holdings_mtm + nav_positions + nav_cash
    return {
        "cash": round(cash, 2),
        "pos_m2m": round(unrealised_live, 2),
        "holdings_mtm": round(holdings_mtm, 2),
        "cumulative_realized_pnl": round(cumulative_realized_pnl, 2),
        "cash_flows_net": round(cash_flows_net, 2),
        "nav": round(nav_value, 2),
        "nav_formula": formula,
        "nav_cash": round(nav_cash, 2),
        "nav_positions": round(nav_positions, 2),
    }


def _nav_target_is_trading_day(target: date) -> bool:
    """True when any segment has a session on SESSION date `target`.

    Calendar-driven via `exchange_clock.is_trading_day_today(for_date=...)`
    (weekday filter + holiday/special-session date overrides). Fails OPEN
    (True) on an empty schedule cache or any error, so an unknown calendar
    never changes the pre-existing write policy.
    """
    try:
        from backend.api.helpers.exchange_clock import is_trading_day_today
        return bool(is_trading_day_today(for_date=target))
    except Exception:
        return True


async def _nav_carry_forward_row(target: date, snap: dict) -> Optional[dict]:
    """Non-trading-day fallback for an UNDERSTATED compute (2026-12-21).

    A weekend/holiday has no session of its own, so its NAV is by
    definition the last trading day's. When the live compute is
    understated (cold funds cache, no last-known-good) persist a
    CARRY-FORWARD of the most recent good `nav_daily` row instead of a
    wrong "cash 0" figure. Never touches an existing row for `target`;
    never copies a row that is itself understated/forced. Returns the
    carried values (a `snap` overlay) or None when there is no good prior
    row (caller then falls back to the pre-existing policy).
    """
    from sqlalchemy import select, or_
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from backend.api.database import async_session
    from backend.api.models import NavDaily

    async with async_session() as s:
        existing = await s.scalar(
            select(NavDaily).where(NavDaily.as_of_date == target)
        )
        if existing is not None:
            logger.warning(
                f"nav_daily: carry-forward skipped for {target.isoformat()} "
                f"- a row already exists; left untouched"
            )
            src = existing
            wrote = False
        else:
            src = await s.scalar(
                select(NavDaily)
                .where(
                    NavDaily.as_of_date < target,
                    or_(NavDaily.note.is_(None),
                        ~NavDaily.note.like("%UNDERSTATED%")),
                )
                .order_by(NavDaily.as_of_date.desc()).limit(1)
            )
            if src is None:
                return None
            reason = " | ".join(snap.get("understated") or [])[:200]
            note = (f"carry-forward of {src.as_of_date.isoformat()} NAV "
                    f"(non-trading day; live compute understated: {reason})")
            await s.execute(
                pg_insert(NavDaily).values(
                    as_of_date=target, nav=src.nav, cash_total=src.cash_total,
                    positions_mtm=src.positions_mtm,
                    holdings_mtm=src.holdings_mtm,
                    accounts_snapshot=src.accounts_snapshot or [], note=note,
                ).on_conflict_do_nothing(index_elements=["as_of_date"])
            )
            await s.commit()
            wrote = True
    if wrote:
        logger.info(
            f"nav_daily: non-trading day {target.isoformat()} - carried "
            f"forward NAV Rs {float(src.nav):,.0f} from "
            f"{src.as_of_date.isoformat()} instead of an understated write"
        )
    return {
        "nav": float(src.nav), "cash_total": float(src.cash_total),
        "positions_mtm": float(src.positions_mtm),
        "holdings_mtm": float(src.holdings_mtm),
        "carried_forward": True,
    }


async def _nav_carry_forward_if_closed(target: date, snap: dict) -> Optional[dict]:
    """Carry-forward overlay when `snap` is understated AND `target` has no
    trading session; None otherwise (caller keeps its normal policy)."""
    if not snap.get("understated") or _nav_target_is_trading_day(target):
        return None
    return await _nav_carry_forward_row(target, snap)
