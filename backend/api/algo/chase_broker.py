"""
Chase helpers: broker, depth, price, instrument-spec and order-call helpers.

Moved verbatim from chase.py. Every reference to a chase-module global is
resolved through the chase module (`_c`) at call time so tests that patch
`backend.api.algo.chase.<name>` keep working. Re-exported from chase.py.
"""

import backend.api.algo.chase as _c
from backend.brokers.priority import as_safety


def _get_broker(account: str):
    """Return the `Broker` adapter for `account`. Routes through the
    registry so the chase engine doesn't know or care whether the
    backing broker is Kite, Groww, Dhan, or anything we add later —
    every method called below is on the `Broker` ABC."""
    return _c._get_broker_registry(account)


def _get_depth(account: str, exchange: str, symbol: str) -> dict:
    """Fetch market depth for a symbol. Returns {buy: [...], sell: [...]}."""
    from backend.api.algo.chase_quote_source import market_quote
    key = f"{exchange}:{symbol}"
    broker = _c._get_broker(account)
    data = market_quote([key], broker)  # D2: market-data broker first
    if key not in data:
        raise ValueError(f"No quote data for {key}")
    depth = data[key].get("depth", {})
    lo, hi = data[key].get("lower_circuit_limit"), data[key].get("upper_circuit_limit")
    if isinstance(depth, dict) and (lo or hi):  # #111: price band for deadline-close pricing
        from backend.api.algo.chase_close_pricing import BAND_KEY
        depth = {**depth, BAND_KEY: (float(lo or 0), float(hi or 0))}
    from backend.api.algo.chase_intrinsic_bound import attach_intrinsic  # R7: expiring options only
    return attach_intrinsic(depth, symbol, lambda keys: market_quote(keys, broker))


def _ch_snap_sell_price(mid: float, spread: float, aggression: float,
                        tick: float, best_bid: float) -> float:
    """Compute tick-snapped SELL limit price: mid → best_bid as aggression grows."""
    return max(_c._snap_to_tick(mid - spread * aggression * 0.5, tick), best_bid)


def _ch_snap_buy_price(mid: float, spread: float, aggression: float,
                       tick: float, best_ask: float) -> float:
    """Compute tick-snapped BUY limit price: mid → best_ask as aggression grows."""
    return min(_c._snap_to_tick(mid + spread * aggression * 0.5, tick), best_ask)


def _ch_extract_best_bid_ask(depth: dict) -> "tuple[float, float]":
    """Extract best bid and ask from depth dict. Returns (0, 0) on missing / zero price."""
    buy_side  = depth.get("buy",  [])
    sell_side = depth.get("sell", [])
    bid = buy_side[0]["price"]  if buy_side  and buy_side[0]["price"]  > 0 else 0.0
    ask = sell_side[0]["price"] if sell_side and sell_side[0]["price"] > 0 else 0.0
    return bid, ask


def _calc_limit_price(depth: dict, transaction_type: str, attempt: int,
                      aggression_step: float,
                      exchange: str = "", symbol: str = "") -> float:
    """
    Calculate limit price from market depth, snapped to the
    instrument's actual tick.

    For SELL: start at mid, move toward best_bid with each attempt.
    For BUY:  start at mid, move toward best_ask with each attempt.

    The result is rounded to the contract's real tick_size (₹0.05 on
    NFO/NSE, ₹1 on MCX commodities, …). Without this, the chase would
    happily send ₹437.55 on a ₹1-tick contract and Kite rejects with
    "the entered price is not as per the ticker price".

    Tick-quantization limitation: when the bid-ask spread is 1–2 ticks
    (e.g. spread=0.05, tick=0.05), ``spread × aggression_step × 0.5``
    is sub-tick and successive calls may snap to the same price for
    multiple consecutive attempts. The caller (``chase_order``) enforces
    a minimum 1-tick progression per attempt — do not add that logic here.
    """
    best_bid, best_ask = _c._ch_extract_best_bid_ask(depth)

    if best_bid == 0 or best_ask == 0:
        return best_bid or best_ask or 0

    spread     = best_ask - best_bid
    mid        = (best_bid + best_ask) / 2
    aggression = min(attempt * aggression_step, 0.95)
    tick       = _c._tick_size_sync(exchange, symbol) if exchange and symbol else 0.05

    if transaction_type == "SELL":
        return _c._ch_snap_sell_price(mid, spread, aggression, tick, best_bid)
    return _c._ch_snap_buy_price(mid, spread, aggression, tick, best_ask)


def _instrument_specs(exchange: str, symbol: str) -> tuple[int, float]:
    """Return (lot_size, tick_size) for a contract in O(1).

    lot_size 0 means unknown (#72). On cache miss:
      - MCX/NCO: returns (0, 0.05).
        Callers (especially to_kite_qty via normalise_qty) must check for
        0 and refuse to place the order rather than dividing by 1 and
        sending raw_qty as LOTS — the root cause of the CRUDEOIL 100×
        oversize incident (lot_size cached as 1 → 100 ÷ 1 = 100 LOTS).
      - Other F&O: (0, 0.05). No qty translation applies there, so the
        order still goes out in contracts.
      - Equity: (1, 0.05).
    """
    _miss = (0 if exchange in _c.FO_EXCHANGES else 1, 0.05)
    try:
        entry = _c._cache_store.get("instruments")
        if entry is None:
            return _miss
        _expires, resp = entry
        if resp is None or not hasattr(resp, "items"):
            return _miss
        _c._ensure_instrument_index(resp)
        return _c._INSTRUMENT_INDEX.get((exchange, symbol), _miss)
    except Exception:
        return _miss


def _lot_size_sync(exchange: str, symbol: str) -> int:
    """O(1) lot_size lookup. See `_instrument_specs` for cache shape.

    Returns 0 for MCX/NCO on a cache miss — the sentinel that tells
    normalise_qty (→ to_kite_qty) to raise rather than silently divide
    by 1 and send raw_qty as lots (100× oversize on CRUDEOIL).
    Returns 1 for non-MCX misses (safe no-op — to_kite_qty doesn't
    translate non-MCX symbols)."""
    return _c._instrument_specs(exchange, symbol)[0]


def _tick_size_sync(exchange: str, symbol: str) -> float:
    """O(1) tick_size lookup. See `_instrument_specs` for cache shape.

    Kite rejects orders whose LIMIT price isn't a multiple of the
    contract's tick — NFO/NSE = ₹0.05, MCX commodities like CRUDEOIL =
    ₹1, bullion = ₹1, etc. _calc_limit_price's plain `round(px, 2)`
    handles paise-tick correctly but lets through ₹437.55 on a ₹1-tick
    contract, which the exchange then rejects. We round to the actual
    tick before returning the chase price.

    Falls through to 0.05 on a miss — the NSE default that's been
    the implicit assumption everywhere else in this engine."""
    return _c._instrument_specs(exchange, symbol)[1]


def _snap_to_tick(price: float, tick: float) -> float:
    """Round `price` to the nearest valid `tick` multiple.

    Uses scaled-integer rounding when tick < 1 (0.05 in binary float
    misbehaves) and plain `round(px/tick)*tick` otherwise.
    """
    if price <= 0 or tick <= 0:
        return price
    if tick < 1:
        scale = round(1.0 / tick)
        return round(round(price * scale) / scale, 4)
    return round(round(price / tick) * tick, 4)


def _ch_apply_min_tick_progression(
    price: float, last_placed_price: float, attempt: int,
    transaction_type: str, cfg: "ChaseConfig", symbol: str, depth: dict,
) -> float:
    """Force at least 1-tick price movement when `_calc_limit_price`
    returns the same snapped price as the previous attempt — happens
    when the bid-ask spread is 1–2 ticks wide, making
    spread × aggression_step × 0.5 sub-tick. Without this the chase
    loop cancels and re-places at an IDENTICAL price, visible as a
    frozen price in the chase panel. Returns `price` unchanged when no
    correction is needed. Extracted out of `chase_order`'s main loop
    (2026-10) purely to keep that function's cyclomatic complexity
    within the project's radon gate — no behavior change.
    """
    if not (attempt > 1 and price == last_placed_price):
        return price
    from backend.api.algo.chase_close_pricing import skips_tick_progression
    if skips_tick_progression(cfg, attempt, depth):  # #111: never clamp a close back to the touch
        return price
    tick = _c._tick_size_sync(cfg.exchange, symbol)
    best_bid, best_ask = _c._ch_extract_best_bid_ask(depth)
    if transaction_type == "BUY":
        forced = _c._snap_to_tick(last_placed_price + tick, tick)
        price = min(forced, best_ask) if best_ask > 0 else forced
    else:  # SELL
        forced = _c._snap_to_tick(last_placed_price - tick, tick)
        price = max(forced, best_bid) if best_bid > 0 else forced
    _c.logger.debug(
        "[CHASE] %s attempt %d: sub-tick formula, forced %s price %.4f→%.4f",
        symbol, attempt, transaction_type, last_placed_price, price,
    )
    return price


def _place_order(account: str, symbol: str, transaction_type: str,
                 quantity: int, price: float, cfg: _c.ChaseConfig) -> str:
    """Place a limit order. Returns order_id."""
    broker    = _c._get_broker(account)
    lot_size  = _c._lot_size_sync(cfg.exchange, symbol)
    # C4 — explicit lot_size=0 guard: instruments cache miss returns 0.
    # Sending qty with lot_size=0 to normalise_qty causes a ZeroDivisionError
    # or silently passes raw contract qty as lots → multi-lakh order bloat.
    # Raise here so the chase loop's exception handler catches it and aborts.
    # Only MCX/NCO converts by lot: elsewhere an unknown lot does not stop an order.
    if lot_size == 0 and _c.is_commodity_exchange(cfg.exchange):
        raise ValueError(
            f"[CHASE-GUARD] lot_size=0 for {cfg.exchange}/{symbol} — "
            "instruments cache miss; cannot normalise qty. "
            "Retry after cache warms."
        )
    # normalise_qty handles per-broker contract↔lot translation
    # (Kite needs lots for MCX/NCO, qty for everything else). Default
    # is a no-op for brokers that always accept contracts.
    broker_qty = broker.normalise_qty(cfg.exchange, quantity, lot_size)
    _tag = {"tag": cfg.tag} if getattr(cfg, "tag", None) else {}
    order_id = broker.place_order(
        variety=cfg.variety,
        exchange=cfg.exchange,
        tradingsymbol=symbol,
        transaction_type=transaction_type,
        quantity=broker_qty,
        product=cfg.product,
        order_type="LIMIT",
        price=price,
        validity=cfg.validity,
        intent=cfg.intent,
        lot_size=lot_size,
        **_tag,
    )
    return str(order_id)


def _cancel_order(account: str, order_id: str, variety: str = "regular",
                  exchange: str = ""):
    """Cancel an open order.
    Slice Q — `exchange` is forwarded to broker.cancel_order so Groww's
    segment resolver uses the correct segment instead of defaulting to NSE
    and silently failing for MCX/NFO cancels."""
    broker = _c._get_broker(account)
    if exchange:
        broker.cancel_order(order_id, variety=variety, exchange=exchange)
    else:
        broker.cancel_order(order_id, variety=variety)


def _order_status(account: str, order_id: str) -> dict:
    """Get order status. Returns dict with status, filled_quantity, etc.

    Calls `broker.order_status(order_id)` — the Broker ABC's
    targeted single-order endpoint. Kite implements this via
    `order_history(order_id)` so we pay for one order's lifecycle
    instead of the entire day's order book on every 20-s chase
    status poll. Dhan / Groww fall back to the default
    `orders()`-filter implementation until their SDKs expose a
    targeted endpoint."""
    broker = _c._get_broker(account)
    return broker.order_status(order_id)


async def _run(fn, *args):
    loop = _c.asyncio.get_running_loop()
    try:
        return await _c.asyncio.wait_for(
            loop.run_in_executor(_c._executor, as_safety(fn), *args),
            timeout=_c._CH_BROKER_CALL_TIMEOUT_S,
        )
    except _c.asyncio.TimeoutError as _te:
        raise TimeoutError(
            f"broker call {getattr(fn, '__name__', fn)!r} did not return "
            f"within {_c._CH_BROKER_CALL_TIMEOUT_S}s"
        ) from _te
