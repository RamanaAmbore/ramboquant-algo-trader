"""Query/aggregation helpers behind get_pnl_by_account_month (the read-only history API).

Extracted verbatim from backend/api/algo/pnl_history.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations


def _pnl_ranked_latest_subquery(filters: list):
    """Shared window-function subquery — the ONE place the "latest
    pull_range_end wins, per (account, segment, symbol, expiry,
    pull_range_start)" dedup rule is implemented. `get_accumulated_pnl()`
    and `get_pnl_by_account_month()` both build on this exact subquery,
    so the dedup rule can never silently diverge between the two.

    Deliberately NOT `date_trunc('month', ...)` anywhere — this table's
    `pull_range_start` is already floored to the 1st of its calendar
    month by `sync_account()` for every `report_type='pnl'` row (see
    this module's own docstring / `get_accumulated_pnl()`'s docstring),
    so no separate month-bucketing SQL is needed, and this stays
    portable to the SQLite fixture this module's own tests run against
    (SQLite has no `date_trunc`).

    `filters` is the caller's own WHERE-condition list (already includes
    `T.report_type == "pnl"` and any `account`/`broker`/etc. filter) —
    this function adds nothing to it, just builds the ranked/latest
    subquery over whatever rows those filters admit."""
    from sqlalchemy import select, func, and_
    from backend.api.models import BrokerPnlHistory

    T = BrokerPnlHistory
    rn = func.row_number().over(
        partition_by=(T.account, T.segment, T.symbol, T.expiry, T.pull_range_start),
        order_by=(T.pull_range_end.desc(), T.updated_at.desc()),
    ).label("rn")

    ranked = (
        select(
            T.account, T.segment, T.instrument_type, T.symbol_root,
            T.symbol, T.expiry, T.pull_range_start, T.realized_pnl, rn,
        )
        .where(and_(*filters))
        .subquery()
    )
    return select(ranked).where(ranked.c.rn == 1).subquery()

def _pam_aggregate_rows(rows: list) -> "tuple[dict, dict, set, set]":
    """Builds the two combined/per-segment totals dicts from the raw
    `(account, segment, pull_range_start, total_pnl)` rows — pure, no
    DB access. Extracted from `get_pnl_by_account_month()` for the CC
    gate; the aggregation logic itself (and its "all_cells"/
    "all_cells_by_segment" docstring reasoning) is unchanged.

    Returns `(all_cells, all_cells_by_segment, available_accounts,
    available_months)`:
      - `all_cells`: `(account, month) -> every segment combined`. The
        pre-2026-11-28 shape, byte-identical — the default "Total" view
        reads straight from it, never recomputed differently.
      - `all_cells_by_segment`: `(account, segment, month) -> that one
        segment's own total`. Built from the exact same rows, so it can
        never disagree with `all_cells`' combined sum.
    """
    all_cells: dict = {}
    all_cells_by_segment: dict = {}
    available_accounts: set = set()
    available_months: set = set()
    for acct, seg, month_start, total in rows:
        if month_start is None:
            # A pnl row with no pull_range_start can't be bucketed into a
            # real calendar month — skip rather than fabricate a bucket.
            continue
        month_key = month_start.strftime("%Y-%m")
        total_f = float(total) if total is not None else 0.0
        key = (acct, month_key)
        all_cells[key] = all_cells.get(key, 0.0) + total_f
        if seg:
            seg_key = (acct, seg.strip().lower(), month_key)
            all_cells_by_segment[seg_key] = all_cells_by_segment.get(seg_key, 0.0) + total_f
        available_accounts.add(acct)
        available_months.add(month_key)
    return all_cells, all_cells_by_segment, available_accounts, available_months

def _pam_build_candidates(
    accounts: "list[str] | None", months: "list[str] | None",
) -> "tuple[set[str] | None, set[str] | None]":
    """Builds the account/month filter-candidate sets `cells` and
    `segment_cells` both narrow against. Pure, no DB access. Extracted
    from `get_pnl_by_account_month()` for the CC gate — unchanged
    double-mask-safe account matching (both the literal value and its
    `mask_account()`-translated form)."""
    from backend.shared.helpers.utils import mask_account

    account_candidates: "set[str] | None" = None
    if accounts:
        account_candidates = set()
        for a in accounts:
            if not a:
                continue
            account_candidates.add(a)
            try:
                account_candidates.add(mask_account(a))
            except Exception:
                pass

    month_candidates: "set[str] | None" = None
    if months:
        month_candidates = {m.strip() for m in months if m and m.strip()}

    return account_candidates, month_candidates

def _pam_filter_combined(
    all_cells: dict,
    account_candidates: "set[str] | None", month_candidates: "set[str] | None",
) -> "tuple[dict, dict, dict, float]":
    """Narrows the combined `all_cells` dict to the requested
    accounts/months and derives `month_totals`/`account_totals`/
    `grand_total` from the SAME filtered set — never independently
    recomputed. Pure, no DB access. Extracted from
    `get_pnl_by_account_month()` for the CC gate."""
    cells: dict = {}
    month_totals: dict = {}
    account_totals: dict = {}
    grand_total = 0.0
    for (acct, month_key), pnl in all_cells.items():
        if account_candidates is not None and acct not in account_candidates:
            continue
        if month_candidates is not None and month_key not in month_candidates:
            continue
        cells[(acct, month_key)] = pnl
        month_totals[month_key] = month_totals.get(month_key, 0.0) + pnl
        account_totals[acct] = account_totals.get(acct, 0.0) + pnl
        grand_total += pnl
    return cells, month_totals, account_totals, grand_total

def _pam_filter_segment_cells(
    all_cells_by_segment: dict,
    account_candidates: "set[str] | None", month_candidates: "set[str] | None",
) -> list:
    """Narrows the per-segment breakdown to the SAME accounts/months
    filter `_pam_filter_combined()` applies to the combined total — a
    segment cell for an account/month the operator has filtered out
    must not leak through just because this is a separate dict. Pure,
    no DB access. Extracted from `get_pnl_by_account_month()` for the
    CC gate."""
    segment_cells = []
    for (acct, seg, month_key), pnl in all_cells_by_segment.items():
        if account_candidates is not None and acct not in account_candidates:
            continue
        if month_candidates is not None and month_key not in month_candidates:
            continue
        segment_cells.append({
            "account": acct, "month": month_key, "segment": seg, "realized_pnl": pnl,
        })
    return segment_cells

def _pam_filter_segment_dict(
    all_cells_by_segment: dict,
    account_candidates: "set[str] | None", month_candidates: "set[str] | None",
) -> dict:
    """Same filter `_pam_filter_segment_cells()` applies, but returns a
    dict keyed `(account, segment, month)` for O(1) lookup instead of a
    flat list — needed by the per-segment Net computation
    (`_pam_build_segment_net_cells()`), which has to look up one exact
    segment's own Gross and Charges side by side. Pure, no DB access."""
    out: dict = {}
    for (acct, seg, month_key), pnl in all_cells_by_segment.items():
        if account_candidates is not None and acct not in account_candidates:
            continue
        if month_candidates is not None and month_key not in month_candidates:
            continue
        out[(acct, seg, month_key)] = pnl
    return out

def _pam_build_segment_net_cells(gross_by_segment: dict, charge_by_segment: dict) -> list:
    """Builds the flat `segment_net_cells` list — one entry per
    `(account, segment, month)` leaf that has BOTH a synced Gross figure
    (in `gross_by_segment`) AND a synced Charges figure (in
    `charge_by_segment`) for that exact leaf. Pure, no DB access.

    Deliberately leaf-level, never an all-or-nothing rule: a leaf here
    is already the finest grain (one segment, one account, one month),
    so there is nothing to partially sum the way the combined
    `net_month_totals`/`net_account_totals`/`grand_net_total` do across
    MULTIPLE accounts or months. A segment with Gross but no synced
    Charges simply has no entry here — the frontend renders that as
    '—', never a fabricated 0 and never a silent fallback to Gross."""
    segment_net_cells = []
    for (acct, seg, month_key), gross in gross_by_segment.items():
        charges = charge_by_segment.get((acct, seg, month_key))
        if charges is None:
            continue
        segment_net_cells.append({
            "account": acct, "month": month_key, "segment": seg,
            "realized_pnl": gross - charges,
        })
    return segment_net_cells

def _pam_all_or_nothing_totals(
    numerator_keys_by_group: "dict[str, set[str]]",
    charge_keys_by_group: "dict[str, set[str]]",
    charges_cells: dict, gross_totals: dict, *, key_order: "tuple[int, int]",
) -> "tuple[dict, dict]":
    """Shared all-or-nothing reducer for BOTH the month-level and
    account-level Charges/Net totals — one copy of the rule, so the two
    tiers can never silently apply it differently. Pure, no DB access.

    `numerator_keys_by_group`: e.g. `{month: {accounts with gross for
    that month}}` (or the account-keyed mirror). A group's total is
    populated ONLY when its whole gross-contributor set is already a
    subset of its charges-contributor set (`charge_keys_by_group`) —
    see `get_pnl_by_account_month()`'s own docstring for why a partial
    sum is refused here.

    `key_order` is `(group_index, other_index)` into the `(account,
    month)` cell-key tuple — `(1, 0)` for a month-keyed group (group is
    the month, `other` is the account) or `(0, 1)` for an account-keyed
    group — so this one function builds both tiers' totals dicts
    without a second, hand-duplicated copy for the other axis."""
    gi, oi = key_order
    charges_totals: dict = {}
    net_totals: dict = {}
    for group, contributors in numerator_keys_by_group.items():
        if not contributors:
            continue
        if not contributors <= charge_keys_by_group.get(group, set()):
            continue
        total_charges = 0.0
        for other in contributors:
            cell_key = (other, group) if gi == 1 else (group, other)
            total_charges += charges_cells[cell_key]
        charges_totals[group] = total_charges
        net_totals[group] = gross_totals[group] - total_charges
    return charges_totals, net_totals
