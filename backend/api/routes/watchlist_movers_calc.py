"""Movers pure computation / universe-building helpers. Extracted
verbatim from `routes/watchlist.py` (no behaviour change); the facade
re-exports every name and keeps all stateful / patched movers code."""

from typing import Optional

from backend.api.helpers.day_change import close_or_zero, day_change
from backend.api.routes.watchlist_schemas import MoverRow
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

def _combine_movers(
    live_snapshot: dict[str, dict],
    session_movers: dict[str, dict],
    top_n: int,
) -> dict[str, dict]:
    """Build the combined movers dict from ``live_snapshot`` + ``session_movers``.

    Takes ``top_n`` losers (most negative ``last_pct``) and ``top_n`` winners
    (most positive ``last_pct``) from ``live_snapshot`` INDEPENDENTLY so that
    a strongly bullish or bearish day cannot crowd out the minority direction.

    Directional-fairness invariant: given M winners and L losers in
    ``live_snapshot``, the result always contains min(L, top_n) losers AND
    min(M, top_n) winners regardless of their relative magnitudes.

    Session-sticky entries (``session_movers``) overlay at higher priority —
    they represent underlyings that crossed the threshold threshold earlier
    today and must stay visible even if they have since reverted.

    ``_force_movers_snapshot`` (the NSE-close capture path) writes the full
    untruncated universe to the DB independently of this function — the same
    directional-fairness invariant applies there implicitly because no slice
    is ever applied.
    """
    items_sorted = sorted(live_snapshot.items(), key=lambda kv: kv[1]["last_pct"])
    top_losers = [(u, e) for u, e in items_sorted if e["last_pct"] < 0][:top_n]
    top_winners = sorted(
        [(u, e) for u, e in items_sorted if e["last_pct"] > 0],
        key=lambda kv: kv[1]["last_pct"],
        reverse=True,
    )[:top_n]

    combined: dict[str, dict] = {}
    # Directional slices first (lower priority).
    for u, entry in top_losers + top_winners:
        combined[u] = entry
    # Session-sticky overlay (higher priority — overrides snapshot entries).
    for u, entry in session_movers.items():
        combined[u] = entry
    return combined

async def _movers_prewarm_special_sessions() -> None:
    """Await the special-sessions prewarm for the `equity` and `commodity`
    segments' own `holiday_exchange` values, directly — the exact pair
    `_movers_probe_market_state()`'s sync `_segment_is_open()` calls will
    read right after this returns. Any failure for one exchange is caught
    and logged so it never blocks the other or the caller's probe."""
    from backend.shared.helpers.utils import config as _cfg
    from backend.brokers.broker_apis import fetch_special_sessions_async

    segments = _cfg.get("market_segments", {}) or {}
    eq = segments.get("equity", {}) or {}
    co = segments.get("commodity", {}) or {}
    for seg_cfg in (eq, co):
        exch = (seg_cfg.get("holiday_exchange") or "NSE").upper()
        try:
            await fetch_special_sessions_async(exch)
        except Exception as e:
            logger.warning(f"movers: special-sessions prewarm failed for {exch}: {e}")


def _force_movers_build_key_map(all_items: list) -> dict[str, str]:
    """Build the NSE-only ``{broker_key: underlying}`` map for the
    force-snapshot quote batch. Skips MCX underlyings (commodity roots
    have no spot index key on NSE)."""
    from backend.api.algo.derivatives import underlying_ltp_key, is_mcx_underlying
    key_to_underlying: dict[str, str] = {}
    for inst in all_items:
        if inst.t in ("CE", "PE") and inst.u:
            name = inst.u.upper()
            if not is_mcx_underlying(name):
                key_to_underlying[underlying_ltp_key(name)] = name
    return key_to_underlying

def _force_movers_build_rows(
    key_to_underlying: dict[str, str],
    quote_data: dict,
) -> list["MoverRow"]:
    """Convert a quote batch into sorted ``MoverRow`` list for NSE close
    snapshot. Skips any symbol where LTP or prev_close is 0."""
    rows: list[MoverRow] = []
    for kite_key, underlying in key_to_underlying.items():
        q = quote_data.get(kite_key) or {}
        ltp = float(q.get("last_price") or 0.0)
        ohlc = q.get("ohlc") or {}
        prev_close = close_or_zero(ohlc)
        if ltp == 0.0 or prev_close == 0.0:
            continue
        change_pct = day_change(ltp, prev_close)[1]
        rows.append(MoverRow(
            tradingsymbol=underlying,
            exchange="NSE",
            last_price=ltp,
            previous_close=prev_close,
            change_pct=change_pct,
            peak_pct=change_pct,
            sticky=False,
        ))
    rows.sort(key=lambda r: abs(r.change_pct), reverse=True)
    return rows

def _mcx_pick_nearest_fut(
    fut_candidates: dict[str, list[tuple[str, str]]],
    opt_roots: set[str],
) -> dict[str, str]:
    """From a pre-built ``{root: [(expiry, sym), ...]}`` dict, return the
    mapping ``{root: nearest_expiry_sym}`` restricted to roots that have an
    active option chain (i.e. are in ``opt_roots``)."""
    underlying_to_fut: dict[str, str] = {}
    for root, candidates in fut_candidates.items():
        if root in opt_roots:
            candidates.sort(key=lambda t: t[0] or "")
            underlying_to_fut[root] = candidates[0][1]
    return underlying_to_fut

def _mcx_classify_inst(
    inst,
    is_mcx_underlying,
    opt_roots: set,
    fut_candidates: dict,
) -> None:
    """Classify a single instrument row into ``opt_roots`` or ``fut_candidates``.
    Mutates both dicts in-place; skips non-MCX and unknown-underlying rows."""
    if getattr(inst, "e", None) != "MCX":
        return
    underlying = (getattr(inst, "u", None) or "").upper()
    if not underlying or not is_mcx_underlying(underlying):
        return
    inst_type = getattr(inst, "t", None)
    if inst_type in ("CE", "PE"):
        opt_roots.add(underlying)
    elif inst_type == "FUT":
        sym = getattr(inst, "s", None) or ""
        if sym:
            expiry = getattr(inst, "x", None) or ""
            fut_candidates.setdefault(underlying, []).append((expiry, sym))

def _mcx_scan_instruments(
    all_items: list,
) -> tuple[set[str], dict[str, list[tuple[str, str]]]]:
    """Single-pass collector: build ``(opt_roots, fut_candidates)`` for all
    MCX instruments. ``opt_roots`` = roots with a CE/PE chain. ``fut_candidates``
    = ``{root: [(expiry, sym), ...]}``. Delegates per-instrument branching to
    ``_mcx_classify_inst``."""
    from backend.api.algo.derivatives import is_mcx_underlying
    opt_roots: set[str] = set()
    fut_candidates: dict[str, list[tuple[str, str]]] = {}
    for inst in all_items:
        _mcx_classify_inst(inst, is_mcx_underlying, opt_roots, fut_candidates)
    return opt_roots, fut_candidates

def _build_mcx_universe(
    all_items: list,
) -> tuple[set[str], dict[str, str]]:
    """Single-pass over instruments list to build MCX movers universe.

    Returns:
        (mcx_underlyings_with_opts, underlying_to_fut_symbol)

    ``mcx_underlyings_with_opts`` — bare commodity roots (e.g. 'GOLD',
    'CRUDEOIL') that have at least one MCX CE/PE row in the instruments
    dump, i.e. they have an active option chain.

    ``underlying_to_fut_symbol`` — earliest-expiry MCX FUT tradingsymbol per
    underlying root. This is what Kite wants in the quote key, e.g.
    'MCX:GOLD26JUNFUT'.  When no FUT row exists for a root (cache cold) the
    root is absent from this dict and skipped at quote-key construction time.
    """
    opt_roots, fut_candidates = _mcx_scan_instruments(all_items)
    underlying_to_fut = _mcx_pick_nearest_fut(fut_candidates, opt_roots)
    return opt_roots, underlying_to_fut

def _build_nse_universe(all_items: list, is_mcx_underlying) -> set[str]:
    """Collect NSE equity underlying names that have an active CE/PE chain.
    Returns a set of bare root symbols (e.g. ``{'NIFTY', 'RELIANCE', ...}``)."""
    result: set[str] = set()
    for inst in all_items:
        if inst.t in ("CE", "PE") and inst.u:
            name = inst.u.upper()
            if not is_mcx_underlying(name):
                result.add(name)
    return result

def _movers_parse_broker_quote(
    kite_key: str,
    exchange: str,
    q: dict,
) -> tuple[float, float, Optional[str]]:
    """Extract ``(broker_ltp, prev_close, row_quote_symbol)`` from a raw
    Kite quote dict.

    ``row_quote_symbol`` is the resolved contract name for MCX rows (e.g.
    ``CRUDEOIL26JUNFUT``) so the frontend can key SSE lookups correctly.
    NSE rows return ``None`` — the bare underlying IS the SSE key."""
    broker_ltp = float(q.get("last_price") or 0.0)
    ohlc = q.get("ohlc") or {}
    prev_close = close_or_zero(ohlc)
    row_quote_symbol: Optional[str] = None
    if exchange == "MCX" and kite_key.startswith("MCX:"):
        row_quote_symbol = kite_key[4:]
    return broker_ltp, prev_close, row_quote_symbol
