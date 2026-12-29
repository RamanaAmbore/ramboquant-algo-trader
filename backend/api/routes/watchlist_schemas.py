"""Watchlist / movers request-response schemas and the synthetic demo
watchlist. Extracted verbatim from `routes/watchlist.py` (no behaviour
change); the facade re-exports every name."""

from typing import Optional

import msgspec

class WatchlistItemInfo(msgspec.Struct):
    id: int
    watchlist_id: int
    tradingsymbol: str
    exchange: str
    sort_order: int
    added_at: str
    # Optional operator-supplied display name. Frontend shows alias when
    # present and falls back to tradingsymbol.
    alias: Optional[str] = None

class WatchlistInfo(msgspec.Struct):
    id: int
    name: str
    sort_order: int
    is_default: bool
    is_pinned: bool
    item_count: int
    created_at: str
    updated_at: str
    # is_global=true rows are shared across every user; only admin /
    # designated roles can mutate them. Frontend hides Rename / Delete
    # / item-write affordances on global rows for non-admin users.
    is_global: bool = False

class WatchlistFull(msgspec.Struct):
    """A single watchlist + every item it contains."""
    id: int
    name: str
    sort_order: int
    is_default: bool
    is_pinned: bool
    created_at: str
    updated_at: str
    items: list[WatchlistItemInfo]
    is_global: bool = False

class CreateWatchlistRequest(msgspec.Struct):
    name: str

class RenameWatchlistRequest(msgspec.Struct):
    name: Optional[str] = None
    sort_order: Optional[int] = None
    is_default: Optional[bool] = None
    is_pinned: Optional[bool] = None

class AddItemRequest(msgspec.Struct):
    tradingsymbol: str
    exchange: str
    sort_order: Optional[int] = None
    # Optional operator-supplied display name for the row. Empty/None
    # leaves alias unset; the grid then shows the raw tradingsymbol.
    alias: Optional[str] = None

class ReorderItemRequest(msgspec.Struct):
    # PATCH on an item — operator can set sort_order, alias, or both.
    # Either field may be omitted.
    sort_order: Optional[int] = None
    alias: Optional[str] = None

class WatchlistQuote(msgspec.Struct):
    """Live market quote for a single watchlist item."""
    item_id: int
    tradingsymbol: str       # the symbol the user stored (e.g. "GOLD")
    quote_symbol: str        # the symbol we resolved + fetched (e.g. "GOLDM25APRFUT")
    exchange: str
    ltp: float
    bid: Optional[float] = None
    ask: Optional[float] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    close: Optional[float] = None   # prior-day close — used for day change
    change: float = 0.0              # ltp - close (signed ₹)
    change_pct: float = 0.0          # (ltp - close) / close × 100
    volume: int = 0
    stale: bool = False              # true when broker returned no quote
    price_estimated: bool = False    # #141: older stored price / pre-open indicative

class WatchlistQuotes(msgspec.Struct):
    watchlist_id: int
    refreshed_at: str
    items: list[WatchlistQuote]

class MoverRow(msgspec.Struct):
    tradingsymbol: str
    exchange: str
    last_price: float
    previous_close: float
    change_pct: float
    peak_pct: float
    sticky: bool   # True iff abs(change_pct) currently < threshold but was >= threshold earlier today
    # Unified animation model (Jul 2026). See schemas.PositionRow for the
    # full triad rationale. Defaults preserve backward compatibility for
    # callers not yet consuming the unified fields.
    price_source: str = "live"
    current_price: float = 0.0
    is_animating: bool = True
    # Resolved broker/SSE key for MCX commodities. MCX movers use a bare
    # underlying root as tradingsymbol (e.g. "CRUDEOIL") while the Kite
    # ticker and symbolStore are keyed on the front-month contract
    # ("CRUDEOIL26JUNFUT"). Without this field the frontend _liveLtpSnap
    # lookup always misses for MCX mover rows and cells fall back to the
    # polled last_price (30 s cadence) instead of the sub-second SSE tick.
    # NSE rows leave this None — the bare tradingsymbol IS the quote key.
    quote_symbol: Optional[str] = None
    price_estimated: bool = False
    # #141: which side the name belonged to, kept while the change reads 0 before the open
    direction: Optional[str] = None

class MoversResponse(msgspec.Struct):
    movers: list[MoverRow]
    threshold_pct: float
    session_date: str   # ISO date "2026-05-13" — when the sticky set last reset
    # ISO-8601 UTC string when this snapshot was captured.
    # Non-null only when serving a persisted off-hours snapshot so the
    # frontend can show "Last updated: <time>" rather than a live label.
    captured_at: Optional[str] = None

# ---------------------------------------------------------------------------
# Demo synthetic watchlist
# ---------------------------------------------------------------------------
# Anonymous prod visitors (demo sessions) have no user_id and so can't be
# served real watchlists. We synthesise a single "Markets" list with the
# canonical seed (indices + commodities + USDINR) so demo viewers see the
# same pinned-underlyings + market-data block a logged-in partner would
# see on first sign-in. Read-only — every write endpoint stays jwt-only
# so demo can't mutate.
DEMO_WATCHLIST_ID = -1

# Renamed to "Pinned" to match the authenticated experience — the user
# saw "Markets ★" in the manage-watchlists dropdown whenever their JWT
# expired and the API silently fell back to this demo synthetic list.
DEMO_WATCHLIST_NAME = "Pinned"

def _demo_watchlist_items() -> list[WatchlistItemInfo]:
    """Synthetic items derived from the same seed real users get. Each
    gets a deterministic negative id so the frontend's item_id-keyed
    quote map works without collisions against real ids."""
    from backend.api.algo.watchlist_defaults import MARKETS_DEFAULT
    out: list[WatchlistItemInfo] = []
    for i, (sym, exch) in enumerate(MARKETS_DEFAULT):
        out.append(WatchlistItemInfo(
            id=-1000 - i,  # negative so it never collides with real ids
            watchlist_id=DEMO_WATCHLIST_ID,
            tradingsymbol=sym, exchange=exch,
            sort_order=i, added_at="",
        ))
    return out

def _demo_watchlist_items_as_objs() -> list:
    """Synthesise transient WatchlistItem-shaped objects for the quote
    pipeline. _fetch_quotes reads .id / .tradingsymbol / .exchange so a
    SimpleNamespace works; nothing persists to the DB."""
    from types import SimpleNamespace
    return [
        SimpleNamespace(
            id=info.id, tradingsymbol=info.tradingsymbol,
            exchange=info.exchange, watchlist_id=info.watchlist_id,
            sort_order=info.sort_order,
        )
        for info in _demo_watchlist_items()
    ]
