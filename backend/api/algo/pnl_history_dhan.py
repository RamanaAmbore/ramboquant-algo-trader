"""Dhan tradebook grouping, contract metadata and FIFO replay helpers for derived realised P&L.

Extracted verbatim from backend/api/algo/pnl_history.py (no behaviour change);
the facade re-exports every name below.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import re
from backend.api.algo.pnl_history_rows import _parse_float_cell


_DHAN_NO_EXPIRY_SENTINEL = "1970-01-01"

def _dhan_security_key(dhan_raw: dict) -> str:
    """Stable per-contract FIFO grouping key for one Dhan tradebook row's
    OWN raw fields (`raw_row["_dhan_raw"]`) — see this section's own
    deviation note for why this is never the stored `symbol` column.

    Preference order: `securityId` (Dhan's own numeric instrument
    identifier — stable per exact contract, confirmed live), EXCLUDING
    the literal `"0"` sentinel (confirmed live on a non-tradebook
    inventory-credit row — a bare `securityId` check alone would
    collide every such row from every symbol onto one group); then
    `isin` (populated for equity); then `customSymbol` (Dhan's own
    free-text description, e.g. `"INDIGO 30 JUN 4100 PUT"` — always
    present on a real trade row)."""
    sec_id = str(dhan_raw.get("securityId") or "").strip()
    if sec_id and sec_id != "0":
        return f"sec:{sec_id}"
    isin = str(dhan_raw.get("isin") or "").strip()
    if isin:
        return f"isin:{isin}"
    custom = str(dhan_raw.get("customSymbol") or "").strip().upper()
    if custom:
        return f"csym:{custom}"
    return "unknown"

def _dhan_exchange_time(dhan_raw: dict, fallback_date: "date | None") -> datetime:
    """Real intraday trade timestamp, for FIFO ordering WITHIN one
    calendar day — see this section's own module note: a same-day
    sell-to-open then buy-to-cover (confirmed live, DH6847's INDIGO
    4100 PUT leg) is ordered WRONG by `trade_date` alone (both rows
    share one date). Falls back to midnight of `fallback_date` (never
    raises) when `exchangeTime` is absent or unparseable."""
    ts = dhan_raw.get("exchangeTime")
    if ts:
        try:
            return datetime.fromisoformat(str(ts).strip())
        except ValueError:
            pass
    if fallback_date:
        return datetime.combine(fallback_date, datetime.min.time())
    return datetime.min

def _dhan_contract_expiry(dhan_raw: dict) -> "date | None":
    """Real per-contract expiry from Dhan's own `drvExpiryDate` field —
    confirmed populated on every live row (options AND equity). Treats
    Dhan's own `"1970-01-01"` placeholder (confirmed live on every
    non-F&O row) as "no expiry", never a real date — the same sentinel-
    handling convention `_dhan_ledger_particulars()` in
    `scripts/dhan_pnl_sync.py` already applies to a DIFFERENT Dhan
    placeholder field."""
    raw_expiry = str(dhan_raw.get("drvExpiryDate") or "").strip()
    if not raw_expiry or raw_expiry == _DHAN_NO_EXPIRY_SENTINEL:
        return None
    try:
        return datetime.strptime(raw_expiry, "%Y-%m-%d").date()
    except ValueError:
        return None

def _dhan_instrument_classify(dhan_raw: dict) -> str:
    """`'option'` | `'future'` | `'equity'`, from Dhan's own `instrument`
    field (e.g. `"OPTSTK"`, `"FUTIDX"`, `"EQUITY"` — confirmed live)."""
    instrument = str(dhan_raw.get("instrument") or "").strip().upper()
    if instrument.startswith("OPT"):
        return "option"
    if instrument.startswith("FUT"):
        return "future"
    return "equity"

# Matches Dhan's own `customSymbol` free-text shape for an option or
# future, e.g. "INDIGO 30 JUN 4100 PUT" / "CRUDEOIL 19 JAN FUT" — used
# ONLY to resolve the underlying's OWN exchange symbol for an OHLCV spot
# lookup at implicit expiry settlement (gap #1). NEVER used to
# reconstruct a Kite-style F&O tradingsymbol for `daily_book` matching
# (gap #2) — see this section's own deviation note for why that
# reconstruction is refused outright.
_DHAN_DERIVATIVE_CUSTOM_SYMBOL_RE = re.compile(
    r"^(?P<root>.+?)\s+\d{1,2}\s+[A-Z]{3}(?:\s+[\d.]+)?\s+(CALL|PUT|FUT)$"
)

def _dhan_underlying_root(custom_symbol: "str | None", is_derivative: bool) -> "str | None":
    """Best-effort underlying root for an OHLCV spot lookup only — see
    the regex's own comment. Returns `None` (never a guess) when the
    free-text shape doesn't match what's expected."""
    cs = (custom_symbol or "").strip()
    if not cs:
        return None
    if not is_derivative:
        return cs.upper()
    m = _DHAN_DERIVATIVE_CUSTOM_SYMBOL_RE.match(cs.upper())
    return m.group("root").strip() if m else None

def _dhan_build_contract_meta(dhan_raw: dict, exchange: "str | None") -> dict:
    """Pure — builds one group's contract metadata from its FIRST
    tradebook row's own `_dhan_raw` fields (every row in one group
    describes the identical contract by construction of
    `_dhan_security_key()`, so there is nothing to reconcile across
    rows)."""
    instrument_type = _dhan_instrument_classify(dhan_raw)
    expiry = _dhan_contract_expiry(dhan_raw)
    opt_type = str(dhan_raw.get("drvOptionType") or "").strip().upper()
    strike = _parse_float_cell(dhan_raw.get("drvStrikePrice"))
    custom_symbol = str(dhan_raw.get("customSymbol") or "").strip()
    is_derivative = instrument_type in ("option", "future")
    exch = (exchange or "").strip().upper()
    return {
        "instrument_type": instrument_type,
        "expiry": expiry,
        "opt_type": opt_type if opt_type in ("CALL", "PUT") else None,
        "strike": strike,
        "custom_symbol": custom_symbol,
        "underlying_root": _dhan_underlying_root(custom_symbol, is_derivative),
        "exchange": exch,
        "is_mcx": exch == "MCX",
    }

def _dhan_option_intrinsic_value(group_meta: dict, spot: float) -> float:
    """Per-unit intrinsic value at expiry. NEVER called with an unknown
    `spot` — callers (`_dhan_settle_group_at_expiry()`) must gate on
    that FIRST; defaulting to 0.0 on an unknown spot here would silently
    fabricate an OTM-shaped full-premium profit/loss, the exact failure
    mode gap #1 of the operator brief calls out."""
    strike = group_meta.get("strike")
    if strike is None:
        return 0.0
    if group_meta.get("opt_type") == "CALL":
        return max(0.0, spot - strike)
    if group_meta.get("opt_type") == "PUT":
        return max(0.0, strike - spot)
    return 0.0

def _opposite_sign(a: float, b: float) -> bool:
    return (a > 0 and b < 0) or (a < 0 and b > 0)

def _dhan_fifo_replay_trades(
    events: "list[dict]", lots: "list[list[float]]", is_equity: bool,
) -> "tuple[float, list[dict], list[dict]]":
    """Replays one group's BUY/SELL trade events (already sorted
    ascending by `_dhan_exchange_time()`) against the FIFO lot queue
    `lots` (`[signed_qty, price]` pairs — positive=long, negative=short;
    MUTATED in place, possibly pre-seeded by the caller with a gap-#2
    opening lot). A lot's magnitude shrinks toward 0 as opposing trades
    match against it (oldest lot first = FIFO); fully-matched lots are
    popped. Returns `(realized_total, realized_events, gaps)` for the
    trade-replay phase only — implicit expiry settlement is a SEPARATE
    function (`_dhan_settle_group_at_expiry()`), kept apart purely to
    keep each function's own cyclomatic complexity under this project's
    radon gate.

    Gap #2 (insufficient opening inventory): triggered the instant a
    NON-INTRADAY EQUITY trade would push the net position negative (a
    real CNC/delivery cash trade can never go short) and the pre-seeded
    lot (if any) still doesn't cover it. The uncovered quantity is
    EXCLUDED (dropped, never pushed as a fabricated short lot) and
    logged — never defaulted to a 100%-profit/loss close. F&O is
    exempt: a SELL with no prior lot there is a legitimate sell-to-open
    (short). An INTRADAY (MIS) equity trade is ALSO exempt — Dhan's own
    `productType` field (confirmed populated on every live row)
    distinguishes a genuine same-day equity short (legal, common) from
    a real missing-opening-inventory gap; without this exemption an
    intraday short's SELL would be wrongly excluded as a gap AND its
    covering BUY would be wrongly pushed as a phantom long lot that
    could later silently match against an UNRELATED real sale."""
    realized_total = 0.0
    realized_events: "list[dict]" = []
    gaps: "list[dict]" = []
    for ev in events:
        delta = ev["qty"] if ev["side"] == "BUY" else -ev["qty"]
        price = ev["price"]
        while delta != 0 and lots and _opposite_sign(lots[0][0], delta):
            lot = lots[0]
            match_qty = min(abs(lot[0]), abs(delta))
            pnl = (
                match_qty * (price - lot[1]) if lot[0] > 0
                else match_qty * (lot[1] - price)
            )
            realized_total += pnl
            realized_events.append({
                "event_type": "trade_close", "qty": match_qty,
                "realized_pnl": pnl, "trade_date": ev["trade_date"],
            })
            lot[0] += -match_qty if lot[0] > 0 else match_qty
            delta += -match_qty if delta > 0 else match_qty
            if lot[0] == 0:
                lots.pop(0)
        if delta == 0:
            continue
        net_before = sum(l[0] for l in lots)
        equity_short_check_applies = is_equity and ev.get("product_type") != "INTRADAY"
        if equity_short_check_applies and (net_before + delta) < 0:
            gaps.append({
                "reason": "insufficient opening inventory for a SELL "
                          "(equity cannot go short on a real cash trade)",
                "qty_uncovered": abs(delta), "trade_date": ev["trade_date"],
            })
            continue
        lots.append([delta, price])
    return realized_total, realized_events, gaps

def _dhan_settle_group_at_expiry(
    group_meta: dict, as_of: date, lots: "list[list[float]]",
    spot_lookup_value: "float | None",
) -> "tuple[float, list[dict], list[dict], float, float | None]":
    """Implicit expiry settlement (gap #1) for whatever net-open F&O lot
    survives `_dhan_fifo_replay_trades()`. Read-only over `lots` (never
    mutates it — the caller decides whether the group's open position is
    now flat from the returned `open_qty`). Returns `(extra_realized,
    extra_events, extra_gaps, open_qty, open_avg_cost)`.

    Settles ONLY when the contract's own `expiry` is STRICTLY before
    `as_of` and a net position actually remains. An MCX option is
    excluded-and-logged rather than intrinsic-value-settled (it devolves
    into a future, not a cash settlement). An unresolved `spot_lookup_
    value` is excluded-and-logged — NEVER defaulted to an OTM-shaped
    zero, which would fabricate a full-premium profit/loss for a
    contract whose real settlement outcome this function cannot
    confirm."""
    expiry = group_meta.get("expiry")
    open_qty = sum(l[0] for l in lots)
    open_avg_cost = (
        sum(abs(l[0]) * l[1] for l in lots) / sum(abs(l[0]) for l in lots)
        if open_qty != 0 else None
    )
    if not expiry or expiry >= as_of or open_qty == 0:
        return 0.0, [], [], open_qty, open_avg_cost

    if group_meta.get("is_mcx") and group_meta["instrument_type"] == "option":
        gap = {
            "reason": "MCX option devolves into a future at expiry; "
                      "intrinsic-value settlement not applicable",
            "qty": open_qty, "expiry": expiry,
        }
        return 0.0, [], [gap], open_qty, open_avg_cost

    if spot_lookup_value is None:
        gap = {
            "reason": "expiry settlement unresolved: no underlying "
                      "settlement/close price available",
            "qty": open_qty, "expiry": expiry,
        }
        return 0.0, [], [gap], open_qty, open_avg_cost

    if group_meta["instrument_type"] == "option":
        settle_price = _dhan_option_intrinsic_value(group_meta, spot_lookup_value)
        event_type = "expiry_itm" if settle_price > 0 else "expiry_otm"
    else:
        settle_price = spot_lookup_value
        event_type = "expiry_settlement"
    pnl = open_qty * (settle_price - open_avg_cost)
    event = {
        "event_type": event_type, "qty": open_qty,
        "realized_pnl": pnl, "trade_date": expiry,
    }
    return pnl, [event], [], 0.0, None

@dataclass
class DhanFifoGroupResult:
    realized_pnl: float
    realized_events: "list[dict]"
    gaps: "list[dict]"
    open_qty: float
    open_avg_cost: "float | None"

def _fifo_process_dhan_group(
    events: "list[dict]", *, group_meta: dict, as_of: date,
    seed: "dict | None", spot_lookup_value: "float | None",
) -> DhanFifoGroupResult:
    """Pure FIFO engine for ONE (account, contract) group — trade replay
    (`_dhan_fifo_replay_trades()`) followed by implicit expiry
    settlement (`_dhan_settle_group_at_expiry()`). No DB/I-O access; see
    those two functions' own docstrings for gap #1/#2 handling."""
    lots: "list[list[float]]" = []
    if seed and seed.get("qty"):
        lots.append([float(seed["qty"]), float(seed["price"])])
    is_equity = group_meta["instrument_type"] == "equity"
    realized_total, realized_events, gaps = _dhan_fifo_replay_trades(events, lots, is_equity)
    extra_pnl, extra_events, extra_gaps, open_qty, open_avg_cost = _dhan_settle_group_at_expiry(
        group_meta, as_of, lots, spot_lookup_value,
    )
    return DhanFifoGroupResult(
        realized_pnl=realized_total + extra_pnl,
        realized_events=realized_events + extra_events,
        gaps=gaps + extra_gaps,
        open_qty=open_qty, open_avg_cost=open_avg_cost,
    )

async def _fetch_dhan_tradebook_rows_raw(masked_account: "str | None" = None) -> "list[dict]":
    """Raw `broker_pnl_history` tradebook rows for Dhan, as plain dicts —
    pure I/O, no FIFO logic. Uses THIS process's own local database
    directly (`backend.api.database.async_session`), matching the
    existing Dhan-specific precedent `get_dhan_tradebook_realized_pnl()`
    already established (NOT `get_accumulated_pnl()`'s broker-agnostic
    dev→prod cross-DB gate — there is no equivalent need here, since
    this derivation always runs against the one database it reads
    `daily_book`/OHLCV from in the SAME process)."""
    from sqlalchemy import select
    from backend.api.models import BrokerPnlHistory
    from backend.api.database import async_session

    T = BrokerPnlHistory
    filters = [T.broker == "dhan", T.report_type == "tradebook"]
    if masked_account:
        filters.append(T.account == masked_account)

    async with async_session() as session:
        result = await session.execute(
            select(
                T.account, T.exchange, T.symbol, T.trade_date,
                T.buy_qty, T.sell_qty, T.buy_value, T.sell_value, T.raw_row,
            ).where(*filters)
        )
        rows = result.all()

    return [
        {
            "account": r.account, "exchange": r.exchange, "symbol": r.symbol,
            "trade_date": r.trade_date, "buy_qty": r.buy_qty, "sell_qty": r.sell_qty,
            "buy_value": r.buy_value, "sell_value": r.sell_value, "raw_row": r.raw_row,
        }
        for r in rows
    ]

def _dhan_group_tradebook_rows(rows: "list[dict]") -> "dict[tuple[str, str], dict]":
    """Groups raw tradebook rows into one bucket per (masked_account,
    group_key) — see `_dhan_security_key()`. Pure, no DB access. Returns
    `{(account, group_key): {"events": [...], "meta": {...},
    "resolved_symbol": str | None}}`, `events` sorted ascending by real
    trade timestamp."""
    groups: "dict[tuple[str, str], dict]" = {}
    for row in rows:
        raw = row.get("raw_row") or {}
        dhan_raw = raw.get("_dhan_raw") or {}
        key = _dhan_security_key(dhan_raw)
        gkey = (row["account"], key)
        bucket = groups.setdefault(gkey, {"events": [], "meta": None, "resolved_symbol": None})
        is_buy = bool(row.get("buy_qty"))
        qty = row.get("buy_qty") if is_buy else row.get("sell_qty")
        value = row.get("buy_value") if is_buy else row.get("sell_value")
        qty_f = float(qty) if qty is not None else 0.0
        if qty_f <= 0:
            continue
        price = float(value) / qty_f if value is not None else 0.0
        ts = _dhan_exchange_time(dhan_raw, row.get("trade_date"))
        bucket["events"].append({
            "side": "BUY" if is_buy else "SELL", "qty": qty_f, "price": price,
            "trade_date": row.get("trade_date"), "ts": ts,
            # `productType` (confirmed populated on every live row) —
            # distinguishes a genuine same-day equity short (MIS/
            # INTRADAY, legal) from a real missing-opening-inventory
            # gap (CNC/delivery). See `_dhan_fifo_replay_trades()`'s
            # own docstring.
            "product_type": str(dhan_raw.get("productType") or "").strip().upper(),
        })
        if bucket["meta"] is None:
            bucket["meta"] = _dhan_build_contract_meta(dhan_raw, row.get("exchange"))
        if not bucket["resolved_symbol"] and row.get("symbol"):
            bucket["resolved_symbol"] = row["symbol"]
    for bucket in groups.values():
        bucket["events"].sort(key=lambda e: e["ts"])
    return groups

async def _dhan_default_opening_lot_lookup(
    raw_account: str, group_meta: dict, before_date: "date | None" = None,
) -> "dict | None":
    """Default `opening_lot_lookup` (gap #2) — resolves a pre-window
    opening lot from `daily_book`'s EARLIEST row for (raw_account,
    `group_meta["resolved_symbol"]`) that is STRICTLY BEFORE
    `before_date` (the group's own first tradebook event's `trade_date`).
    `resolved_symbol` is the group's own stored `symbol` DB column value
    (populated only when Dhan's tradingsymbol resolution succeeded for
    at least one trade in the group) — NEVER a Kite-style tradingsymbol
    reconstructed from Dhan's raw `customSymbol`/strike/expiry fields
    (see this section's own deviation note for why that reconstruction
    is refused). `daily_book` stores the account UNMASKED (confirmed
    live, 2026-11-30), hence the `raw_account` parameter.

    The `before_date` bound matters: a `daily_book` row DATED ON day D
    already reflects every trade THROUGH day D (it's an end-of-day
    snapshot), so seeding from the earliest row with NO date bound would
    double-count any trade that happened on or before that same row's
    own date — confirmed on real live data (HFCL's first `daily_book`
    positions row and its first tradebook BUY share the exact same
    date, 2026-06-18). Without this bound, seeding ~30 shares and then
    replaying those same 3 BUYs on top of the seed would silently
    overstate the opening inventory by one full day's worth of trades.
    `before_date=None` (no bound) is accepted for callers with no event
    to anchor against — never used by the real orchestration path.

    Returns `None` — never a guess — when `resolved_symbol` is absent or
    no matching `daily_book` row exists strictly before `before_date`."""
    resolved_symbol = group_meta.get("resolved_symbol")
    if not resolved_symbol:
        return None
    from sqlalchemy import select
    from backend.api.models import DailyBook
    from backend.api.database import async_session

    filters = [
        DailyBook.account == raw_account,
        DailyBook.symbol == resolved_symbol,
        DailyBook.kind.in_(("holdings", "positions")),
        DailyBook.avg_cost.isnot(None),
    ]
    if before_date is not None:
        filters.append(DailyBook.date < before_date)

    async with async_session() as session:
        row = (await session.execute(
            select(DailyBook.qty, DailyBook.avg_cost)
            .where(*filters)
            .order_by(DailyBook.date.asc())
            .limit(1)
        )).first()
    if row is None or not row[0] or row[1] is None:
        return None
    return {"qty": float(row[0]), "price": float(row[1])}

async def _dhan_default_spot_lookup(group_meta: dict) -> "float | None":
    """Default `spot_lookup` (gap #1) — the underlying's own OHLCV close
    price on the contract's `expiry` date, via `get_or_fetch_daily(
    db_only=True)` (Tier 1/2 ONLY — NEVER a live broker call from a
    batch derivation run; see CLAUDE.md's "no T+0 broker downloads"
    guard). Resolves the underlying's exchange symbol from `group_meta[
    "underlying_root"]` (best-effort, parsed from Dhan's own
    `customSymbol` — see `_dhan_underlying_root()`) against the group's
    OWN cash exchange (NFO/BFO -> NSE/BSE; anything else unchanged).
    Returns `None` — never a guess — on any miss, parse failure, or
    exception."""
    root = group_meta.get("underlying_root")
    expiry = group_meta.get("expiry")
    if not root or not expiry:
        return None
    cash_exchange = {"NFO": "NSE", "BFO": "BSE"}.get(
        group_meta.get("exchange") or "", group_meta.get("exchange") or "NSE",
    )
    try:
        from backend.api.persistence.ohlcv_store import get_or_fetch_daily
        bars = await get_or_fetch_daily(root, cash_exchange, expiry, expiry, db_only=True)
    except Exception:
        return None
    for bar in bars:
        if bar.get("date") == expiry.isoformat():
            close = bar.get("close")
            return float(close) if close is not None else None
    return None
