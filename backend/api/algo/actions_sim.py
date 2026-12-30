"""
Simulator (mode-1) and replay (mode-4) paper-trade writers for agent actions.
Extracted from actions.py.
"""

from backend.api.algo.expiry_close_cycle_action import paper_call_due as _cycle_due  # #127
from backend.shared.exchanges import COMMODITY_EXCHANGES, exch_or_default
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)


def _sim_prices_for(account: str, symbol: str) -> tuple[float | None, float | None, float | None, int | None]:
    """
    Look up simulated (last_price, bid, ask, signed quantity) for
    (account, symbol) from the SimDriver's per-symbol state. Paper-trade
    writers use `bid` / `ask` to pick the correct side of the book for
    the initial limit price (SELL@bid, BUY@ask), which is exactly what
    the live chase engine does against real broker quotes.

    Returns (None, None, None, None) when the symbol isn't in the sim
    state — the writer then falls back to the price param or leaves
    the price column null.
    """
    try:
        from backend.api.algo.sim.driver import get_driver
        drv = get_driver()
        for row in getattr(drv, "_positions_rows", []):
            if str(row.get("account")) == str(account) and \
               str(row.get("tradingsymbol")) == str(symbol):
                lp  = row.get("last_price")
                bid = row.get("bid")
                ask = row.get("ask")
                qty = row.get("quantity")
                return (float(lp)  if lp  is not None else None,
                        float(bid) if bid is not None else None,
                        float(ask) if ask is not None else None,
                        int(qty)   if qty is not None else None)
    except Exception:
        pass
    return None, None, None, None


def _sim_ltp_for(account: str, symbol: str) -> tuple[float | None, int | None]:
    """Back-compat shim — existing call sites want (LTP, qty) only."""
    lp, _bid, _ask, qty = _sim_prices_for(account, symbol)
    return lp, qty


def _sim_positions_in_scope(params: dict) -> list[dict]:
    """
    Return the per-symbol position rows that a scope-level action like
    `chase_close_positions` would hit in real life. Used when a
    scope-only action fires in sim — we expand it into one paper-trade
    per actual position so the Order / Simulator logs show real
    account / symbol / qty / LTP instead of a placeholder.

    `params.scope`: 'total' (default) → every position in the sim
                    'account'         → positions filtered by params.account
    """
    scope = (params.get("scope") or "total").lower()
    acct_filter = str(params.get("account") or "") if scope == "account" else None
    try:
        from backend.api.algo.sim.driver import get_driver
        drv = get_driver()
        rows = getattr(drv, "_positions_rows", []) or []
        if acct_filter:
            rows = [r for r in rows if str(r.get("account")) == acct_filter]
        return list(rows)
    except Exception:
        return []


# ───────────────────────────────────────────────────────────────────────────
#  _write_sim_order helpers (extracted to reduce CC)
# ───────────────────────────────────────────────────────────────────────────

async def _sim_write_algo_order_row(
    agent, account: str, symbol: str, exchange: str,
    side: str, qty: int, price: "float | None", pretty: str,
) -> "int | None":
    """INSERT AlgoOrder(mode='sim') and return its id. Returns None on failure.

    Sprint 22a — `session_id` is stamped from `execution.get_current_
    history_id()`, the current non-live session's `ModeSession` history
    row id (or None when no session is active)."""
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.routes.execution import get_current_history_id
    try:
        async with async_session() as s:
            row = AlgoOrder(
                account=account, symbol=symbol, exchange=exchange,
                transaction_type=side, quantity=qty,
                initial_price=(float(price) if price is not None else None),
                status="OPEN", engine="sim", mode="sim",
                agent_id=getattr(agent, "id", None),
                detail=pretty,
                session_id=get_current_history_id(),
            )
            s.add(row)
            await s.commit()
            return row.id
    except Exception as e:
        logger.error(f"[SIM] paper-trade write failed: {e}")
        return None


async def _sim_write_placed_event(
    algo_order_id: int, agent, action_type: str,
    side: str, qty: int, symbol: str, price: "float | None",
    account: str, exchange: str,
) -> None:
    """Write 'placed' timeline event for a sim order (fire-and-forget)."""
    try:
        from backend.api.algo.order_events import write_event
        price_tag = "@₹" + f"{price:,.2f}" if price is not None else "@MARKET"
        await write_event(
            algo_order_id, "placed",
            f"[SIM] {agent.slug} → {action_type}: {side} {qty} {symbol} {price_tag}",
            payload={"account": account, "price": price, "exchange": exchange},
        )
    except Exception:
        pass


def _sim_register_with_driver(
    algo_order_id: "int | None", agent, action_type: str,
    account: str, symbol: str, side: str, qty: int,
    price: "float | None", exchange: str, pretty: str,
) -> None:
    """Append tick_log entry and register the order with the sim chase engine."""
    try:
        from backend.api.algo.sim.driver import get_driver
        drv = get_driver()
        drv._tick_log.append({
            "ts":         __import__("datetime").datetime.now().isoformat(timespec="seconds"),
            "tick_index": drv.tick_index,
            "scenario":   drv.scenario_slug,
            "kind":       "order",
            "moves":      [],
            "changes":    [],
            "note":       pretty,
            "order": {
                "account": account, "symbol": symbol, "side": side, "qty": qty,
                "price":   (float(price) if price is not None else None),
                "agent":   agent.slug, "action": action_type,
                "algo_order_id": algo_order_id,
            },
        })
        # Hand the order to the driver's chase engine. If qty is zero (no
        # position to close — scope matched nothing) skip registration so
        # the chase loop doesn't carry an empty entry.
        if qty > 0 and price is not None:
            drv.register_open_order({
                "algo_order_id": algo_order_id,
                "account":       account,
                "symbol":        symbol,
                "side":          side,
                "qty":           qty,
                "limit_price":   float(price),
                "initial_price": float(price),
                "exchange":      exchange,
                "agent_slug":    agent.slug,
                "action_type":   action_type,
            })
    except Exception as e:
        logger.debug(f"[SIM] could not record order in tick_log: {e}")


async def _write_sim_order(agent, action_type: str, resolved: dict):
    """
    Write ONE AlgoOrder row (mode='sim'), push a 'kind=order' entry to
    the sim driver's tick log, AND register the order with the sim
    driver's chase engine. The driver's chase loop (`_chase_open_orders`)
    then adjusts the limit price on each subsequent tick and marks the
    order FILLED once the bid/ask crosses.

    `resolved` must contain real account / symbol / side / qty / price
    — callers resolve these from either the action params
    (close_position, place_order) or from the sim's per-symbol state
    (chase_close_positions expands per-position).
    """
    account  = resolved["account"]
    symbol   = resolved["symbol"]
    side     = resolved["side"]
    qty      = int(resolved["qty"] or 0)
    price    = resolved.get("price")
    exchange = exch_or_default(resolved.get("exchange"))

    # Human-readable print-style line — shows up as logger.warning AND as
    # the AlgoOrder.detail column AND inside the tick_log entry so the
    # operator sees the same sentence in all three places.
    price_str = f"@₹{price:,.2f}" if price is not None else "@MARKET"
    pretty = (f"[SIM] {agent.slug} → {action_type}: {side} {qty} "
              f"{symbol} {price_str} · acct={account}")
    logger.warning(pretty)

    algo_order_id = await _sim_write_algo_order_row(
        agent, account, symbol, exchange, side, qty, price, pretty,
    )
    if algo_order_id is None:
        return None

    await _sim_write_placed_event(
        algo_order_id, agent, action_type, side, qty, symbol, price, account, exchange,
    )
    _sim_register_with_driver(
        algo_order_id, agent, action_type, account, symbol, side, qty, price, exchange, pretty,
    )
    return algo_order_id


async def _sim_chase_close(agent, action_type: str, params: dict) -> None:
    """Expand a chase_close / chase_close_positions action across sim positions."""
    positions = _sim_positions_in_scope(params)
    if not positions:
        # Scope matched nothing — still record one row so the fire is
        # visible in the logs, but make it obvious nothing closed.
        logger.warning(f"[SIM] {agent.slug} → {action_type}: scope matched 0 positions")
        await _write_sim_order(agent, action_type, {
            "account": str(params.get("account") or "TOTAL"),
            "symbol":  "(no positions in scope)",
            "side":    "SELL", "qty": 0, "price": None,
            "exchange": "NFO",
        })
        return
    for p in positions:
        qty_held = int(p.get("quantity") or 0)
        side = "SELL" if qty_held > 0 else "BUY"
        # SELL hits the bid, BUY lifts the ask — matches what the live
        # chase engine does on Kite. Fall back to LTP when the spread
        # helper isn't populated yet.
        price = (p.get("bid") if side == "SELL" else p.get("ask")) \
                or p.get("last_price")
        await _write_sim_order(agent, action_type, {
            "account":  str(p.get("account", "SIM")),
            "symbol":   str(p.get("tradingsymbol", "")),
            "side":     side,
            "qty":      abs(qty_held),
            "price":    price,
            "exchange": exch_or_default(p.get("exchange")),
        })


# ───────────────────────────────────────────────────────────────────────────
#  _sim_expiry_close helpers (extracted to reduce CC)
# ───────────────────────────────────────────────────────────────────────────

async def _sim_expiry_close_position(
    agent, action_type: str, p: dict, exch: str,
) -> None:
    """Write one sim order for a single expiry-close position row."""
    qty_held = int(p.get("quantity") or 0)
    if qty_held == 0:
        return
    side = "SELL" if qty_held > 0 else "BUY"
    price = (p.get("bid") if side == "SELL" else p.get("ask")) \
            or p.get("last_price")
    await _write_sim_order(agent, action_type, {
        "account":  str(p.get("account", "SIM")),
        "symbol":   str(p.get("tradingsymbol", "")),
        "side":     side,
        "qty":      abs(qty_held),
        "price":    price,
        "exchange": exch,
    })


async def _sim_expiry_close(agent, action_type: str, params: dict) -> None:
    """Sim-mode dry-run for the expiry_auto_close action.

    Closes whatever is in the sim book on the matching exchange.
    Hedging filter is not applied in sim mode — the operator is
    validating the timing + condition path, not the live ExpiryEngine
    grouping logic.

    `exchange` param is optional (2026-10-29 consolidation — the live
    action and its agent now cover both exchanges in one call); when
    absent, dry-run both NFO and MCX against the sim book, matching
    the live path. An explicit `exchange` param still restricts to
    just that one (old single-exchange agent shape, or a test).
    """
    raw_exch = (params.get("exchange") or "").upper()
    from backend.api.algo.expiry import EXPIRY_ROUTED_EXCHANGES
    exchanges = ([raw_exch] if raw_exch in EXPIRY_ROUTED_EXCHANGES
                 else list(EXPIRY_ROUTED_EXCHANGES))
    all_pos = _sim_positions_in_scope({"scope": "total"})
    any_targets = False
    for exch in exchanges:
        targets = [p for p in all_pos
                   if (p.get("exchange") or "").upper() == exch]
        if not targets:
            logger.info(f"[SIM] expiry_auto_close: no {exch} positions in sim book "
                        f"for {agent.slug}")
            continue
        any_targets = True
        for p in targets:
            await _sim_expiry_close_position(agent, action_type, p, exch)
    if not any_targets:
        label = exchanges[0] if len(exchanges) == 1 else "/".join(exchanges)
        await _write_sim_order(agent, action_type, {
            "account":  "TOTAL",
            "symbol":   f"(no {label} positions in sim book)",
            "side":     "SELL", "qty": 0, "price": None,
            "exchange": exchanges[0],
        })


# ───────────────────────────────────────────────────────────────────────────
#  _sim_place_or_close helpers (extracted to reduce CC)
# ───────────────────────────────────────────────────────────────────────────

def _sim_resolve_side(params: dict, qty_held: "int | None") -> str:
    """Determine transaction side from params or current held quantity."""
    if params.get("side") in ("BUY", "SELL"):
        return params["side"]
    if params.get("transaction_type") in ("BUY", "SELL"):
        return params["transaction_type"]
    if qty_held is not None:
        return "SELL" if qty_held > 0 else "BUY"
    return "SELL"


def _sim_resolve_qty(params: dict, qty_held: "int | None") -> int:
    """Determine order quantity from params or current held quantity.

    Quantity accepts either `quantity` or `qty` (checked in that order) —
    mirrors the dual-key read shipped to the live executor's
    `_al_place_resolve_params` (actions_live.py). The qty_held
    position-size fallback below must only trigger when NEITHER key is
    present in params — it must not mask a genuine qty/quantity key-name
    bug by silently substituting whatever is already held.
    """
    if params.get("quantity") is not None:
        return int(params.get("quantity") or 0)
    if params.get("qty") is not None:
        return int(params.get("qty") or 0)
    if qty_held is not None:
        return abs(int(qty_held))
    return 0


def _sim_resolve_price(
    side: str,
    bid: "float | None",
    ask: "float | None",
    ltp: "float | None",
    params: dict,
) -> "float | None":
    """Pick the best available price: book side → LTP → param fallback."""
    side_price = bid if side == "SELL" else ask
    if side_price is not None:
        return side_price
    if ltp is not None:
        return ltp
    return params.get("price")


async def _sim_place_or_close(agent, action_type: str, params: dict) -> None:
    """Handle place_order / close_position in sim mode: resolve LTP, write sim order, attach template."""
    account = str(params.get("account") or "SIM")
    symbol  = str(params.get("symbol")  or f"{agent.slug}-{action_type}")
    ltp, bid, ask, qty_held = _sim_prices_for(account, symbol)
    side  = _sim_resolve_side(params, qty_held)
    qty   = _sim_resolve_qty(params, qty_held)
    price = _sim_resolve_price(side, bid, ask, ltp, params)
    algo_order_id = await _write_sim_order(agent, action_type, {
        "account":  account,
        "symbol":   symbol,
        "side":     side,
        "qty":      qty,
        "price":    price,
        "exchange": exch_or_default(params.get("exchange")),
    })
    # Template attach for sim-mode action fires (fanning TP/SL GTTs +
    # wing into SimGttBook) was removed (Bracket/Template-GTT removal,
    # T3.1, 2026-11) — `_maybe_attach_template_from_action` called
    # `apply_template_to_order`, deleted along with
    # `backend/api/algo/template_attach.py`. `sim/gtt_book.py` itself was
    # removed in the following sub-sprint (T3.2, 2026-11).


async def _sim_paper_trade(agent, action_type: str, params: dict, context: dict):
    """
    Paper-trade dispatcher for sim-mode action fires.

    - `close_position` / `place_order` — params already specify
      account + symbol; write ONE AlgoOrder using those params, with
      the LIMIT price = sim's current LTP for that symbol.
    - `chase_close_positions` / `chase_close` — scope-level actions.
      Expand into ONE paper-trade per open position in scope, each
      carrying the real account / symbol / qty / LTP. Operators see a
      realistic picture of what the chase engine would have tried to
      close.
    - Non-order actions (emit_log / set_flag / monitor_order /
      deactivate_agent / cancel_* / send_summary) — no paper row,
      just the log_event that execute() already writes.
    """
    if action_type in {"chase_close", "chase_close_positions"}:
        await _sim_chase_close(agent, action_type, params)
        return

    if action_type == "expiry_auto_close" or (action_type == "expiry_close_cycle" and _cycle_due(agent, params, None)):
        await _sim_expiry_close(agent, action_type, params)
        return

    if action_type in {"order", "place_order", "close_position"}:
        await _sim_place_or_close(agent, action_type, params)
        return

    # Non-order action — no paper row. The log_event call in execute()
    # already captures the action_success event.


# ═══════════════════════════════════════════════════════════════════════════
#  Mode-4 replay paper trade — informational order log for backtest results
# ═══════════════════════════════════════════════════════════════════════════

# Sprint 26 — liquidity sanity cap. A single replay fill consuming more
# than this fraction of the current candle's own traded `volume` is
# rejected rather than silently filled: this is deliberately a bounded
# "participation rate" heuristic (the same kind several backtesting
# frameworks use — e.g. Zipline's default volume-share slippage model
# caps a single bar's fill at a fraction of that bar's own volume), NOT
# a real order-book/market-impact model. 10% is a conservative, commonly
# cited ceiling for "this order could plausibly have traded against this
# bar's own liquidity without materially moving the price" — there's no
# precise right answer here, just a documented, deliberately bounded
# guard against an agent's replay order being wildly larger than what
# the historical bar could ever have actually absorbed.
_REPLAY_MAX_VOLUME_PARTICIPATION = 0.10


def _replay_active_quote_source():
    """Return the active `ReplayDriver`'s `HistoricalQuoteSource`, or
    `None` when no replay is running (or none is wired up — e.g. this
    function is reached without going through `ReplayDriver.start()`,
    such as in most of this module's own unit tests).

    Reads `ReplayDriver._quote_source` directly — the same "reach into
    the driver's own state from a sibling module" convention
    `_sim_prices_for()` above already uses for `SimDriver._positions_
    rows`. `ReplayDriver`/`HistoricalQuoteSource` are both read-only
    here — never constructed or mutated by this module.
    """
    try:
        from backend.api.algo.replay.driver import get_replay_driver
        return getattr(get_replay_driver(), "_quote_source", None)
    except Exception:
        return None


def _replay_quote_for(symbol: str) -> tuple[float | None, float | None]:
    """(bid, ask) for `symbol` from the active replay's quote source, or
    (None, None) when no replay is active or no candle is loaded yet
    for this symbol/tick (e.g. the symbol wasn't in the fetched history,
    or this tick lands before/after this symbol's own candle data)."""
    quote_source = _replay_active_quote_source()
    if quote_source is None:
        return None, None
    try:
        return quote_source.bid_ask_for_order({"symbol": symbol})
    except Exception:
        return None, None


def _replay_candle_volume_for(symbol: str) -> float | None:
    """Current candle's own traded `volume` for `symbol`, or `None` when
    no replay is active, no candle is loaded, or `volume` is missing /
    unparsable. Reads `HistoricalQuoteSource._current_candles` directly
    (the same convention as `_replay_active_quote_source()` above) since
    `bid_ask_for_order()` itself doesn't expose volume."""
    quote_source = _replay_active_quote_source()
    if quote_source is None:
        return None
    try:
        candle = quote_source._current_candles.get(symbol)
    except Exception:
        return None
    if not candle:
        return None
    volume = candle.get("volume")
    if volume is None:
        return None
    try:
        return float(volume)
    except (TypeError, ValueError):
        return None


# MCX/NCO scope exclusion for the volume check (see `_replay_volume_check`'s
# docstring). docs/reference/orders-chase.md's "F&O order qty convention" + "Option qty vs
# lot_size" entries document that Kite/Dhan ship several MCX-scoped fields
# in LOTS rather than contracts, while this module's own internal `qty`
# (unconverted — replay never calls `broker.translate_qty`, since it never
# reaches a real broker call) is in CONTRACTS, matching the DSL's internal
# convention. Kite's `historical_data()` `volume` field's unit for MCX
# commodity derivatives specifically is NOT verified against that contracts
# convention in this codebase (no live broker access from this sandbox to
# confirm it). Rather than risk a silent `×lot_size` mis-scaled rejection on
# every MCX replay order, the check is skipped (logged, never fabricated)
# for these exchanges until an operator confirms the real unit.
_REPLAY_VOLUME_CHECK_UNVERIFIED_UNITS_EXCHANGES = frozenset(COMMODITY_EXCHANGES)


def _replay_volume_check(symbol: str, qty: int, exchange: str = "") -> tuple[bool, str]:
    """
    Basic liquidity sanity check — reject a fill whose `qty` is an
    unrealistic share of the current candle's own traded volume (see
    `_REPLAY_MAX_VOLUME_PARTICIPATION`'s docstring for the threshold
    rationale).

    Returns `(ok, note)`. `ok=False` means reject the fill outright —
    replay has no OPEN/chase lifecycle to park a partially-filled
    remainder in, so an oversized order is rejected whole rather than
    silently capped to some fraction of itself. `note` is a short,
    human-readable explanation, non-empty even when `ok=True` and the
    check merely had nothing to check (volume unavailable, or skipped for
    an exchange whose volume units aren't confirmed — see
    `_REPLAY_VOLUME_CHECK_UNVERIFIED_UNITS_EXCHANGES`) — the caller logs
    it at INFO so a skipped tick is visible, never silently treated as
    "passed" with no trace.

    A genuinely zero or missing `volume` ("the fallback must be 'no
    check, log that volume was unavailable'" per this sprint's own spec)
    is treated identically to a missing field — never rejected as "zero
    liquidity," since that would be reading more certainty into a `0`
    reading than this basic a check is entitled to (it could just as
    easily be a data gap as a real zero-trade bar).
    """
    if qty <= 0:
        return True, ""
    if exchange.upper() in _REPLAY_VOLUME_CHECK_UNVERIFIED_UNITS_EXCHANGES:
        return True, (
            f"volume sanity check skipped for {exchange.upper()} — "
            f"historical volume units unverified against this module's "
            f"contracts-denominated qty (see CLAUDE.md F&O qty convention)"
        )
    volume = _replay_candle_volume_for(symbol)
    if volume is None or volume <= 0:
        return True, "volume unavailable for this candle — sanity check skipped"
    participation = qty / volume
    if participation > _REPLAY_MAX_VOLUME_PARTICIPATION:
        return False, (
            f"qty {qty} is {participation:.0%} of this candle's volume "
            f"({volume:.0f}) — exceeds the {_REPLAY_MAX_VOLUME_PARTICIPATION:.0%} cap"
        )
    return True, ""


def _replay_resolve_fill_price(
    side: str, limit_price: float | None, symbol: str,
) -> tuple[float | None, str]:
    """
    Resolve a replay fill price using the SAME bid/ask slippage
    convention `PaperTradeEngine` already uses for sim/paper/live fills
    (`paper.py:_paper_step_single_order` / `_paper_is_fillable`): BUY
    fills at `ask`, SELL fills at `bid` — always the adverse side of the
    spread, derived from `HistoricalQuoteSource.bid_ask_for_order()`.

    A `limit_price` is a THRESHOLD, not a clamp to some other value —
    exactly how the real chase engine's `_paper_is_fillable()` already
    treats it: a BUY is only fillable when `ask <= limit_price` (so the
    realised fill, `ask`, can never exceed the limit); a SELL is only
    fillable when `bid >= limit_price`. `limit_price=None` (a market
    order) always fills at the quote side with no threshold check —
    this is also the fix for the pre-Sprint-26 bug where a market replay
    order recorded NO fill price at all.

    Returns `(fill_price, reason)`. `fill_price is None` means "could
    not resolve a fill this tick" and `reason` explains why, for the
    caller to decide the fallback:
      - `"no_quote"`    — no candle loaded for this symbol/tick
      - `"limit_unmet"` — a real quote exists but crossed the wrong way
        for the given limit (replay has no chase lifecycle to re-quote
        and retry, unlike the live/sim/paper engines)
      - `""` — resolved normally, `fill_price` is set
    """
    bid, ask = _replay_quote_for(symbol)
    if bid is None or ask is None:
        return None, "no_quote"
    if limit_price is None:
        return (ask if side == "BUY" else bid), ""
    from backend.api.algo.paper import _paper_is_fillable
    fillable, fill_price = _paper_is_fillable(side, bid, ask, float(limit_price))
    if not fillable:
        return None, "limit_unmet"
    return fill_price, ""


def _replay_resolve_status_and_price(
    side: str, limit_price: float | None, symbol: str,
) -> tuple[str, float | None, str]:
    """Combine `_replay_resolve_fill_price()`'s result into the
    (status, recorded_price, log_note) triple `_replay_paper_trade()`
    writes to the AlgoOrder row.

    - Resolved normally               → FILLED,   fill price,     ""
    - Quote crossed the limit wrong   → UNFILLED, the limit price (never
      filled — no chase lifecycle in replay to re-quote and retry)
    - No quote, but a price was given → FILLED,   that price (the
      documented fallback: never fabricate a price from nothing, but a
      caller-supplied reference price is not fabrication)
    - No quote and no price at all    → None,     None            (the
      caller skips writing a row entirely rather than record a priceless
      fill — this is the other half of the pre-Sprint-26 market-order bug)
    """
    fill_price, reason = _replay_resolve_fill_price(side, limit_price, symbol)
    if fill_price is not None:
        return "FILLED", fill_price, ""
    if reason == "limit_unmet":
        return ("UNFILLED", (float(limit_price) if limit_price is not None else None),
                "limit not met this tick — replay has no chase lifecycle")
    if limit_price is not None:
        return ("FILLED", float(limit_price),
                "no candle loaded this tick — used the agent's requested price")
    return None, None, "no quote available and no price given — skipping"


async def _replay_paper_trade(agent, action_type: str, params: dict, context: dict):
    """
    Replay-mode dispatcher — writes AlgoOrder(mode='replay') rows as a
    record of what the agent would have done at each historical tick.
    No fill lifecycle — replay orders are purely informational.

    Sprint 22a — `session_id` stamped from `execution.get_current_
    history_id()`.

    Sprint 26 — fill price now comes from the active replay's own
    bid/ask-slippage quote source (never the agent's raw requested price
    verbatim, and never `None` for a market order when a quote is
    available — see `_replay_resolve_status_and_price()`), and an
    unrealistically large `qty` relative to the current candle's own
    volume is rejected (see `_replay_volume_check()`). This is
    deliberately bounded realism, not a full order-book simulation —
    still no OPEN/chase lifecycle; every row lands in a terminal status
    (FILLED / UNFILLED / REJECTED) on this one write.

    Sprint 28 — on a successful FILLED write (and ONLY then — never on
    UNFILLED/REJECTED, and never when the AlgoOrder write itself
    failed), notifies the active `ReplayDriver`'s own incremental
    realized-P&L tracker via `record_replay_fill()` — the one path from
    "a fill just landed" to the driver's own running `_replay_
    cumulative_pnl` / `_replay_pnl_history` series, which feeds
    `compute_session_summary()`'s `max_drawdown` at session end. See
    `replay/driver.py:ReplayDriver.record_replay_fill()`'s own docstring.
    """
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder
    from backend.api.routes.execution import get_current_history_id

    account = str(params.get("account") or "REPLAY")
    symbol = str(params.get("symbol") or f"{agent.slug}-{action_type}")
    # Normalised to upper-case so the BUY/SELL-exact-match convention
    # `_paper_is_fillable()` (and the fill-side pick above) rely on
    # behaves the same regardless of how an agent's own params spelled
    # it — grammar-compiled params are already upper-case, so this is a
    # no-op for the overwhelming majority of callers.
    side = str(params.get("side") or params.get("transaction_type") or "SELL").upper()
    # Quantity accepts either `quantity` or `qty` (checked in that order) —
    # see `_sim_resolve_qty`'s docstring for the full rationale.
    qty = int(params.get("quantity") or params.get("qty") or 0)
    limit_price = params.get("price")
    exchange = exch_or_default(params.get("exchange"))

    qty_ok, vol_note = _replay_volume_check(symbol, qty, exchange)
    if not qty_ok:
        pretty = (f"[REPLAY] {agent.slug} → {action_type}: {side} {qty} "
                  f"{symbol} REJECTED — {vol_note}")
        logger.warning(pretty)
        status, recorded_price = "REJECTED", None
    else:
        if vol_note:
            logger.info(f"[REPLAY] {agent.slug} → {symbol}: {vol_note}")
        status, recorded_price, note = _replay_resolve_status_and_price(
            side, limit_price, symbol,
        )
        if status is None:
            logger.warning(
                f"[REPLAY] {agent.slug} → {action_type}: {side} {qty} "
                f"{symbol} skipped — {note}"
            )
            return
        price_str = f"@₹{recorded_price:,.2f}" if recorded_price is not None else "@MARKET"
        pretty = (f"[REPLAY] {agent.slug} → {action_type}: {side} {qty} "
                  f"{symbol} {price_str}" + (f" — {note}" if note else ""))
        logger.warning(pretty)

    try:
        async with async_session() as s:
            row = AlgoOrder(
                account=account, symbol=symbol,
                exchange=exchange,
                transaction_type=side, quantity=qty,
                initial_price=recorded_price,
                # Replay orders are deterministic fills against historical
                # candles — there's no fill lifecycle, so every row lands
                # in a terminal status (FILLED / UNFILLED / REJECTED)
                # immediately. OPEN would incorrectly imply a pending chase.
                status=status, engine="replay", mode="replay",
                agent_id=getattr(agent, "id", None),
                detail=pretty,
                session_id=get_current_history_id(),
            )
            s.add(row)
            await s.commit()
    except Exception as e:
        logger.error(f"[REPLAY] paper-trade write failed: {e}")
        return

    # Sprint 28 — notify the active replay driver's own incremental
    # realized-P&L tracker (`ReplayDriver.record_replay_fill()`) AFTER
    # the AlgoOrder row has actually committed, and only for a genuinely
    # executed trade — mirrors `_gross_pnl_from_fill_rows()`'s own
    # `status == 'FILLED'` filter, since an UNFILLED/REJECTED row never
    # traded. Best-effort: a tracking failure must never surface as a
    # write failure the caller would retry — the AlgoOrder row already
    # committed successfully above.
    if status == "FILLED" and recorded_price is not None:
        try:
            from backend.api.algo.replay.driver import get_replay_driver
            get_replay_driver().record_replay_fill(
                symbol=symbol, side=side, qty=qty, price=recorded_price,
            )
        except Exception as e:
            logger.debug(f"[REPLAY] record_replay_fill failed: {e}")


# ═══════════════════════════════════════════════════════════════════════════
#  Mode-5 shadow trade — logs exact Kite payload, validates via basket_margin
# ═══════════════════════════════════════════════════════════════════════════

async def _shadow_trade(agent, action_type: str, params: dict, context: dict):
    """
    Shadow-mode dispatcher — captures the exact Kite payload and validates
    via basket_margin, but never calls the broker.
    """
    from backend.api.algo.shadow import get_shadow_engine

    account = str(params.get("account") or "")
    symbol = str(params.get("symbol") or f"{agent.slug}-{action_type}")
    side = params.get("side") or params.get("transaction_type") or "SELL"
    # Quantity accepts either `quantity` or `qty` (checked in that order) —
    # see `_sim_resolve_qty`'s docstring for the full rationale.
    qty = int(params.get("quantity") or params.get("qty") or 0)
    price = params.get("price")

    result = await get_shadow_engine().capture_order(
        agent=agent,
        action_type=action_type,
        resolved={
            "account": account,
            "symbol": symbol,
            "side": side,
            "qty": qty,
            "price": price,
            "exchange": exch_or_default(params.get("exchange")),
            "product": str(params.get("product") or "NRML"),
        },
    )
    if not result.get("ok"):
        logger.warning(f"[SHADOW] {agent.slug}: basket_margin rejected — {result.get('margin_info')}")
