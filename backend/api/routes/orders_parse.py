"""
Postback / preflight payload parsers and quantity-unit helpers.

Moved verbatim from orders.py (no behaviour change); orders re-exports
every name. Route handlers, patched names and stateful pieces stay in orders.
This module never imports from orders.
"""

from backend.shared.exchanges import exch_or_default
from backend.api.routes.orders_helpers import _EXCHANGES
from backend.api.routes.orders_helpers import _TXN_TYPES
from backend.shared.exchanges import is_commodity_exchange
from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.utils import mask_account
from litestar.exceptions import HTTPException

logger = get_logger("backend.api.routes.orders")


from backend.api.routes.orders_helpers import _MCX_LOTS_CONVENTION_BROKERS  # noqa: E402  (#97 one set)


def _mcx_postback_qty_to_contracts(exchange: str, symbol: str, qty, broker: str) -> int:
    """Convert a provisional MCX/NCO postback fill quantity from LOTS to
    CONTRACTS before it's used downstream (position_filled broadcast,
    post-fill refresh poll). Mirrors the lots→contracts pattern already
    used for the enriched positions DataFrame in
    `backend/brokers/broker_apis.py:_annotate_lot_size` — Kite/Dhan ship
    MCX order/postback quantity in lots, same as their intraday position
    fields (docs/reference/orders-chase.md "Option qty vs lot_size"); NFO/CDS/BFO/equity qty is
    already in contracts and passes through unchanged.

    `broker` gates the conversion — INVERTED allow-list design (fixed
    2026-09, was a Groww-only deny-list): only convert for brokers
    CONFIRMED to ship MCX quantity in lots (`_MCX_LOTS_CONVENTION_BROKERS`
    = kite, dhan). Every other broker identifier — Groww (confirmed
    CONTRACTS for all exchanges), paper/simulated fanout (`broker="paper"`,
    AlgoOrder quantities are already in contracts — see
    `orders_place.py:_ticket_validate_input`), or any future/unknown
    broker string — passes through unconverted by default. This is the
    safer general shape: a new caller that forgets to pass a real broker
    id gets correct (unconverted) behaviour instead of a silent double
    conversion. Previously the deny-list ("skip only for groww") meant
    paper-mode's hardcoded `broker="kite"` (used to reuse Kite's postback
    fanout wiring) incorrectly triggered a lots→contracts multiply on
    quantities that were never in lots to begin with, doubling MCX
    quantities in paper mode.

    Returns `qty` unchanged (best-effort) when the lot-size cache is cold,
    the broker isn't in the lots-convention allow-list, or the exchange
    isn't MCX/NCO — never raises.
    """
    try:
        _qty_int = int(qty or 0)
    except (TypeError, ValueError):
        return 0
    if not is_commodity_exchange(exchange):
        return _qty_int
    if str(broker or "").lower() not in _MCX_LOTS_CONVENTION_BROKERS:
        return _qty_int
    try:
        from backend.brokers.adapters.kite import _LOT_INDEX
        lot_size = _LOT_INDEX.get((exchange, symbol), 0)
        if lot_size > 1:
            return _qty_int * lot_size
        logger.warning(
            f"[MCX-POSTBACK-QTY] cold/missing lot_size for {exchange}/{symbol} — "
            f"passing provisional qty={_qty_int} through unconverted"
        )
    except Exception as _lex:
        logger.warning(f"[MCX-POSTBACK-QTY] lot_size lookup failed for {exchange}/{symbol}: {_lex}")
    return _qty_int


_PB_RAW_PAYLOAD_SENSITIVE_KEYS = ("dhanClientId",)


def _pb_redact_payload_for_log(body: dict) -> dict:
    """Shallow-copy a raw broker postback payload with sensitive id
    fields redacted, for logging only — `body` itself is returned
    untouched to every real caller (`_rco_parse_dhan_postback_body`,
    `_groww_parse_payload`), which need the raw value for account
    routing.

    2026-10-24 Dhan-numeric-id gap: Dhan's `dhanClientId` is purely
    numeric, a shape the centralized `_AccountMaskFilter` (log_store.py)
    can't catch inside a dumped dict's `repr()` — that filter's regex
    only matches `[A-Z]{2}[A-Z0-9]{4,8}`-shaped codes, and `mask_account()`
    itself is a scalar-string mask, not a find-and-replace-inside-a-blob
    tool.

    2026-10-24, amended same day: now that `register_accounts()` aliases
    each account's raw numeric `client_id` to that account's own
    already-computed mask (`backend/shared/helpers/utils.py`), masking
    this value in place produces a genuinely useful, distinguishable
    string (e.g. `D1####`) instead of the useless all-`#` the scalar
    fallback would have produced — so this masks in place rather than
    redacting the key outright, keeping the payload dump structurally
    complete. `mask_account()` falls back to the scalar (all-digits-
    masked) mask on its own if the alias hasn't been registered yet
    (e.g. before the first `Connections.rebuild_from_db()` call), so
    this is safe either way. Groww's payload carries no account
    identifier at all (per this route's own docstring) — a no-op for it
    today, kept generic so a future same-shaped Groww field is covered
    too.
    """
    if not isinstance(body, dict):
        return body
    return {
        k: (mask_account(str(v)) if k in _PB_RAW_PAYLOAD_SENSITIVE_KEYS and v is not None else v)
        for k, v in body.items()
    }


def _rco_parse_dhan_postback_body(body: dict) -> "tuple[str, str, str, str, str, object, object, str, str]":
    """Extract canonical (order_id, account, kite_status, kite_symbol, txn,
    qty, price, kite_exchange, status_message) from a Dhan postback payload.
    """
    order_id = str(body.get("orderId") or body.get("order_id") or "")
    status   = str(body.get("orderStatus") or body.get("status") or "").upper()
    symbol   = body.get("tradingSymbol") or body.get("tradingsymbol") or ""
    txn      = str(body.get("transactionType") or body.get("transaction_type") or "")
    qty      = body.get("filledQuantity") or body.get("quantity") or 0
    price    = body.get("averageTradedPrice") or body.get("price") or 0
    account  = str(body.get("dhanClientId") or body.get("account") or "")
    raw_seg  = str(body.get("exchangeSegment") or "")
    status_msg = str(body.get("statusMessage") or "")
    try:
        from backend.brokers.adapters.dhan import (
            _DHAN_STATUS_TO_KITE,
            _DHAN_SEGMENT_TO_EXCHANGE,
            _dhan_to_kite_symbol,
        )
        kite_status   = _DHAN_STATUS_TO_KITE.get(status, status)
        kite_symbol   = _dhan_to_kite_symbol(str(symbol)) if symbol else str(symbol)
        kite_exchange = _DHAN_SEGMENT_TO_EXCHANGE.get(raw_seg, raw_seg)
    except Exception:
        kite_status   = status
        kite_symbol   = str(symbol)
        kite_exchange = raw_seg
    return order_id, account, kite_status, kite_symbol, txn, qty, price, kite_exchange, status_msg


def _rco_parse_groww_postback_body(body: dict) -> "tuple[str, str, str, str, object, object, str, str]":
    """Extract canonical (order_id, kite_status, symbol, txn, qty, price,
    exchange, status_message) from a Groww postback payload.
    """
    order_id = str(body.get("groww_order_id") or body.get("order_id") or "")
    status   = str(body.get("order_status") or body.get("status") or "").upper()
    symbol   = str(body.get("trading_symbol") or body.get("symbol") or "")
    txn      = str(body.get("transaction_type") or "")
    qty      = body.get("filled_quantity") or body.get("quantity") or 0
    price    = body.get("average_price") or body.get("price") or 0
    exchange = str(body.get("exchange") or body.get("segment") or "")
    status_msg = str(body.get("status_message") or "")
    try:
        from backend.brokers.adapters.groww import _GROWW_STATUS_TO_KITE
        kite_status = _GROWW_STATUS_TO_KITE.get(status, status)
    except Exception:
        kite_status = status
    return order_id, kite_status, symbol, txn, qty, price, exchange, status_msg


def _rco_parse_preflight_identity(body: dict) -> tuple:
    """Extract account / exchange / symbol / qty / order classification fields."""
    account       = str(body.get("account") or "").strip()
    exchange      = exch_or_default(body.get("exchange")).strip().upper()
    tradingsymbol = str(body.get("tradingsymbol") or "").strip().upper()
    quantity      = int(body.get("quantity") or 0)
    order_type    = str(body.get("order_type") or "LIMIT").strip().upper()
    product       = str(body.get("product") or "NRML").strip().upper()
    return account, exchange, tradingsymbol, quantity, order_type, product


def _rco_parse_preflight_scalars(body: dict) -> tuple:
    """Extract and coerce scalar order fields from the preflight JSON body.
    Returns (account, exchange, tradingsymbol, quantity, order_type,
    product, variety, side, price, trigger_price, intent).
    """
    account, exchange, tradingsymbol, quantity, order_type, product = _rco_parse_preflight_identity(body)
    variety       = str(body.get("variety") or "regular").strip().lower()
    side          = str(body.get("side") or body.get("transaction_type") or "BUY").strip().upper()
    price         = float(body.get("price") or 0)
    trigger_price = float(body.get("trigger_price") or 0)
    intent        = body.get("intent") or None
    return account, exchange, tradingsymbol, quantity, order_type, product, variety, side, price, trigger_price, intent


def _rco_parse_preflight_body(body: dict) -> tuple:
    """Parse and coerce the raw JSON body for `preflight_order`.
    Returns (account, exchange, tradingsymbol, quantity, order_type,
    product, variety, side, price, trigger_price, intent, paired_legs)."""
    scalars = _rco_parse_preflight_scalars(body)
    paired_legs = body.get("paired_legs") or []
    if not isinstance(paired_legs, list):
        paired_legs = []
    return scalars + (paired_legs,)


def _rco_validate_preflight_params(
    account: str, tradingsymbol: str, quantity: int, exchange: str, side: str,
) -> None:
    """Validate required fields for preflight_order. Raises HTTPException on failure."""
    if not account:
        raise HTTPException(status_code=400, detail="account is required")
    if not tradingsymbol:
        raise HTTPException(status_code=400, detail="tradingsymbol is required")
    if quantity <= 0:
        raise HTTPException(status_code=400, detail="quantity must be > 0")
    if exchange not in _EXCHANGES:
        raise HTTPException(status_code=400,
            detail=f"exchange must be one of {sorted(_EXCHANGES)}")
    if side not in _TXN_TYPES:
        raise HTTPException(status_code=400, detail="side must be BUY or SELL")


_GROWW_EXCHANGE_TO_KITE: dict[str, str] = {
    "NSE": "NSE", "BSE": "BSE", "NFO": "NFO", "BFO": "BFO",
    "MCX": "MCX", "CDS": "CDS",
    "NSE_EQ": "NSE", "BSE_EQ": "BSE",
    "NSE_FNO": "NFO", "BSE_FNO": "BFO", "MCX_COMM": "MCX",
}


def _groww_parse_payload(body: dict) -> tuple[str, str, str, str, object, object]:
    """Extract and normalise core fields from a Groww postback payload.

    Returns (order_id, status, symbol, txn, qty, price).
    All ``or`` chains are concentrated here so the parent method stays
    free of boolean-expression CC inflation.
    """
    order_id = str(body.get("groww_order_id") or body.get("order_id") or "")
    status   = str(body.get("order_status")   or body.get("status")   or "").upper()
    symbol   = body.get("trading_symbol")      or body.get("symbol")   or ""
    txn      = body.get("transaction_type")    or ""
    qty      = body.get("filled_quantity")     or body.get("quantity") or 0
    price    = body.get("average_price")       or body.get("price")    or 0
    return order_id, status, symbol, txn, qty, price
