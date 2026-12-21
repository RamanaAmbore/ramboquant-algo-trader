"""Sim driver module-level helpers: limits, market-state presets, SimGuardError, per-row math, custom-position and watchlist normalisation, scenario walk helpers.

Moved verbatim out of sim/driver.py (no behaviour change); driver.py re-exports
every name so existing imports and patch targets keep working.
"""

from __future__ import annotations

import fnmatch
from typing import Any

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.sim.driver")


TICK_LOG_LIMIT = 200
# Per-symbol price history for the chart panel. Cap at 600 entries — at the
# default 2 s tick rate that's ~20 minutes of history per symbol, which is
# the relevant window for an in-flight chase. Auto-trimmed by deque maxlen
# so there's no manual cleanup; the buffer wipes on every start().
PRICE_HISTORY_LIMIT = 600



# Market-state presets the simulator exposes to scenarios + the UI. Each
# preset maps to the segment-flag + minutes-since-open/close overrides
# `_build_context()` will respect, so time-aware agents (rate rules with
# baseline gates, minutes_until_close conditions, expiry rules) fire
# against a simulated clock instead of wall-clock time.
MARKET_STATE_PRESETS: dict[str, dict] = {
    "pre_open":     {"nse_open": False, "mcx_open": False,
                     "minutes_since_nse_open": 0,   "minutes_since_nse_close": 0,
                     "minutes_since_mcx_open": 0,   "minutes_since_mcx_close": 0,
                     "is_expiry_day": False},
    "at_open":      {"nse_open": True,  "mcx_open": True,
                     "minutes_since_nse_open": 1,   "minutes_since_nse_close": 0,
                     "minutes_since_mcx_open": 1,   "minutes_since_mcx_close": 0,
                     "is_expiry_day": False},
    "mid_session":  {"nse_open": True,  "mcx_open": True,
                     "minutes_since_nse_open": 180, "minutes_since_nse_close": 0,
                     "minutes_since_mcx_open": 180, "minutes_since_mcx_close": 0,
                     "is_expiry_day": False},
    "pre_close":    {"nse_open": True,  "mcx_open": True,
                     "minutes_since_nse_open": 360, "minutes_since_nse_close": 0,
                     "minutes_since_mcx_open": 360, "minutes_since_mcx_close": 0,
                     "is_expiry_day": False},
    "at_close":     {"nse_open": False, "mcx_open": True,
                     "minutes_since_nse_open": 375, "minutes_since_nse_close": 0,
                     "minutes_since_mcx_open": 375, "minutes_since_mcx_close": 0,
                     "is_expiry_day": False},
    "post_close":   {"nse_open": False, "mcx_open": False,
                     "minutes_since_nse_open": 375, "minutes_since_nse_close": 60,
                     "minutes_since_mcx_open": 375, "minutes_since_mcx_close": 60,
                     "is_expiry_day": False},
    # Thursday expiry scenario — mid-session on the day the weekly options
    # settle. Flips is_expiry_day so expiry auto-close agents engage.
    "expiry_day":   {"nse_open": True,  "mcx_open": True,
                     "minutes_since_nse_open": 240, "minutes_since_nse_close": 0,
                     "minutes_since_mcx_open": 240, "minutes_since_mcx_close": 0,
                     "is_expiry_day": True},
}


def _resolve_market_state(spec: dict | None) -> dict:
    """
    Turn a scenario's `market_state` block (or a runtime UI override)
    into a flat dict of overrides consumable by _build_context. Unknown
    presets fall back to mid_session and log a warning.
    """
    if not spec:
        return dict(MARKET_STATE_PRESETS["mid_session"])
    out: dict = {}
    preset = spec.get("preset") if isinstance(spec, dict) else None
    if preset:
        if preset not in MARKET_STATE_PRESETS:
            logger.warning(
                f"[SIM] Unknown market_state preset '{preset}' — "
                f"using mid_session. Valid: {list(MARKET_STATE_PRESETS)}"
            )
            preset = "mid_session"
        out.update(MARKET_STATE_PRESETS[preset])
    # Explicit fields in the spec override the preset (e.g. "use pre_close
    # but flip is_expiry_day").
    for k, v in (spec or {}).items():
        if k == "preset":
            continue
        out[k] = v
    return out


class SimGuardError(RuntimeError):
    """Raised when an operator tries to run the sim in a forbidden context."""


# ═════════════════════════════════════════════════════════════════════════

def _recompute_position_row(row: dict, spread_pct: float = 0.0) -> None:
    """
    Mutate a positions row in-place: keep `pnl` / `bid` / `ask` /
    `day_change_val` consistent with the current `last_price`. Real Kite
    `pnl` includes realised + m2m; for the simulator we use the simple
    model `(last_price - average_price) × quantity` because that's what
    the loss-* agents read. `bid` / `ask` are derived from `spread_pct`
    (a decimal fraction — 0.001 = 0.10% spread) so paper-trade limit
    prices can pick the correct side of the market.

    `day_change_val` uses the canonical operator rule: newly-added
    positions (no close_price baseline) read from purchase price; old
    positions (carried over with a close_price) read from prev_close.
    Operator: "in legs, day p&l is not showing for options. for newly
    added positions it should consider purchase price. for old
    positions, it should consider prev close for calculating it."
    """
    qty   = float(row.get("quantity")       or 0)
    avg   = float(row.get("average_price")  or 0)
    lp    = float(row.get("last_price")     or 0)
    close = float(row.get("close_price")    or row.get("close")    or 0)
    row["pnl"] = (lp - avg) * qty
    # Day P&L baseline: prev_close for carried positions, avg_price
    # (purchase price) for fresh same-day buys (where close_price
    # hasn't been recorded yet, typical for sim + fresh-mid-day
    # positions).
    if close > 0:
        row["day_change_val"] = (lp - close) * qty
        row["day_change"]     = lp - close
    elif avg > 0:
        row["day_change_val"] = (lp - avg) * qty
        row["day_change"]     = lp - avg
    else:
        row["day_change_val"] = 0.0
        row["day_change"]     = 0.0
    half = max(0.0, float(spread_pct)) / 2.0
    row["bid"] = lp * (1.0 - half) if lp else 0.0
    row["ask"] = lp * (1.0 + half) if lp else 0.0


def _recompute_holding_row(row: dict) -> None:
    """
    Mirror of `_recompute_position_row` for the holdings section.
    Kite holdings rows carry `quantity`, `average_price`, `last_price`,
    `close_price`, `pnl`, `day_change`, `day_change_percentage`. The
    loss agents that gate on holdings metrics (`day_pct`,
    `day_rate_abs`, `day_rate_pct`) read `day_change` /
    `day_change_percentage`, so we keep those + `pnl` in lockstep
    with the current `last_price`.
    """
    qty   = float(row.get("quantity")       or 0)
    avg   = float(row.get("average_price")  or 0)
    lp    = float(row.get("last_price")     or 0)
    close = float(row.get("close_price")    or row.get("close")    or 0)
    row["pnl"] = (lp - avg) * qty
    if close > 0:
        day_change = (lp - close) * qty
        day_pct    = (lp - close) / close
    else:
        day_change = 0.0
        day_pct    = 0.0
    row["day_change"]            = day_change
    row["day_change_percentage"] = day_pct


# ═════════════════════════════════════════════════════════════════════════
#  Custom-positions input — operators add ad-hoc symbols via the sim UI
# ═════════════════════════════════════════════════════════════════════════

def _sd_parse_qty(raw: dict) -> int | None:
    """Return int quantity from a raw row, or None if unparseable."""
    try:
        return int(raw.get("quantity"))
    except (TypeError, ValueError):
        return None


def _sd_parse_ltp(raw: dict) -> float | None:
    """Return float last_price from a raw row, or None if unparseable."""
    try:
        return float(raw.get("last_price"))
    except (TypeError, ValueError):
        return None


def _sd_resolve_avg(raw: dict, ltp: float) -> float:
    """Return average_price from a raw row, falling back to ltp."""
    avg = raw.get("average_price")
    try:
        return float(avg) if avg is not None and str(avg) != "" else ltp
    except (TypeError, ValueError):
        return ltp


def _sd_infer_exchange(sym: str, raw: dict, parse_tradingsymbol: Any) -> str:
    """Infer exchange: explicit raw field → NFO (F&O parse hit) → NSE."""
    exch = str(raw.get("exchange") or "").strip().upper()
    if exch:
        return exch
    return "NFO" if parse_tradingsymbol(sym) else "NSE"


def _sd_parse_custom_row(
    raw: dict,
    parse_tradingsymbol: Any,
) -> dict | None:
    """Parse and validate a single custom-position row.
    Returns the normalised dict on success, or None to skip the row."""
    sym = str((raw or {}).get("tradingsymbol") or "").strip().upper()
    if not sym:
        return None
    qty = _sd_parse_qty(raw)
    if qty is None:
        return None
    ltp = _sd_parse_ltp(raw)
    if ltp is None:
        return None
    avg = _sd_resolve_avg(raw, ltp)
    exch = _sd_infer_exchange(sym, raw, parse_tradingsymbol)
    return {
        "account":       str(raw.get("account") or "ZG####"),
        "tradingsymbol": sym,
        "exchange":      exch,
        "quantity":      qty,
        "last_price":    ltp,
        "average_price": avg,
        "multiplier":    int(raw.get("multiplier") or 1),
        "product":       str(raw.get("product") or "MIS"),
    }


def _normalise_custom_positions(rows: list[dict]) -> list[dict]:
    """
    Validate + fill defaults for rows posted from the simulator's "Custom
    positions" UI. Bad rows are silently skipped.
    """
    from backend.api.algo.derivatives import parse_tradingsymbol

    out: list[dict] = []
    for raw in (rows or []):
        rec = _sd_parse_custom_row(raw, parse_tradingsymbol)
        if rec is not None:
            out.append(rec)
    return out


# ═════════════════════════════════════════════════════════════════════════
#  Glob scope matching — section.account.tradingsymbol
# ═════════════════════════════════════════════════════════════════════════

def _sd_qf(q: Any | None, attr: str, default: float = 0.0) -> float:
    """Safe float accessor for a quote field; returns default when q is None or field falsy."""
    if not q:
        return default
    val = getattr(q, attr, None)
    return float(val) if val else default


def _sd_build_watchlist_row(it: Any, q: Any | None, wl_map: dict) -> dict:
    """Build one watchlist row dict from a WatchlistItem + optional quote."""
    ltp = _sd_qf(q, "ltp") or 0.0
    return {
        "section":               "watchlist",
        "account":               wl_map.get(it.watchlist_id, "Default"),
        "tradingsymbol":         (q.quote_symbol if q else it.tradingsymbol),
        "exchange":              it.exchange,
        "quantity":              0,
        "average_price":         0.0,
        "last_price":            ltp,
        "close_price":           _sd_qf(q, "close"),
        "bid":                   _sd_qf(q, "bid"),
        "ask":                   _sd_qf(q, "ask"),
        "pnl":                   0.0,
        "day_change":            _sd_qf(q, "change"),
        "day_change_percentage": _sd_qf(q, "change_pct") / 100.0,
        "_watchlist_id":         it.watchlist_id,
        "_watchlist_item_id":    it.id,
    }


async def _fetch_user_watchlist_rows(user_id: int) -> list[dict]:
    """Fetch every watchlist item the user owns + batch-quote them.
    Builds zero-qty rows tagged section='watchlist', account=<list name>
    ready to drop into SimDriver._watchlist_rows."""
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import Watchlist, WatchlistItem
    from backend.api.routes.watchlist import _fetch_quotes

    async with async_session() as session:
        wl_row = await session.execute(
            select(Watchlist.id, Watchlist.name)
            .where(Watchlist.user_id == user_id)
        )
        wls = list(wl_row.all())
        if not wls:
            return []
        wl_map = {wid: wname for (wid, wname) in wls}
        items_row = await session.execute(
            select(WatchlistItem)
            .where(WatchlistItem.watchlist_id.in_(list(wl_map.keys())))
            .order_by(WatchlistItem.watchlist_id, WatchlistItem.sort_order)
        )
        items = list(items_row.scalars().all())

    if not items:
        return []
    quotes = await _fetch_quotes(items)
    qmap = {q.item_id: q for q in quotes}
    return [_sd_build_watchlist_row(it, qmap.get(it.id), wl_map) for it in items]


# Direct-LTP move primitives. Realistic market simulation should use
# `underlying_*` instead so options reprice off spot via Black-Scholes.
# These are kept for the per-agent synthesizer (which uses target_pnl
# to force specific thresholds) and for testing non-derivative legs.
_UNREALISTIC_DERIV_MOVES = {"pct", "abs", "random_walk", "target_pnl"}


def _warn_unrealistic_moves(scen: dict, slug: str) -> None:
    """
    Emit one warning per (slug, move_type) when a YAML scenario applies
    a direct-LTP primitive to a positions-scope move. Derivatives in
    that scope bypass Black-Scholes — option/future prices move
    independently of the underlying spot, which is unrealistic for any
    book that has F&O.
    """
    seen: set[str] = set()
    for tick in (scen.get("ticks") or []):
        for move in (tick.get("moves") or []):
            mtype = (move.get("type") or "").lower()
            scope = move.get("scope") or ""
            if mtype in _UNREALISTIC_DERIV_MOVES and scope.startswith("positions."):
                if mtype in seen:
                    continue
                seen.add(mtype)
                logger.warning(
                    f"[SIM] scenario '{slug}' uses '{mtype}' over '{scope}' — "
                    f"direct-LTP move on positions bypasses Black-Scholes; "
                    f"options/futures will tick without the underlying moving. "
                    f"Use 'underlying_pct' / 'underlying_random_walk' for "
                    f"realistic re-pricing."
                )


def _match_glob(glob: str, section: str, account: str, symbol: str) -> bool:
    """
    Match a glob like `holdings.**` / `holdings.ZG*.*` / `positions.*.NIFTY*`
    against a (section, account, symbol) triple. `*` matches any run of
    characters within one segment; `**` matches everything remaining.
    """
    target = f"{section}.{account}.{symbol}"
    # `**` as a stand-alone segment matches any remaining path.
    norm = glob.replace(".**", ".*")
    if glob.endswith(".**"):
        norm = glob[:-3] + ".*"
    # Apply fnmatch segment-wise so `*` doesn't eat dots.
    g_parts = norm.split(".")
    t_parts = target.split(".")
    if len(g_parts) != len(t_parts):
        # Handle `**` at the tail: glob has fewer parts — expand.
        if glob.endswith(".**") and len(t_parts) >= len(g_parts) - 1:
            g_parts = g_parts[:-1]
            t_parts = t_parts[:len(g_parts)]
        else:
            return False
    return all(fnmatch.fnmatchcase(tp, gp) for gp, tp in zip(g_parts, t_parts))


def _sd_patch_tick_pct(tick: dict, pct: float) -> None:
    """Patch all `pct`-type moves in a single tick dict with the given value."""
    for move in (tick.get("moves") or []):
        if (move.get("type") or "").lower() == "pct":
            try:
                move["value"] = float(pct)
            except (TypeError, ValueError):
                pass


def _sd_patch_walk_ticks(ticks: list[dict], drift: float | None,
                          vol: float | None) -> None:
    """Patch drift/vol on all random-walk moves across all ticks in place."""
    walk_types = ("random_walk", "underlying_random_walk")
    for tick in ticks:
        for move in (tick.get("moves") or []):
            if (move.get("type") or "").lower() in walk_types:
                if drift is not None:
                    move["drift"] = float(drift)
                if vol is not None:
                    move["vol"] = float(vol)
