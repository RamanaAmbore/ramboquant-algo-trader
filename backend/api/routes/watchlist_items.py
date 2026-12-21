"""Watchlist CRUD handler helpers (auth, row/info converters, add/rename/
reorder field application). Extracted verbatim from `routes/watchlist.py`
(no behaviour change); the facade re-exports every name."""

from datetime import datetime, timezone
from typing import Optional

from litestar.exceptions import HTTPException
from sqlalchemy import select, func

from backend.api.database import async_session
from backend.api.models import User, Watchlist, WatchlistItem
from backend.api.routes.watchlist_schemas import (
    WatchlistInfo, WatchlistItemInfo, ReorderItemRequest, RenameWatchlistRequest,
)
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Cap per watchlist — Kite's `quote()` batch tops out around 500 keys
# but the UI gets unreadable past ~50. 100 leaves headroom.
_MAX_ITEMS_PER_LIST = 100

def _actor_sub(request) -> str:
    payload = getattr(request.state, "token_payload", {}) or {}
    return payload.get("sub", "")

async def _resolve_user_id(session, username: str) -> int:
    row = await session.execute(select(User.id).where(User.username == username))
    uid = row.scalar_one_or_none()
    if uid is None:
        raise HTTPException(status_code=404, detail="User not found")
    return int(uid)

def _wl_info(wl: Watchlist, item_count: int) -> WatchlistInfo:
    return WatchlistInfo(
        id=wl.id, name=wl.name, sort_order=wl.sort_order,
        is_default=wl.is_default, is_pinned=wl.is_pinned,
        is_global=getattr(wl, "is_global", False),
        item_count=item_count,
        created_at=wl.created_at.isoformat() if wl.created_at else "",
        updated_at=wl.updated_at.isoformat() if wl.updated_at else "",
    )

def _item_info(it: WatchlistItem) -> WatchlistItemInfo:
    return WatchlistItemInfo(
        id=it.id, watchlist_id=it.watchlist_id,
        tradingsymbol=it.tradingsymbol, exchange=it.exchange,
        alias=getattr(it, "alias", None),
        sort_order=it.sort_order,
        added_at=it.added_at.isoformat() if it.added_at else "",
    )

async def _expand_root_items_to_futures(items) -> list[WatchlistItemInfo]:
    """For every stored item whose tradingsymbol is a bare MCX commodity
    root (no FUT suffix), replace it with actual contract item(s) resolved
    via the instruments cache.

    MCX commodity roots (GOLD, CRUDEOIL, etc.): expand to front + next
    month (up to 2 rows). Rollover is automatic — the stored root never
    needs to change.

    CDS currency roots (USDINR, etc.): pass through unchanged as bare
    roots. The quote pipeline (_build_quote_key) and SSE subscription
    path each resolve the bare root to the active near-month contract at
    call time — no frontend alias needed. Convention matches MCX bare
    roots: the grid shows "USDINR", not the dated contract name.

    Items that already carry a tradeable contract name (FUT suffix, NSE
    equity, ETF, index) pass through unchanged.

    The expanded items use the parent row's id with a suffix appended as
    a sort key — frontend treats each as a normal item; delete operations
    against the parent id still target the stored bare-root row."""
    from backend.api.algo.derivatives import lookup_mcx_futures_list
    out: list[WatchlistItemInfo] = []
    for it in items:
        sym = (it.tradingsymbol or "").upper()
        exch = (it.exchange or "").upper()
        # Anything already with FUT in its name, or anything on NSE/BSE/
        # NFO/CDS etc., is already tradeable (or a bare CDS root that
        # passes through as-is) — pass through.
        if "FUT" in sym or exch != "MCX":
            out.append(_item_info(it))
            continue
        # MCX commodity roots: front + next month (up to 2 rows).
        # Resolve the front + next month future for this commodity root.
        # Empty list ⇒ instruments cache cold or the root has no listed
        # futures; pass the raw row through so the operator still sees
        # something (worst case the cell renders the bare name until the
        # next API roundtrip).
        futures = await lookup_mcx_futures_list(sym, limit=2)
        if not futures:
            out.append(_item_info(it))
            continue
        for i, fsym in enumerate(futures):
            # Synthetic id pattern: parent_id * 1000 + i. Lets the
            # frontend treat each expansion as a unique row + lets the
            # backend recover the parent id on delete via `id // 1000`.
            out.append(WatchlistItemInfo(
                id=it.id * 1000 + i,
                watchlist_id=it.watchlist_id,
                tradingsymbol=fsym,
                exchange=exch,
                alias=getattr(it, "alias", None),
                sort_order=it.sort_order * 10 + i,
                added_at=it.added_at.isoformat() if it.added_at else "",
            ))
    return out

def _is_designated_role(request) -> bool:
    """True when the JWT payload says role ∈ {admin, designated}.
    Gates writes on the global Pinned row."""
    payload = getattr(request.state, "token_payload", {}) or {}
    role = str(payload.get("role", "")).lower()
    return role in ("admin", "designated")

async def _add_item_authorize_and_insert(
    wl_id: int,
    tradingsymbol: str,
    exchange: str,
    alias: Optional[str],
    sort_order_hint: Optional[int],
    username: str,
    request,
) -> "WatchlistItem":
    """Fetch + authorize the watchlist, run cap + dedupe checks, then
    INSERT the new item and commit. Returns the persisted ``WatchlistItem``."""
    async with async_session() as session:
        user_id = await _resolve_user_id(session, username)
        wl_row = await session.execute(
            select(Watchlist).where(
                Watchlist.id == wl_id,
                ((Watchlist.user_id == user_id) | (Watchlist.is_global == True)),
            )
        )
        wl = wl_row.scalar_one_or_none()
        if not wl:
            raise HTTPException(status_code=404, detail="Watchlist not found")
        if wl.is_global and not _is_designated_role(request):
            raise HTTPException(
                status_code=403,
                detail="Pinned watchlist can only be edited by designated partners",
            )
        count_r = await session.execute(
            select(func.count(WatchlistItem.id))
            .where(WatchlistItem.watchlist_id == wl_id)
        )
        if int(count_r.scalar() or 0) >= _MAX_ITEMS_PER_LIST:
            raise HTTPException(
                status_code=409,
                detail=f"Watchlist cap reached ({_MAX_ITEMS_PER_LIST} items)",
            )
        dup_r = await session.execute(
            select(WatchlistItem.id).where(
                WatchlistItem.watchlist_id == wl_id,
                WatchlistItem.tradingsymbol == tradingsymbol,
                WatchlistItem.exchange      == exchange,
            )
        )
        if dup_r.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=409,
                detail=f"{exchange}:{tradingsymbol} already in this watchlist",
            )
        max_sort_r = await session.execute(
            select(func.coalesce(func.max(WatchlistItem.sort_order), -1))
            .where(WatchlistItem.watchlist_id == wl_id)
        )
        sort_val = (sort_order_hint if sort_order_hint is not None
                    else int(max_sort_r.scalar() or -1) + 1)
        now = datetime.now(timezone.utc)
        it = WatchlistItem(
            watchlist_id=wl_id,
            tradingsymbol=tradingsymbol, exchange=exchange,
            alias=alias,
            sort_order=sort_val, added_at=now,
        )
        session.add(it)
        wl.updated_at = now
        await session.commit()
    return it

async def _add_item_ticker_subscribe(tradingsymbol: str, exchange: str) -> None:
    """Push the newly added symbol to the KiteTicker for live ticks.
    Non-fatal: ticker subscription failure never blocks the add response."""
    try:
        from backend.api.routes.quote import _resolve_token_for_sym
        from backend.brokers.kite_ticker import get_ticker
        tok = await _resolve_token_for_sym(tradingsymbol, exchange)
        if tok is not None:
            await get_ticker().subscribe_with_sym_async([(tok, tradingsymbol)])
            logger.debug(
                f"Watchlist: subscribed ticker token={tok} for "
                f"{exchange}:{tradingsymbol}"
            )
    except Exception as _te:
        logger.debug(
            f"Watchlist: ticker subscribe skipped for "
            f"{exchange}:{tradingsymbol}: {_te}"
        )

def _apply_reorder_fields(
    it: "WatchlistItem",
    data: "ReorderItemRequest",
) -> None:
    """Apply sort_order and alias updates from a PATCH item request to
    ``it`` in-place. Empty alias string clears the alias."""
    if data.sort_order is not None:
        it.sort_order = int(data.sort_order)
    if data.alias is not None:
        a = data.alias.strip()
        if a and len(a) > 64:
            raise HTTPException(status_code=422, detail="Alias too long")
        it.alias = a or None

async def _apply_rename_fields(
    session,
    wl: "Watchlist",
    wl_id: int,
    user_id: int,
    data: "RenameWatchlistRequest",
) -> None:
    """Apply the mutable fields from a PATCH watchlist request to ``wl``
    in-place. Validates name length; enforces single-default invariant via
    a bulk UPDATE when ``is_default=True`` is requested."""
    if data.name is not None:
        name = (data.name or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="Name required")
        if len(name) > 64:
            raise HTTPException(status_code=422, detail="Name too long")
        wl.name = name
    if data.sort_order is not None:
        wl.sort_order = int(data.sort_order)
    if data.is_default is not None:
        if data.is_default:
            from sqlalchemy import update
            await session.execute(
                update(Watchlist)
                .where(Watchlist.user_id == user_id, Watchlist.id != wl_id)
                .values(is_default=False)
            )
        wl.is_default = bool(data.is_default)
    if data.is_pinned is not None:
        wl.is_pinned = bool(data.is_pinned)
