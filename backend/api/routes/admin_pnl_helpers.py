"""Admin P&L benchmark and CSV-upload pure helpers.

Extracted verbatim from the routes facade (no behaviour change); the facade re-exports every name.
"""
from datetime import date as dt_date
from typing import Any
from litestar.exceptions import HTTPException


def _pnl_safe_float(v: Any) -> float:
    """Cast a DB value to float safely, defaulting to 0.0."""
    try:
        return float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


# daily_book plus `end_pnl`: total_pnl is a running figure per snapshot, so it
# counts only at the period end (the last date in range per account and kind; a
# flat day's `positions_empty` marker counts as a positions date). day_pnl sums.
_PNL_SOURCE_SQL = """(
    SELECT d.*, CASE WHEN d.date = e.end_date THEN d.total_pnl ELSE 0 END AS end_pnl
    FROM daily_book d
    JOIN (SELECT account, CASE kind WHEN 'positions_empty' THEN 'positions' ELSE kind END AS kind,
                 MAX(date) AS end_date
          FROM daily_book
          WHERE date BETWEEN :d_from AND :d_to
            AND kind IN ('holdings','positions','positions_empty')
          GROUP BY 1, 2) e
      ON e.account = d.account AND e.kind = d.kind
) AS book"""


def _pnl_build_where(
    seg_filter: str,
    kind_filter: str,
) -> tuple[str, str]:
    """Build WHERE clause fragments; returns (base_where, pnl_where)."""
    seg_clause  = " AND segment = :segment"  if seg_filter  != "all" else ""
    kind_clause = " AND kind = :kind"         if kind_filter != "all" else ""
    base_where  = f"date BETWEEN :d_from AND :d_to{seg_clause}{kind_clause}"
    pnl_where   = f"{base_where} AND kind IN ('holdings','positions')"
    return base_where, pnl_where


def _admin_pnl_sample_rows(rows_to_upsert: list) -> list:
    """Build the 3-row sample for the PnlCsvUploadResponse.

    Filters out internal-only keys (payload_json, captured_at) and
    coerces non-numeric / non-None values to str so msgspec can encode.
    """
    return [
        {k: (str(v) if not isinstance(v, (int, float, type(None))) else v)
         for k, v in r.items()
         if k not in ("payload_json", "captured_at")}
        for r in rows_to_upsert[:3]
    ]


def _admin_build_close_series(raw: list, base_close: float) -> "list[dict]":
    """Build the normalised close series from raw historical data bars.

    Each entry: {date, close, pct_change_from_start}.
    """
    closes: list[dict] = []
    for bar in raw:
        c = float(bar.get("close") or bar.get("close_price") or 0)
        d = bar.get("date")
        date_str = d.date().isoformat() if hasattr(d, "date") else str(d)[:10]
        pct = ((c / base_close) - 1.0) * 100.0 if base_close else 0.0
        closes.append({"date": date_str, "close": c, "pct_change_from_start": round(pct, 4)})
    return closes


def _admin_benchmark_date_strs(
    from_date: "str | None",
    to_date: "str | None",
) -> "tuple[str, str]":
    """Compute (from_str, to_str) ISO date strings for the benchmark window.

    Defaults: to = today IST, from = 30 days prior.
    """
    from datetime import timedelta
    from backend.shared.helpers.date_time_utils import timestamp_indian
    today_str = timestamp_indian().date().isoformat()
    to_str    = (to_date   or "").strip() or today_str
    from_str  = (from_date or "").strip() or (
        dt_date.fromisoformat(to_str) - timedelta(days=30)
    ).isoformat()
    return from_str, to_str


def _admin_benchmark_parse_window(
    from_date: "str | None",
    to_date: "str | None",
    symbols: str,
) -> "tuple[str, str, object, object, list[str]]":
    """Parse + validate the pnl_benchmarks query params.

    Returns (from_str, to_str, d_from, d_to, requested_symbols).
    Raises HTTPException(422) on invalid dates or unknown symbols.
    """
    from_str, to_str = _admin_benchmark_date_strs(from_date, to_date)
    try:
        d_from = dt_date.fromisoformat(from_str)
        d_to   = dt_date.fromisoformat(to_str)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid date: {exc}")
    if d_from > d_to:
        raise HTTPException(
            status_code=422,
            detail=f"from ({from_str}) must be <= to ({to_str})",
        )
    requested = [s.strip() for s in symbols.split(",") if s.strip()]
    unknown   = [s for s in requested if s not in BENCHMARK_TOKENS]
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown benchmark(s): {', '.join(unknown)}. "
                   f"Valid: {', '.join(BENCHMARK_TOKENS)}",
        )
    return from_str, to_str, d_from, d_to, requested


# Column aliases for the Kite Console CSV (column names vary by report type).
_PNL_COL: dict[str, list[str]] = {
    "tradingsymbol": ["tradingsymbol", "trading symbol", "symbol"],
    "exchange":      ["exchange"],
    "qty":           ["open quantity", "quantity", "open_quantity"],
    "avg_cost":      ["open average", "open average price", "average_price", "buy average"],
    "ltp":           ["previous closing price", "last price", "ltp"],
    "day_pnl":       ["unrealized p&l", "unrealized pnl", "day_pnl"],
    "total_pnl":     ["realized p&l", "realized pnl", "total_pnl"],
}


_TS_ALIASES = {"tradingsymbol", "trading symbol", "symbol"}


def _extract_upload_fields(data: object) -> "tuple[str, str, UploadFile | None]":
    """Extract (account_val, date_val, file_upload) from a multipart payload.

    Litestar may deliver multipart as a dict or as an object with attributes
    depending on version — handle both.
    """
    if isinstance(data, dict):
        account_val: str = data.get("account", "") or ""
        date_val:    str = data.get("date",    "") or ""
        file_upload      = data.get("file")
    else:
        account_val = getattr(data, "account", "") or ""
        date_val    = getattr(data, "date",    "") or ""
        file_upload = getattr(data, "file",    None)
    return account_val.strip(), date_val.strip(), file_upload


def _resolve_upload_date(date_val: str) -> "dt_date":
    """Parse *date_val* into a ``dt_date``.

    Accepts empty string / ``'today'`` (returns today IST) or ISO-format
    ``'YYYY-MM-DD'``.  Raises HTTPException(422) on bad input.
    """
    from backend.shared.helpers.date_time_utils import timestamp_indian
    today_str = timestamp_indian().date().isoformat()
    if not date_val or date_val.lower() == "today":
        return dt_date.fromisoformat(today_str)
    try:
        return dt_date.fromisoformat(date_val)
    except ValueError:
        raise HTTPException(
            status_code=422, detail=f"Invalid date: {date_val!r} — use YYYY-MM-DD"
        )


def _decode_csv_bytes(raw_bytes: bytes) -> str:
    """Decode *raw_bytes* as UTF-8-sig or fall back to CP1252."""
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw_bytes.decode("cp1252", errors="replace")


def _validate_csv_headers(reader: "csv.DictReader") -> None:  # type: ignore[name-defined]
    """Raise HTTPException(422) when required columns are absent."""
    if reader.fieldnames is None:
        raise HTTPException(status_code=422, detail="CSV has no header row")
    lower_fields = {f.strip().lower() for f in reader.fieldnames}
    missing: list[str] = []
    if not (lower_fields & _TS_ALIASES):
        missing.append("tradingsymbol (or 'Trading Symbol' / 'Symbol')")
    if "exchange" not in lower_fields:
        missing.append("exchange")
    if missing:
        raise HTTPException(
            status_code=422,
            detail=f"CSV missing required columns: {missing}",
        )


def _csv_col_val(row: dict, aliases: list[str]) -> "str | None":
    """Return the first matching value from *row* given a list of column aliases."""
    for alias in aliases:
        for k, v in row.items():
            if k.strip().lower() == alias:
                return v
    return None


def _csv_float(s: "str | None") -> "float | None":
    """Parse a numeric string that may contain commas; return None on failure."""
    if not s:
        return None
    try:
        return float(str(s).replace(",", "").strip())
    except ValueError:
        return None


def _build_pnl_upsert_row(
    raw_row: dict,
    target: "dt_date",
    account_val: str,
    now_utc: "datetime",  # type: ignore[name-defined]
) -> "dict | None":
    """Convert one CSV row to an upsert dict; return None to signal skip."""
    from backend.api.algo.daily_snapshot import kite_seg_from_exchange
    from datetime import datetime, timezone  # noqa: F401 (datetime used in caller)

    symbol   = (_csv_col_val(raw_row, _PNL_COL["tradingsymbol"]) or "").strip()
    exchange = (_csv_col_val(raw_row, _PNL_COL["exchange"])   or "").strip().upper()
    if not symbol or not exchange:
        return None
    qty_raw = _csv_float(_csv_col_val(raw_row, _PNL_COL["qty"]))
    return {
        "date":         target,
        "account":      account_val,
        "segment":      kite_seg_from_exchange(exchange),
        "kind":         "holdings",
        "symbol":       symbol,
        "exchange":     exchange,
        "qty":          int(qty_raw) if qty_raw is not None else 0,
        "avg_cost":     _csv_float(_csv_col_val(raw_row, _PNL_COL["avg_cost"])),
        "ltp":          _csv_float(_csv_col_val(raw_row, _PNL_COL["ltp"])),
        "day_pnl":      _csv_float(_csv_col_val(raw_row, _PNL_COL["day_pnl"])),
        "total_pnl":    _csv_float(_csv_col_val(raw_row, _PNL_COL["total_pnl"])),
        "payload_json": None,
        "captured_at":  now_utc,
    }


# Map of user-facing name → (kite_symbol_label, instrument_token).
# Tokens verified against Kite's NSE/BSE index instrument dump (2025).
# NSE indices: NIFTY 50 = 256265, BANK NIFTY = 260105,
#              NIFTY MIDCAP 100 = 259849, NIFTY SMALLCAP 100 = 256777
# BSE index:   SENSEX = 265
BENCHMARK_TOKENS: dict[str, tuple[str, int]] = {
    "NIFTY 50":           ("NSE:NIFTY 50",           256265),
    "BANK NIFTY":         ("NSE:NIFTY BANK",          260105),
    "NIFTY MIDCAP 100":   ("NSE:NIFTY MIDCAP 100",    259849),
    "NIFTY SMALLCAP 100": ("NSE:NIFTY SMALLCAP 100",  256777),
    "SENSEX":             ("BSE:SENSEX",               265),
}


def _benchmark_cache_key(symbol: str, from_str: str, to_str: str) -> tuple[str, str, str, str]:
    from backend.shared.helpers.date_time_utils import timestamp_indian
    today = timestamp_indian().date().isoformat()
    return (symbol, from_str, to_str, today)
