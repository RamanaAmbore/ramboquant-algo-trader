"""Spot / sim-response / MCX-anchor helpers split out of positions.py (pure no-behaviour extraction; positions re-exports every name). _enrich_position_greeks stays (it calls the patched _batch_fetch_spots through positions)."""

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.positions")


from backend.api.routes.positions_helpers import build_summary_from_rows
from backend.api.routes.positions_helpers import build_symbol_summary_from_rows
from backend.api.schemas import PositionRow
from backend.api.schemas import PositionsResponse
from backend.shared.helpers.date_time_utils import timestamp_display, timestamp_indian
import pandas as pd


async def _build_sim_positions_response() -> PositionsResponse:
    """Synthesize positions from the running SimDriver's own fabricated
    book (Sprint 23). Mirrors `_build_paper_positions_response()`'s own
    structure/discipline above — same "DataFrame → fillna → PositionRow
    per record → summary/symbol_summary" shape, same account-masking
    discipline (account is left RAW here; `apply_scope_and_mask` in the
    route handler masks it exactly once, same as the paper path — never
    mask inside this builder) — diverging only where sim's own data
    genuinely differs from paper's:

      - Sim's `_positions_rows` already carry a continuously-recomputed
        `last_price` / `pnl` / `day_change_val` / `bid` / `ask`
        (`sim/driver.py:_recompute_position_row()`, run at seed time
        AND on every scenario tick/move). There is no real KiteTicker
        tick or `daily_book` settlement snapshot to patch from — sim IS
        its own mark-to-market authority — so the ticker-LTP-patch and
        close-snapshot-override steps `_build_paper_positions_response`
        runs are skipped entirely here.
      - No `_pin_pending_open_rows` pending-open pin / `_apply_pending_
        open_tag` call. That pin protects a REAL pre-open LTP from
        moving before a REAL exchange segment has opened; the sim book
        is fully fabricated and has no real-exchange pre-open-gap
        exposure to guard against.
      - `SimDriver._margins_rows` has no analog built here —
        `PositionsResponse` carries no margin-shaped field at all
        (margins live on the separate `/api/funds` route, which is
        explicitly out of this sprint's `/api/positions`-only scope).
      - `realised` / `unrealised` are NEVER carried through from a
        LIVE-seeded row (scenarios.yaml ships no `initial:` blocks today,
        so `_sd_autoload_or_raise` falls through to the live broker book
        for nearly every real sim run — these two columns are then the
        BROKER's own frozen-at-seed-time values).
        `_recompute_position_row()` only ever rewrites `pnl` /
        `day_change_val` / `day_change` / `bid` / `ask` on every tick —
        it never touches `realised`/`unrealised` — so a stale nonzero
        `unrealised` would otherwise WIN over `pnl` in
        `positions_helpers.py:_row_baseline_diff_day_pnl`'s SSOT (which
        only falls back to `pnl` when realised AND unrealised are BOTH
        exactly 0 — `pnl_math.resolve_realised_unrealised`), freezing
        every account/symbol Day P&L rollup at its seed-time value while
        sim keeps ticking `pnl`. Dropped unconditionally so the fallback
        always engages — paper's own synthesized rows never carry these
        two fields either, for the identical reason.
      - `prev_close` / `prev_settlement_pnl` are derived from sim's own
        `close_price` + `day_change_val` (not left at PositionRow's bare
        defaults) so the baseline-diff SSOT (`pnl − prev_settlement_pnl`,
        now that realised/unrealised are dropped so it reduces to
        exactly that) reproduces sim's OWN `day_change_val` on the nose:
        a row with a real `close_price` (carried-over / live-seeded —
        has a genuine baseline) gets `prev_settlement_pnl = pnl −
        day_change_val`; a row with no `close_price` (fresh/custom, no
        baseline yet) gets `None`, the same "opened today" convention
        `_build_paper_positions_response` uses for a same-day paper
        position.

    Returns a PositionsResponse whose rows all carry mode='sim'. The
    caller (route handler) is responsible for setting
    `PositionsResponse.non_live_mode` — this function doesn't set it,
    matching `_build_paper_positions_response()`'s own division of
    responsibility (the explicit `?mode=paper`/`?mode=both` route
    branches call that builder too, and must NOT get `non_live_mode`
    set).
    """
    from backend.api.algo.sim.driver import get_driver

    driver = get_driver()
    raw_dicts = list(driver._positions_rows)
    if not raw_dicts:
        return PositionsResponse(rows=[], summary=[], refreshed_at=timestamp_display())

    raw = pd.DataFrame(raw_dicts)

    # `_apply_legacy_patch()` (sim/driver.py) can append a bare stub row
    # — `{"account": account}` plus whatever single column the legacy
    # dotted-key patch touched — straight into `_positions_rows` with no
    # `tradingsymbol`/`exchange`/`product`/`quantity`/`average_price` at
    # all. A row missing `tradingsymbol` (PositionRow's required field
    # with no default) is not a position this response can describe —
    # drop it rather than constructing a garbage PositionRow (NaN in a
    # required string field) that would poison JSON serialisation
    # downstream. A row with a real tradingsymbol always has one here;
    # every seeding path (`seed_live`, `_sd_parse_custom_row`, a
    # scripted YAML `initial.positions` entry) sets it.
    if 'tradingsymbol' not in raw.columns:
        return PositionsResponse(rows=[], summary=[], refreshed_at=timestamp_display())
    raw = raw[raw['tradingsymbol'].notna() & (raw['tradingsymbol'].astype(str).str.strip() != '')]
    if raw.empty:
        return PositionsResponse(rows=[], summary=[], refreshed_at=timestamp_display())

    # Never trust a live-seeded row's frozen realised/unrealised — see
    # docstring above. Dropping the columns (rather than zeroing them)
    # means PositionRow's own 0.0 defaults apply, which is exactly the
    # (0, 0) pair `resolve_realised_unrealised` needs to trigger its
    # pnl-fallback branch.
    raw = raw.drop(columns=[c for c in ('realised', 'unrealised') if c in raw.columns])

    # prev_close / prev_settlement_pnl — derived from sim's own
    # close_price + day_change_val (see docstring above for the exact
    # algebra). Computed BEFORE the blanket fillna(0) below so a missing
    # close_price/day_change_val/pnl reads as 0, matching
    # _recompute_position_row's own `.get(..., 0)` convention.
    if 'close_price' in raw.columns:
        _close = pd.to_numeric(raw['close_price'], errors='coerce').fillna(0)
        _pnl   = pd.to_numeric(raw.get('pnl', 0.0), errors='coerce').fillna(0)
        _dcv   = pd.to_numeric(raw.get('day_change_val', 0.0), errors='coerce').fillna(0)
        raw['prev_close'] = _close
        _has_baseline = _close > 0
        raw['prev_settlement_pnl'] = (_pnl - _dcv).where(_has_baseline, other=float('nan'))
    elif 'prev_settlement_pnl' not in raw.columns:
        # No daily_book/fill-ledger lineage of its own and no
        # close_price to derive one from — every row is "opened this
        # run". Left as NaN so the blanket fillna(0) below (which
        # explicitly excludes this column, same guard
        # _build_paper_positions_response uses) converts it to
        # PositionRow's `None` "no baseline yet" convention rather than
        # a fabricated 0.
        raw['prev_settlement_pnl'] = float('nan')

    # prev_settlement_pnl is deliberately excluded from the blanket
    # numeric fillna(0) below — same reasoning as the paper builder
    # above: NaN there must reach PositionRow as None, not a coerced 0.
    numeric = raw.select_dtypes(include='number').columns
    numeric = numeric.drop('prev_settlement_pnl', errors='ignore')
    raw[numeric] = raw[numeric].fillna(0)

    rows: list[PositionRow] = []
    valid = set(PositionRow.__struct_fields__)
    for r in raw.to_dict(orient='records'):
        kwargs = {k: (r[k] if r[k] is not None else 0) for k in r}
        if 'prev_settlement_pnl' in kwargs and pd.isna(kwargs['prev_settlement_pnl']):
            kwargs['prev_settlement_pnl'] = None
        kwargs.setdefault('last_price_stale', False)
        kwargs['mode'] = 'sim'
        kwargs = {k: v for k, v in kwargs.items() if k in valid}
        rows.append(PositionRow(**kwargs))

    summary = build_summary_from_rows(rows)
    symbol_summary = build_symbol_summary_from_rows(rows)
    return PositionsResponse(
        rows=rows, summary=summary, refreshed_at=timestamp_display(),
        symbol_summary=symbol_summary,
    )


# Closed-hours readers keep a spot a full day (the live window is one hour); 2026-12-27.
_CLOSED_SPOT_MAX_AGE_S = 86400.0


async def _stored_spots(keys: set[str]) -> dict[str, float]:
    """The stored closing price (`price_snapshot`, #141) of each key's newest completed
    session of its own exchange; an older session is never used (#130)."""
    from backend.api.algo import price_session
    from backend.api.persistence import price_snapshot_store as store
    out: dict[str, float] = {}
    now = timestamp_indian()
    sessions: dict = {}
    for key in keys:
        exch, _, sym = key.partition(":")
        try:
            market = price_session.market_of(exch.upper())
            if market is None:
                continue
            if market not in sessions:
                sessions[market] = await price_session.last_session(market, now)
            price = (await store.price_of(exch, sym, sessions[market])
                     if sessions[market] else None)
        except Exception as e:  # noqa: BLE001 - the spot stays a marked gap
            logger.warning(f"positions: stored spot unreadable for {key}: {e}")
            continue
        if price and price > 0:
            out[key] = price
    return out


def _frozen_spots(underlying_keys: set[str]) -> dict[str, float]:
    """Underlying spots for the CLOSED-hours path with NO broker REST call:
    the ticker's last tick (frozen at the close), then the last-known-good
    LTP cache, then the stored closing price (survives a restart). A key no source knows is simply absent (the option's
    `underlying_ltp` stays None -> its model value is a marked gap) — never
    a fresh quote() on a closed poll (closed-window gating invariant,
    2026-12-16 NavStrip audit R3)."""
    out: dict[str, float] = {}
    try:
        from backend.brokers.kite_ticker import get_ticker
        ticker = get_ticker()
    except Exception:
        ticker = None
    try:
        from backend.brokers.broker_apis import get_last_good_ltp
    except Exception:
        get_last_good_ltp = None
    for key in underlying_keys:
        exch, _, sym = key.partition(":")
        px = None
        if ticker is not None:
            try:
                px = ticker.get_ltp_by_sym(sym)
            except Exception:
                px = None
        if (px is None or px <= 0) and get_last_good_ltp is not None:
            try:
                px = get_last_good_ltp(sym, max_age_s=_CLOSED_SPOT_MAX_AGE_S, exchange=exch)
            except Exception:
                px = None
        if px is not None and float(px) > 0:
            out[key] = float(px)
    missing = set(underlying_keys) - set(out)
    if missing:
        from backend.api.persistence.write_queue import run_on_main_loop
        out.update(run_on_main_loop(_stored_spots(missing), default={}))
    return out


def _batch_fetch_spots(underlying_keys: set[str], *, closed_hours: bool = False) -> dict[str, float]:
    """Fetch last_price for each key in *underlying_keys* via one broker.quote() call.

    Returns a dict mapping each key to its spot price. Returns {} on broker
    failure so the caller can skip Greek computation gracefully.

    `closed_hours=True` never calls the broker: it reads the frozen ticker /
    last-known-good cache only (see `_frozen_spots`).
    """
    if closed_hours:
        return _frozen_spots(underlying_keys)
    from backend.brokers.registry import get_market_data_broker
    try:
        broker = get_market_data_broker()
        spot_data = broker.quote(list(underlying_keys)) or {}
        return {k: float(v.get("last_price") or 0.0) for k, v in spot_data.items()}
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Greeks enrich: underlying spot fetch failed: {exc}")
        return {}


def _subscribe_mcx_anchor_contracts_nowait(rows: list) -> None:
    """Fire-and-forget: subscribe each row's resolved
    `underlying_anchor_contract` to KiteTicker so a live tick exists for
    the frontend's live-tick-first tier chain, closing the up-to-5-minute
    gap before `background.py`'s own per-cycle MCX-anchor subscribe
    (`_add_mcx_spot_anchors`) next runs.

    Only relevant for the bimonthly-cycle MCX roots (GOLD/GOLDM/SILVER/
    SILVERM) whose real settlement-anchor future can differ from the
    plain front-month future `_add_mcx_spot_anchors` always subscribes —
    those roots are exactly the ones where `underlying_anchor_contract`
    is populated. Live path only (never the closed-hours snapshot path):
    there is no ticker to feed while the market is shut, and the
    snapshot read must not acquire this side effect.

    Must be called from an async context (uses `asyncio.create_task`),
    never from `_enrich_position_greeks` itself — that function runs
    inside `asyncio.to_thread()`, where there is no running event loop
    for `create_task` to attach to.
    """
    if not rows:
        return
    anchor_syms = {
        r.underlying_anchor_contract
        for r in rows
        if getattr(r, "underlying_anchor_contract", None)
    }
    if not anchor_syms:
        return
    try:
        import asyncio
        from backend.brokers.kite_ticker import get_ticker
        from backend.api.routes.options import _subscribe_anchor_nowait
        ticker = get_ticker()
        for anchor_sym in anchor_syms:
            # has_sym() pre-check so a repeat request (the common case —
            # most requests see the same already-subscribed anchor) skips
            # even the cheap day-cached token resolve, not just the
            # network hop.
            if not ticker.has_sym(anchor_sym):
                asyncio.create_task(_subscribe_anchor_nowait(anchor_sym, "MCX"))
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"positions: MCX anchor-contract subscribe skipped: {exc}")
