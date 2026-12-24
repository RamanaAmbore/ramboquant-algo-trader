"""Broker-agnostic P&L/trade history row shaping + accumulation.

Extracted (2026-11-28) out of `scripts/kite_console_pnl_sync.py` so that
`scripts/dhan_pnl_sync.py` no longer has to import its shared row-building
and accumulation functions from the Kite-specific scraper script. This
module has NO Playwright, NO browser automation, and NO Kite-Console-page
scraping logic — it is pure row-shaping (`build_sync_row`/`build_dedup_key`)
plus the async DB upsert (`ingest_rows`) and the read-side accumulation
query (`get_accumulated_pnl`), all operating on the `BrokerPnlHistory`
table (renamed from `KiteConsolePnlSync`/`kite_console_pnl_sync` in the
same change — see that model's own docstring in `backend/api/models.py`
for the full table/row-shape design).

`scripts/kite_console_pnl_sync.py` imports every function below and
re-exports them under its own module namespace (`from
backend.api.algo.pnl_history import ...`), so every existing
`from scripts.kite_console_pnl_sync import build_sync_row` /
`ingest_rows` / `build_dedup_key` / `get_accumulated_pnl` call site, and
every existing `patch("scripts.kite_console_pnl_sync.<name>", ...)` test
mock, keeps working unchanged — Python binds a `from X import Y` name
into the IMPORTING module's own namespace, so a function living inside
`scripts/kite_console_pnl_sync.py`'s namespace (e.g. `build_ledger_sync_row`,
which stays there — it is ledger-specific and not part of this extraction)
can still call `build_sync_row`/`build_dedup_key` through a plain global
lookup exactly as before, because those names ARE present in that
module's globals too, just bound via import instead of `def`.

`scripts/dhan_pnl_sync.py` imports `ingest_rows` directly from THIS module
(not from `scripts.kite_console_pnl_sync`) — the one piece the audit that
led to this change called out specifically ("Dhan importing from Kite's
script"). It still imports the genuinely Kite-Console-scraper-specific
helpers (`alert_critical`, `alert_pnl_reconciliation_disagreement`,
`build_ledger_sync_row`, `chunk_by_calendar_month`, `ingest_ledger_rows`,
`validate_ledger_rows`, `ReportValidationError`) from
`scripts.kite_console_pnl_sync` — those were not named by the task that
produced this change and are not required for correctness here; moving
them is a separate, independent decision.

SCOPE NOTE (2026-11-28): this table/model rename, and the `broker` kwarg
on `get_accumulated_pnl()` below, cover Kite and Dhan only, per explicit
operator scope confirmation. Groww is deliberately excluded — do not add
Groww-specific filtering/logic here. `broker` is left as a plain string
rather than a `Literal["kite", "dhan"]` so a future Groww addition needs
no second migration/signature change, but no Groww value is validated or
special-cased today.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING

from backend.api.algo.pnl_history_rows import (  # noqa: F401
    _derive_expiry_from_symbol,
    _fill_fields_for_row,
    _parse_date_cell,
    _parse_float_cell,
    build_dedup_key,
    build_pnl_derived_sync_row,
    build_pnl_summary_sync_row,
    classify_instrument,
)
from backend.api.algo.pnl_history_dhan import (  # noqa: F401
    DhanFifoGroupResult,
    _DHAN_DERIVATIVE_CUSTOM_SYMBOL_RE,
    _DHAN_NO_EXPIRY_SENTINEL,
    _dhan_build_contract_meta,
    _dhan_contract_expiry,
    _dhan_default_opening_lot_lookup,
    _dhan_default_spot_lookup,
    _dhan_exchange_time,
    _dhan_fifo_replay_trades,
    _dhan_group_tradebook_rows,
    _dhan_instrument_classify,
    _dhan_option_intrinsic_value,
    _dhan_security_key,
    _dhan_settle_group_at_expiry,
    _dhan_underlying_root,
    _fetch_dhan_tradebook_rows_raw,
    _fifo_process_dhan_group,
    _opposite_sign,
)
from backend.api.algo.pnl_history_queries import (  # noqa: F401
    _pam_aggregate_rows,
    _pam_all_or_nothing_totals,
    _pam_build_candidates,
    _pam_build_segment_net_cells,
    _pam_filter_combined,
    _pam_filter_segment_cells,
    _pam_filter_segment_dict,
    _pnl_ranked_latest_subquery,
)

if TYPE_CHECKING:  # pragma: no cover - import-cycle-free type hints only
    pass


# ---------------------------------------------------------------------------
# Instrument classification (pure, no I/O) — reuses derivatives.py's
# existing F&O symbol parser, never a bespoke regex.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Ingestion (pure dedup-key/row-building + the async upsert)
# ---------------------------------------------------------------------------


def build_sync_row(masked_account: str, segment: str, report_type: str, row: dict, *,
                    pull_start: "date | None" = None,
                    pull_end: "date | None" = None,
                    broker: str = "kite") -> dict:
    """Builds one `broker_pnl_history` row payload from one parsed
    report row. Pure — no DB/session access.

    `broker` (added 2026-11-27, default `"kite"` so every pre-existing
    call site in `scripts/kite_console_pnl_sync.py` is byte-identical)
    — reused by `scripts/dhan_pnl_sync.py` to write `broker='dhan'` rows
    into the same table/row-shape, after mapping its own broker-specific
    response fields into this function's Kite-CSV-shaped `row` dict
    first (see that script's own field-mapping docstring)."""
    symbol = row.get("symbol")
    trade_date = _parse_date_cell(row.get("trade_date"))
    expiry = _derive_expiry_from_symbol(symbol)
    instrument_type, symbol_root = classify_instrument(symbol)
    trade_id = (row.get("trade_id") or "").strip() or None
    order_id = (row.get("order_id") or "").strip() or None
    exchange = (row.get("exchange") or "").strip().upper() or None
    qty = _parse_float_cell(row.get("quantity"))
    price = _parse_float_cell(row.get("price"))
    trade_type = (row.get("trade_type") or "").strip().upper()
    fill_fields = _fill_fields_for_row(report_type, row, qty, price, trade_type)
    return {
        "broker": broker,
        "account": masked_account,
        "segment": segment,
        "report_type": report_type,
        "dedup_key": build_dedup_key(report_type, row=row, pull_start=pull_start, pull_end=pull_end),
        "symbol": symbol,
        "exchange": exchange,
        "instrument_type": instrument_type,
        "symbol_root": symbol_root,
        "expiry": expiry,
        "trade_date": trade_date,
        "trade_id": trade_id,
        "order_id": order_id,
        "pull_range_start": pull_start,
        "pull_range_end": pull_end,
        **fill_fields,
        "raw_row": row,
        "updated_at": datetime.now(timezone.utc),
    }


async def ingest_rows(session, masked_account: str, segment: str, report_type: str,
                       rows: "list[dict]", *, pull_start: "date | None" = None,
                       pull_end: "date | None" = None,
                       broker: str = "kite") -> int:
    """Idempotent upsert of parsed report rows into `broker_pnl_history`
    — `ON CONFLICT (account, report_type, dedup_key) DO UPDATE`, mirroring
    this codebase's existing UPSERT-on-conflict convention (see
    `daily_snapshot.py`). Re-ingesting an overlapping pull never creates a
    duplicate row for the same real trade/aggregate.

    `broker` (added 2026-11-27, default `"kite"`) — see `build_sync_row()`'s
    own docstring. Deliberately NOT in `update_cols` below: `broker` can
    never legitimately change for an already-existing `(account,
    report_type, dedup_key)` row (the masked `account` form alone already
    disambiguates Kite from Dhan — different broker-letter mask prefix,
    see `BrokerPnlHistory.broker`'s own model-column comment), so there
    is nothing to update it TO on a conflict.

    Shared by `scripts/kite_console_pnl_sync.py` (Kite) and
    `scripts/dhan_pnl_sync.py` (Dhan, imports this function DIRECTLY
    from this module, not from the Kite script)."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from backend.api.models import BrokerPnlHistory

    if not rows:
        return 0
    payloads = [
        build_sync_row(masked_account, segment, report_type, r,
                        pull_start=pull_start, pull_end=pull_end, broker=broker)
        for r in rows
    ]
    stmt = pg_insert(BrokerPnlHistory).values(payloads)
    update_cols = {
        c: getattr(stmt.excluded, c) for c in (
            "symbol", "exchange", "instrument_type", "symbol_root",
            "expiry", "trade_date", "order_id",
            "buy_qty", "sell_qty", "buy_value", "sell_value",
            "realized_pnl", "raw_row", "updated_at",
        )
    }
    stmt = stmt.on_conflict_do_update(
        index_elements=["account", "report_type", "dedup_key"],
        set_=update_cols,
    )
    await session.execute(stmt)
    await session.commit()
    return len(payloads)


# ---------------------------------------------------------------------------
# P&L-statement Summary-block 'Charges' total — a GENUINELY SEPARATE
# report_type ('pnl_summary'), never a `report_type='pnl'` row with a
# sentinel symbol. A sentinel-symbol row would leak into every per-symbol
# consumer of 'pnl' rows (`get_accumulated_pnl()`, `/realized-pnl`,
# `/pnl-summary`, the daily_book reconcile, the duplicate/gap checker) —
# a real, separate report_type keeps all of those byte-identical, since
# none of them filter on anything but `report_type == "pnl"`.
#
# See `scripts/kite_console_pnl_sync.py:extract_pnl_summary_charges()`'s
# own docstring for why this is sourced from the P&L statement's own
# Summary block, never reconstructed from `report_type='ledger'` rows
# (confirmed against real ledger data: charges are netted together with
# the day's realized P&L inside "Net obligation"/"Net settlement" book-
# voucher lines there, with no isolable per-trade charge debit to sum).
# ---------------------------------------------------------------------------


async def ingest_pnl_summary_row(session, masked_account: str, segment: str,
                                  charges: "float | None", *,
                                  pull_start: date, pull_end: date,
                                  broker: str = "kite") -> int:
    """Idempotent upsert of ONE `report_type='pnl_summary'` row — same
    `ON CONFLICT (account, report_type, dedup_key) DO UPDATE` shape as
    `ingest_rows()`, reused here rather than duplicated, since there is
    only ever one row per call (no list to batch).

    A no-op (returns 0, no DB write at all) when `charges` is `None` —
    see `build_pnl_summary_sync_row()`'s own docstring. This is
    deliberate: a failed/absent Summary-block extraction must never
    write a `0.0`-charges row that would later be misread as "confirmed
    zero charges this month" (missing-vs-zero convention)."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from backend.api.models import BrokerPnlHistory

    payload = build_pnl_summary_sync_row(
        masked_account, segment, charges,
        pull_start=pull_start, pull_end=pull_end, broker=broker,
    )
    if payload is None:
        return 0
    stmt = pg_insert(BrokerPnlHistory).values([payload])
    update_cols = {
        c: getattr(stmt.excluded, c) for c in ("realized_pnl", "raw_row", "updated_at")
    }
    stmt = stmt.on_conflict_do_update(
        index_elements=["account", "report_type", "dedup_key"],
        set_=update_cols,
    )
    await session.execute(stmt)
    await session.commit()
    return 1


# ---------------------------------------------------------------------------
# Accumulation — query-time aggregation over the deduped base rows, NEVER
# an incrementally-mutated running counter (that would double-count every
# time an overlapping range gets re-ingested). Correct by construction
# regardless of how many times a range is re-pulled, because
# `ingest_rows()` upserts each dedup_key in place, never duplicating it.
# ---------------------------------------------------------------------------


async def get_accumulated_pnl(
    account: "str | None" = None,
    instrument_type: "str | None" = None,
    symbol_root: "str | None" = None,
    expiry: "date | None" = None,
    broker: "str | None" = None,
    use_local_session: bool = False,
) -> dict:
    """Accumulated realized P&L over `broker_pnl_history`
    (`report_type='pnl'` rows only), grouped by every requested dimension
    left ungrouped by the filters above.

    2026-11-26 redesign (see `BrokerPnlHistory`'s model docstring for
    the fuller reasoning) — real-world constraint discovered before any
    real data existed in this table (confirmed 0 rows in prod at the
    time): Kite Console's Tradebook/P&L-statement CSV export does not
    reliably support a requested date range wider than ~1 month, so
    every real pull is now forced through `chunk_by_calendar_month()`
    into non-overlapping calendar-month-aligned chunks.

    This is NOT a bare `SUM(realized_pnl)` across every matching row —
    an earlier version of this redesign was, and that double-counts on
    two realistic paths: (a) re-running the SAME month (a retried or
    re-triggered pull) produces a DIFFERENT `pull_range_end` (today's
    date moves), hence a DIFFERENT `dedup_key`, hence a SECOND row for
    the same month rather than an upsert in place; (b) the FIRST ongoing
    sync after a one-time backfill can genuinely overlap the backfill's
    own last month (an expiry essentially never lands exactly on a
    calendar-month boundary), again with a different `pull_range_end`
    for that shared month. A bare SUM would double-count both.

    The actual rule: per (account, segment, symbol, expiry,
    `pull_range_start`) — `sync_account()` floors every PNL chunk's own
    `pull_range_start` to the 1st of its calendar month, so this key is
    stable and shared by every pull that ever touched "this symbol, this
    expiry, this calendar month", regardless of which caller/trigger
    produced it — pick only the row with the LATEST `pull_range_end`
    (via a `ROW_NUMBER() OVER (PARTITION BY ... ORDER BY pull_range_end
    DESC, updated_at DESC)` window, `rn=1`). That is the single most
    complete picture of that one month. Summing is then correct, and
    happens, ACROSS the resulting per-month "latest" rows — both across
    DIFFERENT symbols within one requested grouping (e.g. multiple
    strikes under one underlying+expiry) and across DIFFERENT months for
    the same symbol+expiry (a position spanning more than one calendar
    month), since those are genuinely non-overlapping facts once each
    month's own latest-pull value has been picked.

    `broker` (added 2026-11-28) — optional exact-match filter against the
    stored, lowercase `broker` column ('kite' | 'dhan'). `None` (the
    default) preserves the exact pre-2026-11-28 behaviour: every broker's
    rows combined, with no filter applied at all — every existing caller
    (`history.py`'s `/realized-pnl`/`/pnl-summary` routes with no
    `broker` query param, `_reconcile_ground_truth_against_daily_book()`)
    is therefore unaffected by this parameter's addition. A caller that
    DOES pass `broker` gets ONLY that broker's rows in the returned
    `groups`/`by_account_root_expiry`/`overall_total` — there is
    deliberately no Groww value handled specially here; see this
    module's own docstring for the scope decision.

    Returns:
        {
          "groups": {(account, segment, instrument_type, symbol_root, expiry): pnl, ...},
          "by_account_root_expiry": {(account, symbol_root, expiry): pnl, ...},
          "overall_total": float,
        }

    `by_account_root_expiry` collapses `segment`/`instrument_type` out of
    the detailed `groups` key (summed in Python over the already-fetched
    rows — no second query) — this is the shape
    `reconcile_against_daily_book()` needs, since `daily_book` has
    no `instrument_type` column to join against.

    `account`, when given, is the RAW account code (matching every other
    function in this script) — masked internally before filtering, since
    `BrokerPnlHistory.account` stores the masked form by deliberate,
    already-tested design (see that model's own docstring). This is a
    flagged "worth a second look" item, not silently changed: the join
    is only as stable as whatever account roster `register_accounts()`
    was last called with in this process — the same precondition every
    other `mask_account()` consumer in this codebase already has.

    `use_local_session` (2026-11-29, dev→prod cross-DB read feature):
    forces this call onto the process's own local database, bypassing
    `resolve_pnl_history_session_factory()`'s dev-only cross-database
    gate entirely. `reconcile_against_daily_book()` MUST pass
    `use_local_session=True` — it compares this function's result
    against `daily_book`, which is always local to this process; mixing
    a cross-database P&L read with a local `daily_book` read would
    silently produce wrong reconciliation verdicts if ever run on a dev
    process with the cross-DB flag on. Every other caller (the HTTP
    route handlers) leaves this `False` and gets the normal resolved
    behaviour (local on prod always; local or cross-DB on dev depending
    on the three gates in `backend.api.database`).
    """
    from sqlalchemy import select, func
    from backend.api.models import BrokerPnlHistory
    from backend.shared.helpers.utils import mask_account

    if use_local_session:
        from backend.api.database import async_session as _session_factory
    else:
        from backend.api.database import resolve_pnl_history_session_factory
        _session_factory = await resolve_pnl_history_session_factory()
        if _session_factory is None:
            # Gate disabled (prod, or dev with the flag off) — fall back
            # to this process's own local database. Re-imported fresh
            # here (not a module-level bound name) so a test's
            # `monkeypatch.setattr("backend.api.database.async_session",
            # ...)` is honoured.
            from backend.api.database import async_session as _session_factory

    T = BrokerPnlHistory
    filters = [T.report_type == "pnl"]
    if account:
        filters.append(T.account == mask_account(account))
    if instrument_type:
        filters.append(T.instrument_type == instrument_type)
    if symbol_root:
        filters.append(T.symbol_root == symbol_root)
    if expiry:
        filters.append(T.expiry == expiry)
    if broker:
        filters.append(T.broker == broker.strip().lower())

    latest_per_month = _pnl_ranked_latest_subquery(filters)

    group_cols = (
        latest_per_month.c.account, latest_per_month.c.segment,
        latest_per_month.c.instrument_type, latest_per_month.c.symbol_root,
        latest_per_month.c.expiry,
    )
    stmt = (
        select(*group_cols, func.sum(latest_per_month.c.realized_pnl).label("total_pnl"))
        .group_by(*group_cols)
    )

    async with _session_factory() as session:
        result = await session.execute(stmt)
        rows = result.all()

    groups: dict = {}
    by_account_root_expiry: dict = {}
    overall_total = 0.0
    for acct, seg, itype, root, exp, total in rows:
        total_f = float(total) if total is not None else 0.0
        groups[(acct, seg, itype, root, exp)] = total_f
        collapsed_key = (acct, root, exp)
        by_account_root_expiry[collapsed_key] = (
            by_account_root_expiry.get(collapsed_key, 0.0) + total_f
        )
        overall_total += total_f

    return {
        "groups": groups,
        "by_account_root_expiry": by_account_root_expiry,
        "overall_total": overall_total,
    }


# ---------------------------------------------------------------------------
# Account × month pivot — built for the Performance page's "Historical
# Performance" container (2026-11-28). A SIBLING of get_accumulated_pnl(),
# not an overload of it: the two have different return shapes, and this
# one's `account`/`month` filtering happens in Python over the FULL
# unfiltered result (so `available_accounts`/`available_months` can report
# the complete set a multiselect needs for its OWN option list, independent
# of whatever the operator has currently narrowed to) rather than being
# pushed into the SQL WHERE clause. Reuses `_pnl_ranked_latest_subquery()`
# — the identical dedup rule `get_accumulated_pnl()` uses — never a second,
# independently-written window-function query.
# ---------------------------------------------------------------------------

async def get_pnl_by_account_month(
    accounts: "list[str] | None" = None,
    months: "list[str] | None" = None,
    broker: "str | None" = None,
) -> dict:
    """Realized P&L (`broker_pnl_history`, `report_type='pnl'`) grouped by
    (account, month), where `month` is the row's own `pull_range_start`
    — already floored to the 1st of its calendar month by
    `sync_account()` for every real PNL pull (see `get_accumulated_pnl()`'s
    own docstring for the full reasoning) — rendered as `'YYYY-MM'`.

    Dedup is the IDENTICAL "latest `pull_range_end` wins, per (account,
    segment, symbol, expiry, `pull_range_start`)" rule
    `get_accumulated_pnl()` uses, via the shared
    `_pnl_ranked_latest_subquery()` helper. An in-progress month that has
    been re-pulled several times (the exact incident this function's
    design guards against) contributes exactly ONE value for that
    (account, month) cell — the latest pull's total — never a sum of
    every snapshot.

    `accounts`, when given, is a list of RAW or already-masked broker
    account codes — matched double-mask-safe (both the literal value
    and its `mask_account()`-translated form are accepted, mirroring
    `history.py:_hist_realized_pnl_account_candidates()`), since
    `BrokerPnlHistory.account` stores only the masked form and
    `mask_account()` is not idempotent. `months`, when given, is a list
    of `'YYYY-MM'` strings, matched exactly (after `.strip()`).  Both
    `None` (the default) and an empty list mean "no filter" — every
    account / every month included.

    IMPORTANT: `accounts`/`months` narrow which CELLS are returned
    (`cells`, `month_totals`, `account_totals`, `grand_total`) — they do
    NOT narrow `available_accounts`/`available_months`, which always
    report the FULL set found in the table before any filter, so a
    frontend multiselect's own option list never shrinks along with an
    operator's current selection.

    Returns:
        {
          "cells": {(account, month): pnl, ...},     # already filtered
          "segment_cells": [{"account":, "month":, "segment":, "realized_pnl":}, ...],  # already filtered
          "segment_net_cells": [{"account":, "month":, "segment":, "realized_pnl": net}, ...],  # already filtered
          "available_accounts": [masked account codes, sorted],  # UNfiltered
          "available_months":   ['YYYY-MM', ...],                # UNfiltered, sorted
          "month_totals":   {month: pnl},             # sum across accounts, filtered set
          "account_totals": {account: pnl},           # sum across months, filtered set
          "grand_total": float,
        }

    A (account, month) combination with no synced `report_type='pnl'`
    row for it is simply ABSENT from `cells` — never a fabricated `0.0`
    (missing-vs-zero convention, same as every other margin/P&L surface
    in this codebase). This commonly means "not yet backfilled/synced
    for that month", not "confirmed flat".

    Dhan accounts never carry `report_type='pnl'` rows — Dhan's own
    backfill (`scripts/dhan_pnl_sync.py`) only ever writes `tradebook`/
    `ledger` rows, since Dhan's REST API has no P&L-statement endpoint
    (see that script's own module docstring). A Dhan account therefore
    never appears in `available_accounts` here — expected, not a defect.

    `segment_cells` (added 2026-11-28, operator-chosen "Option A" — a
    segment breakdown rendered as COLUMNS, not a Segment picker that
    narrows/replaces `cells`) — a flat list, one entry per (account,
    segment, month) that has at least one real `report_type='pnl'` row.
    Every real pnl row for every Kite account carries a non-null
    `segment` value ('equity' | 'derivatives' | 'commodities' — see
    this module's own `build_sync_row()`; confirmed via a live prod
    query before this was added). For a given (account, month), the sum
    of its `segment_cells` entries always equals `cells[(account,
    month)]` — both are built from the SAME ranked/latest rows (see
    `_pnl_ranked_latest_subquery()`'s own partition, which already
    includes `segment`), just grouped differently; neither is
    recomputed independently of the other. `accounts`/`months` narrow
    `segment_cells` the same way they narrow `cells` — a combination
    absent from `segment_cells` means "not yet synced for that
    segment", never a fabricated `0.0`.
    `charges_cells`/`net_cells`/`charges_month_totals`/`net_month_totals`/
    `charges_account_totals`/`net_account_totals`/`grand_charges_total`/
    `grand_net_total` (added 2026-11-28, for the "Historical
    Performance" container's Gross/Charges/Net columns) — Gross is
    unchanged (`cells`/`month_totals`/`account_totals`/`grand_total`
    above). Charges is sourced from `report_type='pnl_summary'` rows —
    the P&L statement's own Summary-block 'Charges' total, NOT a
    `report_type='ledger'`-derived estimate (see
    `build_pnl_summary_sync_row()`'s own module-section docstring for
    why the ledger was investigated and rejected as a charges source).

    `charges_cells` is a plain filtered dict, like `cells` — present
    for a (account, month) whenever a synced `pnl_summary` row exists
    for it, with NO requirement that a matching gross `cells` entry
    also exists (API-complete; a charges-synced-but-gross-not-yet-
    synced cell is a real, if currently rare, state).

    `net_cells[(account, month)]` is `cells[key] - charges_cells[key]`,
    computed ONLY when BOTH are present for that exact key — a month
    with gross P&L but no synced charges shows Net as absent ('—' on
    the frontend), never silently equal to Gross (that would imply
    "confirmed zero charges", which is not known).

    `segment_net_cells` (added 2026-11-29, for the Performance page's
    flat "Historical Performance" table — operator: "gross commodity,
    net commodity, gross f&o, net f&o, gross equity, net equity" per-
    account/month row columns) — a flat list, SAME (account, month,
    segment) shape as `segment_cells`, each entry's `realized_pnl`
    field holding that ONE segment's own Gross minus that SAME
    segment's own Charges (sourced from the identical `pnl_summary`
    rows `charges_cells` reads, at segment granularity instead of
    combined). Present ONLY when both a Gross and a Charges figure
    exist for that EXACT (account, segment, month) leaf — there is NO
    all-or-nothing rule here, unlike the combined `net_cells`/
    `net_month_totals`/etc. above: a leaf is already the finest grain,
    so one segment's missing Charges can only ever blank that one
    segment's own Net, never a sibling segment's or another month's.
    `accounts`/`months` narrow it the same way they narrow
    `segment_cells`.

    `charges_month_totals[month]` / `net_month_totals[month]` (and the
    `_account_totals`/`grand_*_total` siblings) use an ALL-OR-NOTHING
    rule, not a partial sum: a total is populated ONLY when EVERY
    account contributing to that month's (or account's, or the whole
    filtered set's) Gross total also has a Charges cell for it.
    Otherwise the whole total is absent. This is deliberate — unlike
    the funds/margin "include-not-exclude partial total" convention
    elsewhere in this codebase, a Gross/Charges/Net ROW here is the
    operator's own sanity check that Gross − Charges = Net; a partial
    sum (summing Charges over only SOME of the accounts behind Gross)
    would silently break that arithmetic identity on screen.
    """
    from sqlalchemy import select, func
    from backend.api.models import BrokerPnlHistory

    T = BrokerPnlHistory
    filters = [T.report_type == "pnl"]
    if broker:
        filters.append(T.broker == broker.strip().lower())

    latest_per_month = _pnl_ranked_latest_subquery(filters)
    # Segment stays in the GROUP BY (never summed away here) — the
    # per-segment breakdown below is built from THESE rows, not a
    # second query, so it can never drift from the combined total.
    group_cols = (
        latest_per_month.c.account, latest_per_month.c.segment,
        latest_per_month.c.pull_range_start,
    )
    stmt = (
        select(*group_cols, func.sum(latest_per_month.c.realized_pnl).label("total_pnl"))
        .group_by(*group_cols)
    )

    rows = await _pam_execute(stmt)
    all_cells, all_cells_by_segment, available_accounts, available_months = \
        _pam_aggregate_rows(rows)
    account_candidates, month_candidates = _pam_build_candidates(accounts, months)
    cells, month_totals, account_totals, grand_total = _pam_filter_combined(
        all_cells, account_candidates, month_candidates,
    )
    segment_cells = _pam_filter_segment_cells(
        all_cells_by_segment, account_candidates, month_candidates,
    )

    # Charges / Net (2026-11-28, "Historical Performance" Gross/Charges/
    # Net columns) — a SIBLING query against the SAME shared
    # `_pnl_ranked_latest_subquery()` dedup machinery, filtered to
    # `report_type == "pnl_summary"` instead of `"pnl"`. See
    # `build_pnl_summary_sync_row()`'s own docstring for why charges
    # live in `realized_pnl` on that report_type (lets this reuse the
    # exact same ranked/grouped/summed query shape as gross, never a
    # second, differently-written aggregation).
    charges_cells, charges_month_totals, charges_account_totals, \
        net_cells, net_month_totals, net_account_totals, \
        grand_charges_total, grand_net_total = await _pam_charges_and_net(
            cells, month_totals, account_totals, grand_total,
            account_candidates, month_candidates, broker=broker,
        )

    # Per-segment Net (2026-11-29, Performance page flat-table redesign —
    # the pivot's combined `net_cells` above has no per-segment
    # breakdown at all, and the new flat "Historical Performance" grid
    # needs one). A SIBLING, leaf-level computation — never built by
    # editing `_pam_charges_and_net()`/`_pam_fetch_charges_cells()`
    # above, which stay byte-identical: this re-fetches charges at
    # SEGMENT granularity via `_pam_fetch_charges_by_segment()` (one
    # extra, independent query — a known, accepted small duplication
    # against the combined-charges fetch above, kept this way so the
    # two Net computations can never silently share, and therefore
    # never silently corrupt, each other's state).
    #
    # `segment_net_cells[(account, segment, month)]` is that ONE
    # segment's own Gross minus that SAME segment's own Charges —
    # admitted only when BOTH exist for that exact leaf. Unlike the
    # combined Net above, there is no cross-segment all-or-nothing rule
    # here: a leaf is a single (account, segment, month) triple, so
    # there is nothing to partially sum — one segment's missing Charges
    # can only ever blank THAT segment's own Net, never a sibling
    # segment's.
    gross_by_segment = _pam_filter_segment_dict(
        all_cells_by_segment, account_candidates, month_candidates,
    )
    charge_by_segment = await _pam_fetch_charges_by_segment(
        account_candidates, month_candidates, broker,
    )
    segment_net_cells = _pam_build_segment_net_cells(gross_by_segment, charge_by_segment)

    return {
        "cells": cells,
        "segment_cells": segment_cells,
        "available_accounts": sorted(available_accounts),
        "available_months": sorted(available_months),
        "month_totals": month_totals,
        "account_totals": account_totals,
        "grand_total": grand_total,
        # Gross is `cells`/`month_totals`/`account_totals`/`grand_total`
        # above — unchanged, byte-identical name and meaning to every
        # pre-2026-11-28 caller. Charges/Net are additive.
        "charges_cells": charges_cells,
        "net_cells": net_cells,
        "charges_month_totals": charges_month_totals,
        "net_month_totals": net_month_totals,
        "charges_account_totals": charges_account_totals,
        "net_account_totals": net_account_totals,
        "grand_charges_total": grand_charges_total,
        "grand_net_total": grand_net_total,
        # Per-segment Net (2026-11-29) — additive; see the computation
        # above for why this is a sibling of, not a replacement for,
        # `net_cells`.
        "segment_net_cells": segment_net_cells,
    }


async def _pam_execute(stmt) -> list:
    """Runs `get_pnl_by_account_month()`'s own SELECT (and, via
    `_pam_fetch_charges_by_segment()`, the Charges/Net sibling query —
    this is the ONE place `get_pnl_by_account_month()`'s whole call tree
    opens a session, so there is exactly one swap point here). Extracted
    purely to keep that function's cyclomatic complexity under the
    project's radon D-grade gate.

    Routes through `resolve_pnl_history_session_factory()` — the same
    dev→prod cross-database gate `get_accumulated_pnl()` uses (see that
    function's `use_local_session` docstring). `get_pnl_by_account_month()`
    has no `reconcile_against_daily_book()`-style caller that would need
    a local-only escape hatch, so none is exposed here."""
    from backend.api.database import resolve_pnl_history_session_factory

    session_factory = await resolve_pnl_history_session_factory()
    if session_factory is None:
        from backend.api.database import async_session as session_factory
    async with session_factory() as session:
        result = await session.execute(stmt)
        return result.all()


async def _pam_fetch_charges_by_segment(
    account_candidates: "set[str] | None", month_candidates: "set[str] | None",
    broker: "str | None",
) -> dict:
    """Queries `report_type='pnl_summary'` rows via the SAME
    `_pnl_ranked_latest_subquery()` dedup machinery
    `get_pnl_by_account_month()`'s own gross-P&L query uses — same shape
    as `_pam_fetch_charges_cells()` above, but kept at SEGMENT
    granularity (never summed across segments) and filtered via
    `_pam_filter_segment_dict()` instead of `_pam_filter_combined()`.

    A SEPARATE query from `_pam_fetch_charges_cells()`, not a shared
    one — `get_pnl_by_account_month()`'s combined `charges_cells`/
    `net_cells` already have their own, independently correct
    all-or-nothing aggregation (`_pam_charges_and_net()`); this one
    exists purely to feed the per-segment `segment_net_cells` output,
    and is kept fully independent so neither computation can silently
    corrupt the other's state."""
    from sqlalchemy import select, func
    from backend.api.models import BrokerPnlHistory

    T = BrokerPnlHistory
    filters = [T.report_type == "pnl_summary"]
    if broker:
        filters.append(T.broker == broker.strip().lower())

    latest_charges = _pnl_ranked_latest_subquery(filters)
    group_cols = (
        latest_charges.c.account, latest_charges.c.segment,
        latest_charges.c.pull_range_start,
    )
    stmt = (
        select(*group_cols, func.sum(latest_charges.c.realized_pnl).label("total_pnl"))
        .group_by(*group_cols)
    )
    rows = await _pam_execute(stmt)
    _combined, all_charge_by_segment, _accts, _months = _pam_aggregate_rows(rows)
    return _pam_filter_segment_dict(all_charge_by_segment, account_candidates, month_candidates)


async def _pam_fetch_charges_cells(
    account_candidates: "set[str] | None", month_candidates: "set[str] | None",
    broker: "str | None",
) -> dict:
    """Queries `report_type='pnl_summary'` rows via the SAME
    `_pnl_ranked_latest_subquery()` dedup machinery
    `get_pnl_by_account_month()`'s own gross-P&L query uses, sums across
    segments per (account, month) via `_pam_aggregate_rows()` (reused,
    not duplicated), then applies the SAME account/month candidate
    filter `_pam_filter_combined()` applies to gross — via that exact
    function, so "which (account, month) keys survive the filter" can
    never silently diverge between gross and charges. Only this
    function's own `cells` return value is used; the straight-summed
    `month_totals`/`account_totals`/`grand_total` it also returns are
    NOT reused here — `get_pnl_by_account_month()` needs the stricter
    all-or-nothing rule (`_pam_charges_and_net()`), not a partial sum.

    Extracted into its own `async` helper (rather than inlined into
    `_pam_charges_and_net()`) purely to keep the CC gate clean — no
    behaviour split."""
    from sqlalchemy import select, func
    from backend.api.models import BrokerPnlHistory

    T = BrokerPnlHistory
    filters = [T.report_type == "pnl_summary"]
    if broker:
        filters.append(T.broker == broker.strip().lower())

    latest_charges = _pnl_ranked_latest_subquery(filters)
    group_cols = (
        latest_charges.c.account, latest_charges.c.segment,
        latest_charges.c.pull_range_start,
    )
    stmt = (
        select(*group_cols, func.sum(latest_charges.c.realized_pnl).label("total_pnl"))
        .group_by(*group_cols)
    )
    rows = await _pam_execute(stmt)
    all_charge_cells, _by_segment, _accts, _months = _pam_aggregate_rows(rows)
    charges_cells, _mt, _at, _gt = _pam_filter_combined(
        all_charge_cells, account_candidates, month_candidates,
    )
    return charges_cells


async def _pam_charges_and_net(
    cells: dict, month_totals: dict, account_totals: dict, grand_total: float,
    account_candidates: "set[str] | None", month_candidates: "set[str] | None", *,
    broker: "str | None",
) -> "tuple[dict, dict, dict, dict, dict, dict, float | None, float | None]":
    """Builds every Charges/Net return value for
    `get_pnl_by_account_month()` — extracted purely to keep that
    function's own cyclomatic complexity under the CC gate; no
    behaviour split from what its docstring describes.

    Returns, in order: `charges_cells, charges_month_totals,
    charges_account_totals, net_cells, net_month_totals,
    net_account_totals, grand_charges_total, grand_net_total`."""
    charges_cells = await _pam_fetch_charges_cells(account_candidates, month_candidates, broker)

    net_cells: dict = {}
    for key, gross in cells.items():
        if key in charges_cells:
            net_cells[key] = gross - charges_cells[key]

    gross_accts_by_month: "dict[str, set]" = {}
    charge_accts_by_month: "dict[str, set]" = {}
    for (acct, month) in cells:
        gross_accts_by_month.setdefault(month, set()).add(acct)
    for (acct, month) in charges_cells:
        charge_accts_by_month.setdefault(month, set()).add(acct)
    charges_month_totals, net_month_totals = _pam_all_or_nothing_totals(
        gross_accts_by_month, charge_accts_by_month, charges_cells, month_totals,
        key_order=(1, 0),
    )

    gross_months_by_acct: "dict[str, set]" = {}
    charge_months_by_acct: "dict[str, set]" = {}
    for (acct, month) in cells:
        gross_months_by_acct.setdefault(acct, set()).add(month)
    for (acct, month) in charges_cells:
        charge_months_by_acct.setdefault(acct, set()).add(month)
    charges_account_totals, net_account_totals = _pam_all_or_nothing_totals(
        gross_months_by_acct, charge_months_by_acct, charges_cells, account_totals,
        key_order=(0, 1),
    )

    gross_keys = set(cells.keys())
    charge_keys = set(charges_cells.keys())
    if gross_keys and gross_keys <= charge_keys:
        grand_charges_total = sum(charges_cells[k] for k in gross_keys)
        grand_net_total = grand_total - grand_charges_total
    else:
        grand_charges_total = None
        grand_net_total = None

    return (
        charges_cells, charges_month_totals, charges_account_totals,
        net_cells, net_month_totals, net_account_totals,
        grand_charges_total, grand_net_total,
    )


# ---------------------------------------------------------------------------
# Dhan-only: realized P&L derived via FIFO over `report_type='tradebook'`
# rows (2026-11-30). NOT part of the broker-agnostic Kite+Dhan precedent
# above — this section is Dhan-specific by construction, invoked by
# `scripts/dhan_pnl_sync.py`'s new `--mode derive-pnl`.
#
# WHY THIS EXISTS: Dhan has no P&L-statement endpoint (see
# `scripts/dhan_pnl_sync.py`'s own module docstring), so Dhan accounts
# never carry `report_type='pnl'` rows and `nav.py`'s `_fetch_pnl_coverage()`
# always resolves them to `covered=False` (the v4_fallback NAV formula).
# This derives an APPROXIMATE realized-P&L figure from Dhan's own
# already-ingested tradebook rows via real FIFO lot matching (not the
# `get_dhan_tradebook_realized_pnl()` reconciliation helper's simpler
# Σsell−Σbuy-on-flat-symbols approximation), as a candidate input for a
# FUTURE, SEPARATE, explicit operator decision to extend `covered` to
# also recognise `report_type='pnl_derived'` rows. THIS CHANGE DOES NOT
# MAKE THAT DECISION: every row this section writes carries
# `report_type='pnl_derived'`, NEVER `'pnl'` — `nav.py`'s
# `_fetch_pnl_coverage()` / `get_accumulated_pnl()` hardcode
# `T.report_type == "pnl"` (see both functions above), so a
# `pnl_derived` row is structurally invisible to them; `nav.py` itself
# is not touched by this change at all.
#
# DEVIATION FROM THE ORIGINAL BRIEF, CONFIRMED VIA A LIVE PROD READ
# (2026-11-30): the brief's own plan was to group by the stored `symbol`
# column and source expiry/strike/type from the stored `expiry`/
# `instrument_type`/`symbol_root` columns. A live read of every Dhan
# tradebook row in prod showed ALL FOUR of those columns are empty/null
# for every row — `DhanBroker.trade_history()`'s underlying
# `_normalise_trades()` returns an empty `tradingsymbol` for these
# historical fills (the security_id isn't in the CURRENT live
# instruments master for an old/expired contract), so
# `dhan_trade_to_kite_shape()` passes that empty string straight through
# and `build_sync_row()`'s own `classify_instrument()`/
# `_derive_expiry_from_symbol()` can derive nothing from it. Grouping by
# `symbol` would therefore have collapsed EVERY Dhan contract for one
# account into a single bucket (all sharing the empty string) — a
# severe correctness bug, not a cosmetic one. This section instead:
#   - groups by a contract identity derived from `raw_row["_dhan_raw"]`
#     (`securityId`, falling back to `isin`, then `customSymbol` — see
#     `_dhan_security_key()`);
#   - sources expiry/strike/option-type from `raw_row["_dhan_raw"]`'s
#     own `drvExpiryDate`/`drvStrikePrice`/`drvOptionType`/`instrument`
#     fields (confirmed populated on every live row), treating Dhan's
#     own `"1970-01-01"` placeholder as "no expiry" (`_dhan_contract_
#     expiry()`), exactly as its `narration` ledger sentinel is already
#     handled elsewhere in `scripts/dhan_pnl_sync.py`.
# This is flagged here, not silently worked around, because it means
# the EXISTING `get_dhan_tradebook_realized_pnl()` reconciliation
# function (which groups by the stored `symbol` column) is ALSO
# affected: every one of its groups collapses onto `symbol=""`, so
# nothing is ever genuinely "flat" per its own epsilon check and every
# real trade is silently excluded from that reconciliation today. That
# is a broker-layer defect (`DhanBroker.trade_history()`'s tradingsymbol
# resolution for old/expired contracts) — flagged, NOT fixed here; out
# of this task's scope (`backend/api/algo/` is the backend-API domain,
# `backend/brokers/` is the broker-layer domain).
#
# THE FOUR CORRECTNESS GAPS THE OPERATOR BRIEF CALLED OUT, AND HOW EACH
# IS HANDLED:
#
#   1. OPTIONS/FUTURES EXPIRING WITH NO CLOSING TRADE — `_dhan_settle_
#      group_at_expiry()`. A net-open F&O lot surviving past its own
#      `expiry` is implicitly settled: OTM options at 0 (full premium is
#      the short's profit / the long's loss), ITM options at per-unit
#      intrinsic value (`_dhan_option_intrinsic_value()`), and a future
#      at the underlying's own spot/settlement price. The underlying's
#      settlement price comes from an injected `spot_lookup` callable
#      (real wiring: `_dhan_default_spot_lookup()`, the contract's own
#      expiry-date OHLCV close, via `get_or_fetch_daily(db_only=True)` —
#      Tier 1/2 ONLY, NEVER a live broker call from a batch derivation
#      run). An unresolved spot is logged as a gap and EXCLUDED — never
#      defaulted to an OTM-shaped zero, which would fabricate a
#      full-premium profit/loss for a contract whose real outcome is
#      unknown. An MCX option is ALSO excluded-and-logged rather than
#      intrinsic-value-settled: it devolves into a future at expiry, not
#      a cash/intrinsic settlement — see CLAUDE.md's "MCX option-to-
#      future resolution" entry.
#
#   2. PRE-WINDOW OPENING INVENTORY WITH NO ENTRY TRADE — handled in two
#      parts. (a) An injected `opening_lot_lookup` callable (real
#      wiring: `_dhan_default_opening_lot_lookup()`) resolves the
#      EARLIEST `daily_book` (`kind IN ('holdings','positions')`) row
#      for (raw account, the group's own RESOLVED `symbol` DB column
#      value — never a reconstructed Kite-style tradingsymbol; see the
#      deviation note above for why that reconstruction is refused) and
#      seeds it as an opening FIFO lot BEFORE any trade event is
#      replayed — this is real, already-persisted `avg_cost` data, never
#      a guess. (b) When no seed is available (the common case today,
#      since `symbol` is empty for every live Dhan row — see the
#      deviation note) AND a later EQUITY close would need to go
#      net-short (an equity cannot be legitimately short via a real cash
#      trade), the uncovered quantity's contribution is EXCLUDED and
#      logged as a gap — never fabricated as a 100%-profit/loss close.
#      F&O is exempt from this specific check: a SELL with no prior lot
#      there is a legitimate sell-to-open (short), not a missing-
#      inventory signal.
#
#   3. MUST NOT SILENTLY FLIP NAV LIVE — every row this section writes
#      carries `report_type='pnl_derived'`; see the "WHY THIS EXISTS"
#      paragraph above for why that is structurally invisible to
#      `nav.py`. `nav.py` is not imported, read, or modified anywhere in
#      this section.
#
#   4. GROSS, NOT NET OF CHARGES — `realized_pnl` here is
#      `Σ(sell_value) − Σ(buy_value)` per matched FIFO close (and the
#      implicit expiry settlement's intrinsic/spot value), with no
#      brokerage/STT/other-charges deduction — matching `report_type=
#      'pnl'`'s own existing documented gross convention (see
#      `BrokerPnlHistory`'s model docstring and `get_pnl_by_account_
#      month()`'s own Gross/Charges/Net section) for consistency. A
#      Dhan `report_type='pnl_summary'` (charges) source does not exist
#      — out of scope for this change, same as the brief's own scope.
# ---------------------------------------------------------------------------


def segment_bucket_for_exchange(exchange: "str | None") -> str:
    """Exchange code -> `broker_pnl_history.segment`'s own 3-value
    vocabulary (`"equity"` / `"derivatives"` / `"commodities"`).

    2026-12-14 fix — this was three INDEPENDENTLY hand-duplicated dicts
    (this module's own now-removed `_DHAN_DERIVED_SEGMENT_FOR_EXCHANGE`,
    `scripts/dhan_pnl_sync.py:_SEGMENT_FOR_DHAN_EXCHANGE` and
    `scripts/kite_console_pnl_sync.py:_SEGMENT_FOR_EXCHANGE`'s values),
    kept apart only for import-direction reasons (both scripts already
    import FROM this module; this module must never import back from
    either). All three OMITTED `NCO` and silently fell back to
    `"equity"` for it — a confirmed live bug, since NCO is a commodity
    exchange exactly like MCX (see `backend.shared.exchanges`). Derived
    from that registry instead of a fourth hand-copied dict: a
    commodity-segment exchange is `"commodities"`; any other F&O-
    eligible exchange is `"derivatives"`; a cash-equity exchange, or any
    code the registry doesn't recognise, is `"equity"` — the same
    conservative fallback the three prior dicts already used.

    `scripts/kite_console_pnl_sync.py:_SEGMENT_FOR_EXCHANGE` stays its
    own narrower dict (an ITERATION keyset scoped to the exact exchanges
    `collect_recent_fo_expiry_dates()` queries for its expiry-triggered
    sync, not a general lookup) but now derives its VALUES from this
    function rather than hand-copying them a fourth time."""
    from backend.shared.exchanges import EXCHANGES

    spec = EXCHANGES.get(str(exchange or "").strip().upper())
    if spec is None:
        return "equity"
    if spec.segment == "commodity":
        return "commodities"
    if spec.is_fo:
        return "derivatives"
    return "equity"


def _dhan_segment_for_exchange(exchange: "str | None") -> str:
    return segment_bucket_for_exchange(exchange)


# ---------------------------------------------------------------------------
# I/O — row fetch, grouping, default lookup callables, orchestration, write.
# ---------------------------------------------------------------------------


async def _dhan_account_mask_map() -> "dict[str, str]":
    """Masked -> raw-account map for every ACTIVE Dhan `BrokerAccount`
    row, registering the FULL roster first (mirrors `scripts/
    dhan_pnl_sync.py:_register_all_active_dhan_masks()` — see that
    function's own docstring for why a filtered registration mints the
    WRONG ordinal-disambiguated mask). Needed because `daily_book`
    stores the UNMASKED account form (confirmed live, 2026-11-30),
    while `broker_pnl_history.account` stores only the masked form."""
    from sqlalchemy import select
    from backend.api.models import BrokerAccount
    from backend.api.database import async_session
    from backend.shared.helpers.utils import mask_account, register_accounts

    async with async_session() as session:
        rows = (await session.execute(
            select(BrokerAccount).where(
                BrokerAccount.is_active.is_(True),
                BrokerAccount.broker_id == "dhan",
            )
        )).scalars().all()
    client_ids = {r.account: r.client_id for r in rows if r.client_id}
    register_accounts([r.account for r in rows], client_ids=client_ids)
    return {mask_account(r.account): r.account for r in rows}


async def derive_dhan_realized_pnl_from_tradebook(
    account: "str | None" = None, *, as_of: "date | None" = None,
    opening_lot_lookup=None, spot_lookup=None,
) -> dict:
    """Derives realized P&L for Dhan account(s) from THIS SCRIPT'S OWN
    already-ingested `broker_pnl_history` tradebook rows
    (`broker='dhan'`, `report_type='tradebook'`), via real per-contract
    FIFO lot matching — see this section's own module-level docstring
    for the full design (including both the 4 correctness gaps and the
    live-data-driven deviation from the brief's original (account,
    symbol) grouping plan).

    `account`, when given, is the RAW account code (matching every
    other function in this module's own convention) — masked internally
    for the `broker_pnl_history` filter. `None` (the default) processes
    every account with ANY `broker='dhan'` tradebook row.

    `opening_lot_lookup`/`spot_lookup` are injectable async callables
    (default: `_dhan_default_opening_lot_lookup`/`_dhan_default_spot_
    lookup`) — purely so the pure FIFO engine's test suite can supply
    deterministic fixtures instead of touching `daily_book`/OHLCV for
    every synthetic scenario.

    Returns:
        {
          "as_of": date,
          "by_account": {masked_account: total_realized_pnl, ...},
          "groups": [{"account", "group_key", "display_symbol",
                      "instrument_type", "exchange", "underlying_root",
                      "expiry", "segment", "realized_pnl",
                      "event_count", "open_qty", "gaps"}, ...],
          "gaps": [the SAME per-group gap dicts, flattened, each with an
                    added "account"/"group_key"/"display_symbol"],
        }

    Writes NOTHING — see `write_dhan_derived_pnl_rows()` for the
    separate, explicit write step (never auto-invoked from here)."""
    from backend.shared.helpers.date_time_utils import timestamp_indian
    from backend.shared.helpers.utils import mask_account

    resolved_as_of = as_of or timestamp_indian().date()
    lookup_opening = opening_lot_lookup or _dhan_default_opening_lot_lookup
    lookup_spot = spot_lookup or _dhan_default_spot_lookup

    # ALWAYS register the full active Dhan roster FIRST (via
    # `_dhan_account_mask_map()`) — a bare `mask_account(account)` call
    # in a fresh process (e.g. a CLI invocation with no prior
    # registration) mints the WRONG ordinal-disambiguated mask (e.g.
    # "DH####" instead of the real "D2####"), matches zero rows, and
    # silently reports 0.0 for a real account. See
    # `_dhan_account_mask_map()`'s own docstring / `scripts/
    # dhan_pnl_sync.py:_register_all_active_dhan_masks()`'s own
    # docstring for the exact failure this guards against — confirmed
    # live: `mask_account("DH6847")` with nothing registered returns
    # "DH####", not "D2####".
    raw_by_masked = await _dhan_account_mask_map()
    masked_account = None
    if account:
        masked_account = mask_account(account)
        raw_by_masked = {masked_account: account}

    rows = await _fetch_dhan_tradebook_rows_raw(masked_account)
    groups = _dhan_group_tradebook_rows(rows)

    by_account: "dict[str, float]" = {}
    group_results: "list[dict]" = []
    all_gaps: "list[dict]" = []
    for (acct, group_key), bucket in groups.items():
        meta = dict(bucket["meta"] or {"instrument_type": "equity", "expiry": None, "is_mcx": False})
        meta["resolved_symbol"] = bucket["resolved_symbol"]
        raw_account = raw_by_masked.get(acct)
        first_trade_date = bucket["events"][0]["trade_date"] if bucket["events"] else None

        seed = await lookup_opening(raw_account, meta, first_trade_date) if raw_account else None
        spot_value = None
        if meta.get("expiry") and meta["expiry"] < resolved_as_of and meta["instrument_type"] in ("option", "future"):
            spot_value = await lookup_spot(meta)

        result = _fifo_process_dhan_group(
            bucket["events"], group_meta=meta, as_of=resolved_as_of,
            seed=seed, spot_lookup_value=spot_value,
        )
        by_account[acct] = by_account.get(acct, 0.0) + result.realized_pnl
        display_symbol = meta.get("custom_symbol") or group_key
        for g in result.gaps:
            all_gaps.append({**g, "account": acct, "group_key": group_key, "display_symbol": display_symbol})
        group_results.append({
            "account": acct, "group_key": group_key, "display_symbol": display_symbol,
            "instrument_type": meta.get("instrument_type"), "exchange": meta.get("exchange"),
            "underlying_root": meta.get("underlying_root"), "expiry": meta.get("expiry"),
            "segment": _dhan_segment_for_exchange(meta.get("exchange")),
            "realized_pnl": result.realized_pnl, "event_count": len(bucket["events"]),
            "open_qty": result.open_qty, "gaps": result.gaps,
        })

    return {"as_of": resolved_as_of, "by_account": by_account, "groups": group_results, "gaps": all_gaps}


async def write_dhan_derived_pnl_rows(session, masked_account: str, groups: "list[dict]") -> int:
    """REPLACES (delete-then-insert, one transaction) every existing
    `report_type='pnl_derived'` row for this (account, broker='dhan'),
    then inserts the freshly recomputed set — same delete-then-insert
    precedent `ingest_ledger_rows()` already uses for `report_type=
    'ledger'`, and for the same reason: a full recompute from the WHOLE
    tradebook history makes a per-run `dedup_key` unstable (a later,
    corrected/late-posted trade can change an earlier contract's
    already-settled realized figure), so a per-row upsert-by-dedup_key
    (the `tradebook`/`pnl` convention) would accumulate stale rows
    rather than replacing them.

    `groups` is `derive_dhan_realized_pnl_from_tradebook()`'s own
    `groups` list, filtered here to just this ONE account's entries —
    callers writing several accounts call this once per account.

    Writes `report_type='pnl_derived'` ONLY — see this section's own
    module docstring (gap #3) for why that is deliberate and why this
    function never touches `report_type='pnl'`."""
    from sqlalchemy import delete as sa_delete
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from backend.api.models import BrokerPnlHistory

    T = BrokerPnlHistory
    own_groups = [g for g in groups if g["account"] == masked_account]
    if own_groups:  # GAP-44: empty (partial fetch) never wipes the account
        await session.execute(sa_delete(T).where(
            T.account == masked_account, T.report_type == "pnl_derived", T.broker == "dhan",
        ))
        payloads = [build_pnl_derived_sync_row(masked_account, g) for g in own_groups]
        await session.execute(pg_insert(T).values(payloads))
    await session.commit()
    return len(own_groups)
