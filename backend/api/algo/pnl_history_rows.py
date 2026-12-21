"""Pure pnl_history row builders: instrument classification, cell parsing, dedup keys and summary/derived sync rows.

Extracted verbatim from backend/api/algo/pnl_history.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations

from datetime import date, datetime, timezone


def classify_instrument(symbol: "str | None") -> "tuple[str, str]":
    """Returns `(instrument_type, symbol_root)` for a Console-reported
    tradingsymbol. `instrument_type` is 'future' | 'option' | 'equity'.

    Reuses `derivatives.parse_tradingsymbol()` — the SAME parser
    `build_sync_row()`'s own expiry derivation already uses — rather than
    a second, independent classification rule. Deliberately NEVER uses
    `symbol.endswith('CE'/'PE')`: that would misclassify an equity
    ticker like RELIANCE or BAJFINANCE as an option (the exact defect
    class this codebase has already fixed elsewhere — see
    derivativesMath.js's `isFOSymbol()`/`rollupByUnderlying` fix in
    CLAUDE.md). A symbol that fails to parse as F&O (equity, or an
    unparseable F&O-looking string) is classified 'equity', with its
    root defaulting to the symbol itself."""
    sym = (symbol or "").strip().upper()
    if not sym:
        return "equity", ""
    try:
        from backend.api.algo.derivatives import parse_tradingsymbol
        parsed = parse_tradingsymbol(sym)
    except Exception:
        parsed = None
    if parsed:
        kind = parsed.get("kind")
        root = parsed.get("root") or sym
        if kind == "fut":
            return "future", root
        if kind == "opt":
            return "option", root
    return "equity", sym

def _derive_expiry_from_symbol(symbol: "str | None") -> "date | None":
    """Pure — wraps `parse_tradingsymbol()` with the same best-effort
    try/except `build_sync_row()` always used, extracted so that
    function's own branching stays under the complexity gate."""
    try:
        from backend.api.algo.derivatives import parse_tradingsymbol
        parsed = parse_tradingsymbol(symbol or "")
    except Exception:
        parsed = None
    return parsed.get("expiry") if parsed else None

def _parse_date_cell(value) -> "date | None":
    if not value:
        return None
    value = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None

def _parse_float_cell(value) -> "float | None":
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None

def _fill_fields_for_row(report_type: str, row: dict, qty: "float | None",
                          price: "float | None", trade_type: str) -> dict:
    """Returns the report-type-dependent fields
    (`buy_qty`/`sell_qty`/`buy_value`/`sell_value`/`realized_pnl`) for one
    row. Extracted out of `build_sync_row()` to keep that function's own
    branching under the complexity gate (`radon cc ... -s -n D`).

    buy/sell qty/value are Tradebook-only fields — a P&L-statement row is
    a symbol-level aggregate, not a per-trade BUY/SELL row, so these
    deliberately stay null for report_type='pnl' even if a future,
    verified export happens to carry similarly-named columns."""
    if report_type == "pnl":
        return {
            "buy_qty": None, "sell_qty": None,
            "buy_value": None, "sell_value": None,
            "realized_pnl": _parse_float_cell(row.get("realized_pnl")),
        }
    has_qty_price = qty is not None and price is not None
    return {
        "buy_qty": qty if trade_type == "BUY" else None,
        "sell_qty": qty if trade_type == "SELL" else None,
        "buy_value": (qty * price) if (trade_type == "BUY" and has_qty_price) else None,
        "sell_value": (qty * price) if (trade_type == "SELL" and has_qty_price) else None,
        "realized_pnl": None,
    }

def build_dedup_key(report_type: str, *, row: dict,
                     pull_start: "date | None" = None,
                     pull_end: "date | None" = None,
                     seq: "int | None" = None) -> str:
    """Stable idempotency key per report_type — see
    `BrokerPnlHistory`'s own docstring (backend/api/models.py) for the
    full reasoning behind why tradebook and pnl need DIFFERENT key
    shapes.

    `seq` is ledger-only: a ledger entry carries no natural stable
    identifier (no trade_id/order_id, and `net_balance` is a RUNNING
    total that shifts on re-pull whenever the broker posts a back-dated
    voucher — see `ingest_ledger_rows()`'s own docstring for why that
    rules out a content-addressed key). `seq` is the row's 0-based
    position within THIS pull's own parsed list, which only needs to
    be unique WITHIN one ingest call — `ingest_ledger_rows()` always
    deletes the whole (account, chunk) bucket before inserting, so
    this key's stability ACROSS pulls is irrelevant, only its
    uniqueness WITHIN one."""
    if report_type == "tradebook":
        trade_id = (row.get("trade_id") or "").strip()
        order_id = (row.get("order_id") or "").strip()
        exchange = (row.get("exchange") or "").strip().upper()
        if trade_id:
            return f"{exchange}:{order_id}:{trade_id}"
        # No trade_id at all — degrade to a composite of every field that
        # identifies a single fill rather than silently dropping the row.
        return (
            f"{exchange}:{order_id}:{row.get('symbol')}:{row.get('trade_date')}:"
            f"{row.get('quantity')}:{row.get('price')}"
        )
    if report_type == "pnl":
        return f"{row.get('symbol')}:{row.get('expiry')}:{pull_start}:{pull_end}"
    if report_type == "ledger":
        return f"{pull_start}:{pull_end}:{seq}"
    if report_type == "pnl_summary":
        # One row per (account, SEGMENT, pull range) — the unique index is
        # (account, report_type, dedup_key) with no segment column, so
        # `segment` must live INSIDE the key itself. Without it, an
        # account's Equity and Derivatives summary rows for the same
        # pull range would collide on this key and overwrite each other.
        return f"{row.get('segment')}:{pull_start}:{pull_end}"
    if report_type == "pnl_derived":
        # One row per (account, CONTRACT) — see the "Dhan-only: realized
        # P&L derived via FIFO" section below for why the contract
        # identity is `row["group_key"]` (NEVER `row["symbol"]`/`expiry`,
        # both unusable for Dhan's own tradebook rows — see that
        # section's own deviation note). Key stability across runs does
        # not matter: `write_dhan_derived_pnl_rows()` always deletes
        # every existing `pnl_derived` row for the account BEFORE
        # inserting the freshly recomputed set (same delete-then-insert
        # precedent as `report_type='ledger'`), since a full recompute
        # from the WHOLE tradebook history makes a per-run key unstable
        # by construction (a later trade can change an earlier contract's
        # already-settled realized figure, e.g. a corrected/late-posted
        # fill).
        return str(row.get("group_key"))
    raise ValueError(f"unknown report_type: {report_type!r}")

def build_pnl_summary_sync_row(masked_account: str, segment: str, charges: "float | None", *,
                                pull_start: date, pull_end: date,
                                broker: str = "kite") -> "dict | None":
    """Builds one `broker_pnl_history` row payload carrying the P&L
    statement's own Summary-block 'Charges' total for one
    (account, segment, pull range) — Kite's own authoritative figure,
    not a ledger-derived estimate (see this module's own section
    docstring above).

    A SEPARATE function from `build_sync_row()`, not a third branch
    inside it — same precedent as `build_ledger_sync_row()`: this row
    shares almost none of the per-symbol 'pnl' row's shape (no
    symbol/exchange/expiry/trade_date at all), and is built from a bare
    scalar the caller already extracted, not from a parsed CSV/XLSX
    row dict.

    `realized_pnl` DELIBERATELY holds the charges value here, not a
    P&L figure — the same "column meaning is report_type-dependent"
    convention `_fill_fields_for_row()` already uses for 'pnl' vs
    'tradebook' rows. This lets `get_pnl_by_account_month()` reuse the
    EXACT same `_pnl_ranked_latest_subquery()` + `func.sum(...
    realized_pnl)` SQL shape for charges as it already uses for gross
    P&L, rather than a second, JSON-extracting query. `raw_row` ALSO
    carries `{"charges": charges}`, for audit/forward-compat, matching
    `BrokerPnlHistory`'s own "raw_row never loses data" convention.

    Returns `None` — never a row with a fabricated `0.0` — when
    `charges` itself is `None` (the Summary block was absent/malformed
    for this pull), mirroring `build_ledger_sync_row()`'s own
    `None`-on-sentinel-row convention. The caller
    (`ingest_pnl_summary_row()`) treats a `None` return as a no-op."""
    if charges is None:
        return None
    dedup_key = build_dedup_key(
        "pnl_summary", row={"segment": segment}, pull_start=pull_start, pull_end=pull_end,
    )
    return {
        "broker": broker,
        "account": masked_account,
        "segment": segment,
        "report_type": "pnl_summary",
        "dedup_key": dedup_key,
        "symbol": None,
        "exchange": None,
        "instrument_type": None,
        "symbol_root": None,
        "expiry": None,
        "trade_date": None,
        "trade_id": None,
        "order_id": None,
        "pull_range_start": pull_start,
        "pull_range_end": pull_end,
        "buy_qty": None, "sell_qty": None,
        "buy_value": None, "sell_value": None,
        "realized_pnl": float(charges),
        "raw_row": {"charges": float(charges)},
        "updated_at": datetime.now(timezone.utc),
    }

def build_pnl_derived_sync_row(masked_account: str, group: dict, *, broker: str = "dhan") -> dict:
    """Builds one `broker_pnl_history` row payload for one derived-FIFO
    contract group — see `build_pnl_summary_sync_row()`'s own precedent
    for why this is a SEPARATE function from `build_sync_row()`, not a
    third branch inside it (a derived-pnl row shares almost none of the
    tradebook/pnl row's shape: no real `trade_id`/`order_id`/buy-sell-
    qty-value, and its `dedup_key` is the contract's OWN group identity,
    never a symbol/expiry/pull-range composite — see `build_dedup_key()`'s
    own `'pnl_derived'` branch)."""
    return {
        "broker": broker,
        "account": masked_account,
        "segment": group.get("segment") or "equity",
        "report_type": "pnl_derived",
        "dedup_key": build_dedup_key("pnl_derived", row={"group_key": group["group_key"]}),
        "symbol": group.get("display_symbol"),
        "exchange": group.get("exchange"),
        "instrument_type": group.get("instrument_type"),
        "symbol_root": group.get("underlying_root"),
        "expiry": group.get("expiry"),
        "trade_date": None,
        "trade_id": None,
        "order_id": None,
        "pull_range_start": None,
        "pull_range_end": None,
        "buy_qty": None, "sell_qty": None,
        "buy_value": None, "sell_value": None,
        "realized_pnl": group.get("realized_pnl"),
        "raw_row": {
            "method": "fifo_derived_v1",
            "group_key": group.get("group_key"),
            "event_count": group.get("event_count"),
            "open_qty": group.get("open_qty"),
            "gaps": group.get("gaps") or [],
        },
        "updated_at": datetime.now(timezone.utc),
    }
