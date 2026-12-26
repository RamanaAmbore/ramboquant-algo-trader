"""Pure helper functions extracted from positions.py to reduce cyclomatic complexity.

Three groups:
  1. build_summary_from_rows  — shared summary builder (was duplicated 3×)
  2. Snapshot helpers         — extract_snapshot_extras, resolve_snapshot_day_pnl,
                                build_snapshot_row  (_positions_snapshot seams)
  3. Response shaping         — apply_scope_and_mask, merge_paper_into_live
                                (get_positions seams)
"""

from __future__ import annotations


import msgspec

from backend.api.auth_guard import should_mask_accounts
from backend.api.rbac import (
    normalise_role,
    resolve_role_from_connection,
    user_scope_for_connection,
)
from backend.api.schemas import (
    PositionRow, PositionsResponse, PositionsSummaryRow, PositionsSymbolSummaryRow,
)
from backend.shared.helpers.utils import mask_account
from backend.api.routes.positions_snapshot_rows import (  # noqa: F401  (re-exported)
    _resolve_previous_close,
    _resolve_prev_settlement_pnl,
    _parse_overnight_qty,
    _payload_qty_unit_factor,
    _parse_payload_num,
    _compute_snapshot_day_pnl,
    _row_baseline_diff_day_pnl,
    extract_snapshot_extras,
    resolve_snapshot_day_pnl,
    resolve_snapshot_day_pct,
    build_snapshot_position_row,
    extract_snapshot_product,
    _snapshot_overnight_contracts,
    _should_rebase_snapshot_baseline,
    build_row_from_snapshot_raw,
)


def build_summary_from_rows(
    rows: list[PositionRow],
) -> list[PositionsSummaryRow]:
    """Aggregate per-account sums + TOTAL row from a list of PositionRow structs.

    `day_change_val` here is the baseline-diff Day P&L SSOT
    (`pnl_math.baseline_diff_day_pnl`) — current total profit minus
    base_pnl (yesterday's daily_book.total_pnl) — summed per account, NOT
    a sum of the legacy per-row `day_change_val` field (which is kept on
    PositionRow for diagnostics only, per the Day P&L / Exp P&L redesign).

    `day_prev_val` = Σ |close_price × quantity| per account (denominator for
    day_change_percentage).  This matches the polars expression used by _fetch()
    so the two paths never diverge.
    """
    pnl_by_account: dict[str, float] = {}
    dcv_by_account: dict[str, float] = {}
    prev_by_account: dict[str, float] = {}

    for row in rows:
        acct = row.account
        pnl_by_account[acct]  = pnl_by_account.get(acct, 0.0) + row.pnl
        dcv_by_account[acct]  = dcv_by_account.get(acct, 0.0) + _row_baseline_diff_day_pnl(row)
        prev_by_account[acct] = (
            prev_by_account.get(acct, 0.0)
            + abs(row.prev_close * row.quantity)
        )

    summary: list[PositionsSummaryRow] = []
    total_pnl_sum = 0.0
    total_dcv_sum = 0.0
    for acct, pnl_sum in pnl_by_account.items():
        dcv_sum  = dcv_by_account.get(acct, 0.0)
        prev_sum = prev_by_account.get(acct, 0.0)
        pct = dcv_sum / prev_sum * 100.0 if prev_sum else 0.0
        summary.append(PositionsSummaryRow(
            account=acct,
            pnl=pnl_sum,
            day_change_val=dcv_sum,
            day_change_percentage=pct,
            day_prev_val=prev_sum,
        ))
        total_pnl_sum += pnl_sum
        total_dcv_sum += dcv_sum

    total_prev = sum(prev_by_account.values())
    summary.append(PositionsSummaryRow(
        account="TOTAL",
        pnl=total_pnl_sum,
        day_change_val=total_dcv_sum,
        day_change_percentage=(
            total_dcv_sum / total_prev * 100.0 if total_prev else 0.0
        ),
        day_prev_val=total_prev,
    ))
    return summary


def build_symbol_summary_from_rows(
    rows: list[PositionRow],
) -> list[PositionsSymbolSummaryRow]:
    """Aggregate per-symbol (across accounts) sums + TOTAL row from a list of
    PositionRow structs. Parallel rollup to `build_summary_from_rows`, grouped
    by `tradingsymbol` instead of `account`. Same baseline-diff Day P&L SSOT.
    """
    pnl_by_symbol: dict[str, float] = {}
    dcv_by_symbol: dict[str, float] = {}
    prev_by_symbol: dict[str, float] = {}

    for row in rows:
        sym = row.tradingsymbol
        pnl_by_symbol[sym]  = pnl_by_symbol.get(sym, 0.0) + row.pnl
        dcv_by_symbol[sym]  = dcv_by_symbol.get(sym, 0.0) + _row_baseline_diff_day_pnl(row)
        prev_by_symbol[sym] = (
            prev_by_symbol.get(sym, 0.0)
            + abs(row.prev_close * row.quantity)
        )

    summary: list[PositionsSymbolSummaryRow] = []
    total_pnl_sum = 0.0
    total_dcv_sum = 0.0
    for sym, pnl_sum in pnl_by_symbol.items():
        dcv_sum  = dcv_by_symbol.get(sym, 0.0)
        prev_sum = prev_by_symbol.get(sym, 0.0)
        pct = dcv_sum / prev_sum * 100.0 if prev_sum else 0.0
        summary.append(PositionsSymbolSummaryRow(
            tradingsymbol=sym,
            pnl=pnl_sum,
            day_change_val=dcv_sum,
            day_change_percentage=pct,
            day_prev_val=prev_sum,
        ))
        total_pnl_sum += pnl_sum
        total_dcv_sum += dcv_sum

    total_prev = sum(prev_by_symbol.values())
    summary.append(PositionsSymbolSummaryRow(
        tradingsymbol="TOTAL",
        pnl=total_pnl_sum,
        day_change_val=total_dcv_sum,
        day_change_percentage=(
            total_dcv_sum / total_prev * 100.0 if total_prev else 0.0
        ),
        day_prev_val=total_prev,
    ))
    return summary


# ---------------------------------------------------------------------------
# 3. Response shaping (get_positions seams)
# ---------------------------------------------------------------------------

async def _apply_trader_scope(
    resp: PositionsResponse,
    request: object,
) -> PositionsResponse:
    """Narrow `resp` to only the accounts the trader role is allowed to see.

    RBAC Wave 1 / W6 re-verification fix (2026-12-06): this function was
    dead code until the controller-level guard started populating
    `token_payload`/role for real (see `PositionsController`'s own
    comment). Once it started running, `summary` was filtering the
    PRE-EXISTING `resp.summary` list — which already carries ONE
    firm-wide TOTAL row built from EVERY account's rows
    (`build_summary_from_rows`) — and keeping that `account == "TOTAL"`
    row verbatim. That leaked every other (out-of-scope) account's
    P&L/day-change into a trader-scoped response's TOTAL row, right next
    to their own correctly-scoped per-account rows. `symbol_summary` was
    already correctly REBUILT from `scoped_rows` (not filtered) just
    below — `summary` must get the identical treatment.
    """
    allowed, _ = await user_scope_for_connection(request)
    allowed_set = {str(a).upper() for a in (allowed or [])}
    scoped_rows = [r for r in resp.rows
                   if str(getattr(r, "account", "")).upper() in allowed_set]
    # summary + symbol_summary both aggregate ACROSS accounts (summary's
    # own TOTAL row sums every account) — both must be REBUILT from the
    # scoped rows, never filtered from the pre-existing (firm-wide) list,
    # or a trader would see other accounts' contributions baked into the
    # TOTAL/symbol totals.
    return msgspec.structs.replace(
        resp,
        rows=scoped_rows,
        summary=build_summary_from_rows(scoped_rows),  # type: ignore[arg-type]
        symbol_summary=build_symbol_summary_from_rows(scoped_rows),  # type: ignore[arg-type]
        # stale_accounts carries raw account codes — must be scoped the
        # same way as rows/summary, or a trader-scoped session leaks
        # unmasked codes for accounts it can't otherwise see (and the
        # frontend's per-root freshness trust check in pageLoad.js
        # intersects staleAccounts against the caller's own relevant
        # accounts — an out-of-scope code there is pure leakage, not
        # useful signal).
        stale_accounts=[a for a in resp.stale_accounts
                         if str(a).upper() in allowed_set],
        # `theoretical_daily_loss` is a FIRM-WIDE (all-accounts) aggregate
        # — `agent_engine.get_live_theoretical_daily_loss()` has no
        # per-account breakdown at all. Passing it through unscoped would
        # leak every other account's F&O book's theoretical move to a
        # trader confined to a subset of accounts, right next to their
        # own correctly-scoped Day P&L. There is no correct way to narrow
        # it to `allowed_set`, so — per this codebase's missing-vs-zero
        # convention — it is always `None` for a trader-scoped response,
        # never a fabricated 0 and never the unscoped firm-wide value.
        theoretical_daily_loss=None,
    )


def _apply_account_mask(resp: PositionsResponse) -> PositionsResponse:
    """Mask account identifiers for non-admin callers."""
    def _mask(row: object) -> object:
        return msgspec.structs.replace(row, account=mask_account(row.account))  # type: ignore[attr-defined]

    return msgspec.structs.replace(
        resp,
        rows=[_mask(r) for r in resp.rows],
        summary=[_mask(s) for s in resp.summary],
        # Mask stale_accounts too — same rows/summary treatment.
        # `mask_account`'s UNREGISTERED fallback (_scalar_mask — used
        # whenever register_accounts() hasn't disambiguated a same-
        # prefix pair yet in this process) collides same-prefix accounts
        # (e.g. DH6847 / DH3747 both -> "DH####"); once register_accounts
        # has run, the ordinal disambiguator (D1####/D2####) keeps them
        # apart. In the collision window a masked session can't always
        # tell WHICH of two same-prefix accounts is stale, only that one
        # of them is. This is intentionally conservative (a masked
        # session may distrust a root it didn't strictly need to) rather
        # than a safety regression — documented here so it's not a
        # surprise later.
        stale_accounts=sorted({mask_account(a) for a in resp.stale_accounts}),
    )


async def apply_scope_and_mask(
    resp: PositionsResponse,
    request: object,
) -> PositionsResponse:
    """Apply trader-role account scoping then admin/non-admin account masking.

    IMPORTANT: always builds new lists via msgspec.structs.replace so the
    cached PositionsResponse object is never mutated in place (the cache
    returns the same object reference across requests — mutation would
    poison subsequent callers).

    Returns a possibly-narrowed / masked PositionsResponse.
    """
    role = normalise_role(resolve_role_from_connection(request))
    if role == "trader":
        resp = await _apply_trader_scope(resp, request)
    from backend.api.helpers.leg_key import stamp_leg_keys
    resp = stamp_leg_keys(resp)  # #126: plan join key, set before the account is masked
    if should_mask_accounts(request):
        resp = _apply_account_mask(resp)
    return resp


def _is_broker_outage(err: Exception) -> bool:
    """Detect Kite (Zerodha) upstream HTTP gateway errors.

    Returns True when the error message contains any of the well-known
    upstream-gateway strings.  Used as a guard before falling back to a
    stale snapshot so transient 502/503/504 conditions don't surface blank
    data to the frontend.

    SSOT: imported by positions.py, holdings.py, and funds.py — do NOT
    define locally in those modules.
    """
    s = str(err).lower()
    return any(needle in s for needle in (
        "bad gateway", "502", "503", "504",
        "service unavailable", "gateway timeout",
    ))


def merge_paper_into_live(
    live_resp: PositionsResponse,
    paper_resp: PositionsResponse,
) -> PositionsResponse:
    """Union live + paper rows and recompute summary over the merged set.

    Live rows are tagged mode='live'; paper rows already carry mode='paper'.
    Returns a new PositionsResponse (does not mutate either input).
    """
    if not paper_resp.rows:
        return live_resp

    live_rows_tagged = [
        msgspec.structs.replace(r, mode="live") for r in live_resp.rows
    ]
    merged_rows = live_rows_tagged + list(paper_resp.rows)
    merged_summary = build_summary_from_rows(merged_rows)  # type: ignore[arg-type]
    merged_symbol_summary = build_symbol_summary_from_rows(merged_rows)  # type: ignore[arg-type]
    return msgspec.structs.replace(
        live_resp,
        rows=merged_rows,
        summary=merged_summary,
        symbol_summary=merged_symbol_summary,
    )
