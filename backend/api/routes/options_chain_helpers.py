"""Pure chain-quotes helpers (sym map, rows, book, exchange resolution) extracted from options.py.

No behaviour change: bodies are moved verbatim; `backend.api.routes.options`
re-exports every name so existing imports and patch targets keep working.
"""
from __future__ import annotations
from backend.api.helpers.quote_gateway import gateway_quote, stale_as_of
from backend.api.routes.options_schemas import ChainQuoteRow
from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE, timestamp_indian
import re as _re
import asyncio
from datetime import date, datetime, timedelta
from backend.api.routes.options_quote_helpers import _best_depth_price

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.options")

def _primary_chain_exchange(exchanges) -> str:
    """Root's primary exchange among `exchanges`: lowest registry priority rank
    (MCX over NCO), via `exchange_priority_rank`. "" when none is a known
    exchange (rows without exchange data are then never filtered)."""
    from backend.shared.exchanges import exchange_priority_rank, EXCHANGE_PRIORITY
    known = [e for e in set(exchanges) if e and e.upper() in EXCHANGE_PRIORITY]
    return min(known, key=exchange_priority_rank, default="")


def _option_exchange(inst) -> str:
    """Normalised exchange of an instrument row ("" when absent/non-string)."""
    e = getattr(inst, "e", "")
    return e.upper().strip() if isinstance(e, str) else ""


def _chain_quotes_build_sym_map(
    inst_resp, und: str, exp: str
) -> tuple[dict[float, dict[str, dict]], list[str]]:
    """Build (strike_map, all_expiries) in one pass.

    strike_map:   {strike: {"CE": {"sym": s, "ls": n, "e": exchange},
                             "PE": {"sym": s, "ls": n, "e": exchange}}}
    all_expiries: sorted list of all CE/PE expiry dates for this underlying.

    When exp is empty the strike_map is empty (expiry-only mode — caller
    skips the broker quote call entirely).
    """
    today_iso = date.today().isoformat()
    sym_by_strike: dict[float, dict[str, dict]] = {}
    expiry_set: set[str] = set()
    # One exchange per root (PR #20 follow-up): NCO shares MCX tradingsymbols
    # and expiries; mixing them lets a dead NCO strike overwrite an MCX one.
    root_opts = [
        i for i in inst_resp.items
        if i.t in ("CE", "PE") and _re.sub(r'\d.*', '', i.s) == und
    ]
    primary = _primary_chain_exchange(_option_exchange(i) for i in root_opts)
    for inst in root_opts:
        if primary and _option_exchange(inst) not in ("", primary):
            continue
        if inst.x and inst.x >= today_iso:
            expiry_set.add(inst.x)
        if not exp or inst.x != exp:
            continue
        if inst.k is None:
            continue
        sym_by_strike.setdefault(float(inst.k), {
            "CE": {"sym": "", "ls": 1, "e": ""},
            "PE": {"sym": "", "ls": 1, "e": ""},
        })[inst.t] = {"sym": inst.s, "ls": int(inst.ls or 1), "e": inst.e or ""}
    return sym_by_strike, sorted(expiry_set)

def _chain_quotes_build_rows(book_by_strike: dict) -> list:
    """Build ChainQuoteRow list from book_by_strike dict."""
    return [
        ChainQuoteRow(
            k=strike,
            ce_bid=sides["CE"]["bid"],
            ce_ask=sides["CE"]["ask"],
            pe_bid=sides["PE"]["bid"],
            pe_ask=sides["PE"]["ask"],
            ce_sym=sides["CE"]["sym"] or None,
            pe_sym=sides["PE"]["sym"] or None,
            ce_ls=int(sides["CE"]["ls"]) if sides["CE"]["ls"] else None,
            pe_ls=int(sides["PE"]["ls"]) if sides["PE"]["ls"] else None,
            exchange=sides["CE"]["e"] or sides["PE"]["e"] or None,
            ce_depth_available=sides["CE"].get("depth_available", False),
            pe_depth_available=sides["PE"].get("depth_available", False),
            ce_ltp=sides["CE"].get("ltp"),
            pe_ltp=sides["PE"].get("ltp"),
        )
        for strike, sides in sorted(book_by_strike.items())
    ]

# Kite rejects quote() calls above 500 instruments; stay safely under.
_CHAIN_QUOTES_MAX_KEYS_PER_CALL: int = 450

async def _chain_quotes_quote_chunk(
    broker, chunk: list[str], idx: int, und: str, exp: str
) -> dict:
    """One bounded quote() call; a failure degrades only this chunk."""
    try:
        return await gateway_quote(broker, chunk, 12.0, "chain-quotes", raise_on_fail=True, order=True)
    except asyncio.TimeoutError:
        logger.warning(
            "[chain-quotes] broker.quote timed out after 12s for chunk %d (%d keys)",
            idx, len(chunk),
        )
    except Exception as e:
        logger.warning(
            f"chain-quotes quote() failed for {und}/{exp} chunk {idx} ({len(chunk)} keys): {e}"
        )
    return {}

def _chain_quotes_stale_fields(quote_resp: dict) -> dict:
    """``stale``/``message`` for ChainQuotesResponse when any quote was served
    from the last good read after a live timeout; ``{}`` when all fresh.
    The message carries the quote's REAL capture time (IST), not the serve time."""
    as_of = stale_as_of(quote_resp)
    if as_of is None:
        return {}
    from datetime import datetime
    ts = datetime.fromtimestamp(as_of, INDIAN_TIMEZONE).strftime("%H:%M:%S")
    return {"stale": True, "message": f"live quote timed out; showing last good quote as of {ts} IST"}


# Staleness threshold for the last_price→bid/ask fallback (used only when
# BOTH sides of the depth book are empty — see _chain_quotes_bid_ask_from_q).
# Reuses the SAME value and SAME data shape (a Kite quote dict's own
# `last_trade_time` field) as the established convention in
# backend/shared/helpers/market_probe.py (`_STALE_THRESHOLD_MIN = 15`),
# which already judges whether a Kite quote is "fresh enough to trust" for
# a comparable purpose (deciding whether a bellwether's last trade proves
# the market is actively trading right now). Not a newly-invented number.
_CHAIN_QUOTES_LAST_PRICE_STALE_MIN: float = 15.0

def _chain_quotes_last_trade_is_fresh(
    q: dict, *, max_age_min: float = _CHAIN_QUOTES_LAST_PRICE_STALE_MIN
) -> bool:
    """True when `q['last_trade_time']` is within `max_age_min` minutes of
    now (IST). A missing or unparseable `last_trade_time` is treated as
    NOT fresh (fail closed) — an unknown timestamp must never justify
    substituting `last_price` for a genuinely absent depth book.

    Confirmed live-incident motivation: deep-ITM GOLD/GOLDM strikes were
    found serving a `last_price` 10-11 hours stale, 600-1000 points away
    from the real live book, because the old fallback ignored staleness
    entirely."""
    ltt = q.get("last_trade_time")
    if ltt is None:
        return False
    if isinstance(ltt, str):
        try:
            ltt = datetime.fromisoformat(ltt)
        except Exception:
            return False
    if not isinstance(ltt, datetime):
        return False
    if ltt.tzinfo is None:
        ltt = ltt.replace(tzinfo=INDIAN_TIMEZONE)
    cutoff = timestamp_indian() - timedelta(minutes=max_age_min)
    return ltt >= cutoff

def _chain_quotes_bid_ask_from_q(q: dict) -> tuple["float | None", "float | None", bool]:
    """Return (bid, ask, depth_available) from a Kite quote dict.

    depth_available is True only when BOTH bid and ask came from real
    market-depth entries — the frontend/caller should treat False as
    "not a real two-sided quote", regardless of which branch below
    produced the values.

    Two deliberately DIFFERENT rules, by live-incident design (confirmed
    real-money risk — see CLAUDE.md "options chain bid/ask" incident):

    1. One-sided depth gap (real price on one side, empty on the other):
       the missing side is returned as None. It is NEVER fabricated from
       last_price — a one-sided substitution (one real leg, one stale
       guess) produces a nonsensical/misleading spread, which is worse
       than honestly showing the missing side as absent.

    2. BOTH sides empty: last_price is used for both sides ONLY when
       last_price > 0 AND the quote's own last_trade_time is fresh
       (see _chain_quotes_last_trade_is_fresh). A stale or missing
       last_trade_time means a true no-quote: (None, None, False).
    """
    depth = q.get("depth") or {}
    bid = _best_depth_price(depth.get("buy"))
    ask = _best_depth_price(depth.get("sell"))
    if bid is not None and ask is not None:
        return bid, ask, True
    if bid is not None or ask is not None:
        # One real side + one genuinely empty side — never fabricate the
        # missing side from last_price. Depth is not "available" either
        # way, since this is not a real two-sided quote.
        return bid, ask, False
    # Both sides empty. last_price fallback only when fresh.
    lp = float(q.get("last_price") or 0.0)
    if lp > 0 and _chain_quotes_last_trade_is_fresh(q):
        return lp, lp, False
    return None, None, False

def _chain_quotes_build_book(
    sym_by_strike: dict[float, dict[str, dict]],
    quote_resp: dict,
    key_meta: dict[str, tuple[float, str]],
) -> dict[float, dict[str, dict]]:
    """Populate bid/ask per strike+side from the broker quote response.
    Pre-seeds sym/ls/exchange from sym_by_strike so row construction
    can read all fields from one dict."""
    book_by_strike: dict[float, dict[str, dict]] = {}
    for k, sides in sym_by_strike.items():
        book_by_strike[k] = {
            "CE": {"bid": None, "ask": None, "depth_available": False, "ltp": None,
                   "sym": sides["CE"]["sym"], "ls": sides["CE"]["ls"], "e": sides["CE"]["e"]},
            "PE": {"bid": None, "ask": None, "depth_available": False, "ltp": None,
                   "sym": sides["PE"]["sym"], "ls": sides["PE"]["ls"], "e": sides["PE"]["e"]},
        }
    for qk, (strike, side) in key_meta.items():
        q = quote_resp.get(qk) or {}
        bid, ask, depth_available = _chain_quotes_bid_ask_from_q(q)
        book_by_strike[strike][side]["bid"] = bid
        book_by_strike[strike][side]["ask"] = ask
        book_by_strike[strike][side]["depth_available"] = depth_available
        lp = float(q.get("last_price") or 0.0)
        book_by_strike[strike][side]["ltp"] = lp if lp > 0 else None
    return book_by_strike

def _chain_quotes_resolve_exchanges(
    sym_by_strike: dict[float, dict[str, dict]]
) -> "list[str] | None":
    """Resolve the real exchange(s) this chain's own contracts trade on,
    so the off-market gate in `chain_quotes()` can be scoped to just this
    chain's segment instead of "is ANY segment anywhere open" — confirmed
    live regression fix: an NFO/BFO/CDS chain requested any evening after
    15:30 IST (MCX still open until 23:30) or again 09:00-09:15 IST (MCX
    open, NSE not yet open) was taking the LIVE broker-quote branch for an
    exchange whose own session had already ended/not yet begun, because
    the unscoped `_any_segment_open()` check only asks "is MCX or NSE open
    right now", never "is THIS chain's own exchange open". NFO's depth is
    empty by then and its `last_trade_time` fails the 15-minute freshness
    check in `_chain_quotes_last_trade_is_fresh`, so every strike resolved
    to `(None, None, False)` — a daily, multi-hour blank chain.

    Returns None (meaning "check every configured segment", the exact
    prior unscoped behaviour) in two cases:
      - No exchange could be resolved at all (defensive; `sym_by_strike`
        is non-empty by the time this is called, but an individual side's
        `"e"` can still be blank for a strike with only one leg listed).
      - None of the resolved exchanges is known to `exchange_clock`'s own
        schedule rows. `exchange_clock._SEED_ROWS` currently models only
        NSE/BSE/NFO/BFO/CDS (gate "NON-MCX") and MCX (gate "MCX") — it has
        no row for BCD or NCO. Passing an exchange list
        `exchange_clock.is_any_segment_open()` has never heard of makes it
        return False on every row (empty intersection), i.e. "always
        closed" — a NEW regression, worse than today's unscoped bug, for
        exactly the two exchanges the schedule doesn't model. Falling back
        to None preserves today's exact (unscoped) behaviour there, while
        fixing it for every exchange the schedule DOES model.
    """
    from backend.api.helpers import exchange_clock

    exchanges = sorted({
        sides[side]["e"]
        for sides in sym_by_strike.values()
        for side in ("CE", "PE")
        if sides[side].get("e")
    })
    if not exchanges:
        return None
    known = [e for e in exchanges if exchange_clock._exchange_to_gate(e) is not None]
    return known or None
