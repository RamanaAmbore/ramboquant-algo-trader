"""
Shared end-of-run performance summary for the non-live execution modes
(sim / replay) — Sprint 27.

Extracted from `SimDriver._compute_iteration_summary()` /
`_compute_iteration_fees()` (`backend/api/algo/sim/driver.py`), which were
hardwired to sim-only concepts (`self._positions_rows`, `self.
iteration_started_at`, `self.iteration_regime`, `self._sim_alert_state`).
`compute_session_summary()` below is the one shared function both
`SimDriver` and `ReplayDriver` call — every sim-specific input is now a
parameter, not an assumption baked into the body.

Two structurally different gross-P&L sources, picked by the caller via
`positions_rows`:

  - **Sim** passes its own live `_positions_rows` (each row carries a real
    `pnl` field — sim tracks a live positions book). Gross P&L is the sum
    of `pnl` across all rows, exactly as `_compute_iteration_summary()`
    did. `hung_positions` is the count of rows with a non-zero `quantity`.

  - **Replay never tracks a live positions book** — every `AlgoOrder(mode=
    'replay')` row lands immediately in a terminal status with no fill
    lifecycle (see `actions_sim.py:_replay_paper_trade()`'s own
    docstring). So replay passes `positions_rows=None`, and gross P&L is
    instead derived from the `AlgoOrder(mode='replay')` FILL rows
    themselves: Σsell_value − Σbuy_value per symbol, restricted to
    symbols that are genuinely FLAT (net qty == 0) over the queried
    window — the SAME simplified approach
    `scripts/dhan_pnl_sync.py:get_dhan_tradebook_realized_pnl()` already
    uses for the identical reason (that function's own docstring:
    "NOT full FIFO-matched realized P&L... out of scope"). A non-flat
    symbol (still carries an open leg at the end of the window) is
    EXCLUDED from the P&L sum and counted instead under `hung_positions`
    — never silently included with a P&L figure derived from a mix of
    closed and still-open cost basis. Full per-trade FIFO matching
    belongs to a later sprint (S28's win/loss-count work), not here.

    Only `status == 'FILLED'` rows count as an actual executed trade —
    `UNFILLED` rows still carry a recorded limit price but never traded,
    and `REJECTED` rows carry no price at all; including either would
    misstate turnover that never happened.

Fees (`total_fees`) generalize `_compute_iteration_fees()`'s body
verbatim for sim (`filled_only=False`, the default): the `mode` literal
became a parameter. Querying `AlgoOrder.mode == mode` (never a bare
`'sim'`/`'replay'` literal) is what keeps a sim run's fees from ever
summing a replay row sharing the same `created_at` window, and vice
versa. For replay specifically (`positions_rows=None` → `filled_only=
True`), fees are ALSO scoped to `status == 'FILLED'` — a deliberate,
documented deviation from "byte-identical sim fee logic", needed because
replay (unlike sim) writes `UNFILLED` rows that still carry a recorded
limit price; counting their fees would charge for a trade that never
executed. See `_session_fees()`'s own docstring.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Mirrors `scripts/dhan_pnl_sync.py`'s own `_DHAN_RECON_FLAT_QTY_EPSILON` —
# replay quantities are plain ints, so exact-zero would do, but using the
# same epsilon convention keeps this function consistent with its
# precedent rather than inventing a second comparison rule.
_FLAT_QTY_EPSILON = 1e-6


async def _session_fees(
    *, mode: str, session_started_at: Optional[datetime],
    filled_only: bool = False,
) -> float:
    """Sum Kite-style brokerage + STT + ancillary + GST for every
    `AlgoOrder(mode=mode)` row written on or after `session_started_at`.

    Generalizes `SimDriver._compute_iteration_fees()`'s body verbatim —
    same `compute_order_fees()` call, same best-effort-returns-0-on-error
    discipline, same field mapping. The only change for `filled_only=
    False` (the default, sim's own value — byte-identical to the
    pre-extraction body) is `AlgoOrder.mode == 'sim'` became `AlgoOrder.
    mode == mode`.

    `filled_only=True` (passed by `compute_session_summary()` for
    replay) additionally filters `AlgoOrder.status == 'FILLED'`. Without
    this, an `UNFILLED` row (which still carries a recorded limit price
    — see `actions_sim.py:_replay_paper_trade()`'s own docstring) would
    add a brokerage/STT charge for a trade that never actually executed,
    inflating `total_fees` and therefore understating `net_pnl_remaining`.
    Sim never needs this — a sim row's fee was always counted regardless
    of its own status, and changing that for sim would break this
    sprint's own byte-identical regression requirement.
    """
    if not session_started_at:
        return 0.0
    try:
        from backend.shared.helpers.fees import compute_order_fees
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from sqlalchemy import select, and_
    except Exception as e:
        logger.warning(f"[MODE-SESSION-SUMMARY] fee imports failed: {e}")
        return 0.0
    try:
        filters = [
            AlgoOrder.mode == mode,
            AlgoOrder.created_at >= session_started_at,
        ]
        if filled_only:
            filters.append(AlgoOrder.status == "FILLED")
        async with async_session() as s:
            rows = (await s.execute(
                select(AlgoOrder).where(and_(*filters))
            )).scalars().all()
        fees = 0.0
        for o in rows:
            fees += compute_order_fees({
                "tradingsymbol":    o.symbol,
                "transaction_type": o.transaction_type,
                "quantity":         o.quantity,
                "fill_price":       o.fill_price,
                "initial_price":    o.initial_price,
            })
        return fees
    except Exception as e:
        logger.warning(
            f"[MODE-SESSION-SUMMARY] fee computation failed (mode={mode!r}): {e}"
        )
        return 0.0


def _gross_pnl_from_positions(positions_rows: list[dict]) -> tuple[float, int]:
    """Sim's own gross-P&L source — byte-identical to
    `_compute_iteration_summary()`'s inline computation."""
    rows = list(positions_rows)
    total_pnl = sum(float(r.get("pnl") or 0) for r in rows)
    hung = sum(1 for r in rows if int(r.get("quantity") or 0) != 0)
    return total_pnl, hung


async def _gross_pnl_from_fill_rows(
    *, mode: str, session_started_at: Optional[datetime],
) -> tuple[float, int]:
    """Replay's gross-P&L source — derived from `AlgoOrder(mode=mode)`
    FILL rows, since replay tracks no live positions book. See this
    module's own top-of-file docstring for the full rationale.

    Returns `(total_pnl, non_flat_symbol_count)`. `non_flat_symbol_count`
    is the number of symbols excluded from `total_pnl` because they still
    carried a non-zero net quantity over the queried window — replay's
    analogue of sim's `hung_positions` (an "open" count), since replay
    genuinely tracks no live open/closed state of its own.
    """
    if not session_started_at:
        return 0.0, 0
    try:
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from sqlalchemy import select, and_
    except Exception as e:
        logger.warning(f"[MODE-SESSION-SUMMARY] replay P&L imports failed: {e}")
        return 0.0, 0
    try:
        async with async_session() as s:
            rows = (await s.execute(
                select(AlgoOrder).where(and_(
                    AlgoOrder.mode == mode,
                    AlgoOrder.status == "FILLED",
                    AlgoOrder.created_at >= session_started_at,
                ))
            )).scalars().all()
    except Exception as e:
        logger.warning(
            f"[MODE-SESSION-SUMMARY] replay P&L query failed (mode={mode!r}): {e}"
        )
        return 0.0, 0

    by_symbol: dict[str, dict[str, float]] = {}
    for o in rows:
        try:
            qty = float(o.quantity or 0)
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        # `fill_price` first, `initial_price` fallback — same preference
        # order `compute_order_fees()`'s own `_parse_order_fields()` uses.
        # Replay's own writer (`actions_sim.py:_replay_paper_trade()`)
        # only ever sets `initial_price`, never `fill_price` — there is no
        # separate fill-lifecycle price for a row that fills immediately.
        raw_price = o.fill_price if o.fill_price is not None else o.initial_price
        if raw_price is None:
            continue
        try:
            price = float(raw_price)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue

        side = str(o.transaction_type or "").upper()
        if side not in ("BUY", "SELL"):
            continue
        bucket = by_symbol.setdefault(o.symbol, {
            "buy_qty": 0.0, "sell_qty": 0.0, "buy_value": 0.0, "sell_value": 0.0,
        })
        value = qty * price
        if side == "BUY":
            bucket["buy_qty"] += qty
            bucket["buy_value"] += value
        else:
            bucket["sell_qty"] += qty
            bucket["sell_value"] += value

    total_pnl = 0.0
    non_flat = 0
    for bucket in by_symbol.values():
        net_qty = bucket["buy_qty"] - bucket["sell_qty"]
        if abs(net_qty) <= _FLAT_QTY_EPSILON:
            total_pnl += bucket["sell_value"] - bucket["buy_value"]
        else:
            non_flat += 1
    return total_pnl, non_flat


async def compute_session_summary(
    *,
    mode: str,
    session_started_at: Optional[datetime],
    tick_index: int = 0,
    positions_rows: Optional[list[dict]] = None,
    regime: Optional[str] = None,
    total_fees: Optional[float] = None,
    extra: Optional[dict] = None,
) -> dict:
    """Cheap end-of-session/iteration stats — total P&L, fees, position
    counts. Shared by `SimDriver` and `ReplayDriver`.

    Parameters
    ----------
    mode:
        ``"sim"`` or ``"replay"`` — scopes the `AlgoOrder` queries (fees,
        and replay's own gross-P&L derivation) to this mode only, so a
        sim run's fees never include a replay row sharing the same
        `created_at` window, and vice versa.
    session_started_at:
        The window's lower bound for the `AlgoOrder` queries — sim passes
        its own per-iteration `self.iteration_started_at`; replay passes
        its session's own `started_at`. `None` short-circuits both
        queries to `0.0`/`0` (mirrors the pre-extraction sim behaviour of
        `_compute_iteration_fees()` returning early with no
        `iteration_started_at`).
    positions_rows:
        Sim's own live positions-book rows. When provided (even an empty
        list), gross P&L and the open/"hung" count come from here. When
        `None` (replay's case — it tracks no positions book at all),
        gross P&L and the open count are derived from `AlgoOrder(mode=
        mode)` FILL rows instead — see `_gross_pnl_from_fill_rows()`.
    total_fees:
        Pre-computed fees, used verbatim with no further query. `None`
        (the default) computes fees internally via `_session_fees()`.
        Sim's own abort/cancel path passes `0.0` here deliberately — the
        pre-extraction `_compute_iteration_summary()` had that exact
        default (no fee computation on an aborted iteration), and this
        preserves it byte-for-byte rather than silently starting a DB
        query on a path that never had one.
    regime:
        Sim-only — the active scenario regime label. `None` for replay.
    extra:
        Caller-specific additions merged into the returned dict (e.g.
        sim's own `lifespan_exhausted_agents`). Applied last, so an
        `extra` key can shadow one of this function's own keys if a
        caller ever needs that (none does today).
    """
    if total_fees is None:
        # `filled_only=True` precisely when `positions_rows is None`
        # (replay's own signature, never sim's — sim always passes its
        # own `_positions_rows` list, even when empty). Replay's rows
        # include UNFILLED entries that still carry a recorded limit
        # price; counting their fees would charge for a trade that never
        # executed. See `_session_fees()`'s own docstring.
        fees = await _session_fees(
            mode=mode, session_started_at=session_started_at,
            filled_only=(positions_rows is None),
        )
    else:
        fees = float(total_fees)

    if positions_rows is not None:
        total_pnl, hung = _gross_pnl_from_positions(positions_rows)
    else:
        total_pnl, hung = await _gross_pnl_from_fill_rows(
            mode=mode, session_started_at=session_started_at,
        )

    summary: dict[str, Any] = {
        "tick_index":          tick_index,
        "total_pnl_remaining": total_pnl,
        "total_fees":          round(float(fees), 2),
        "net_pnl_remaining":   round(total_pnl - float(fees), 2),
        "hung_positions":      hung,
        "regime":              regime,
    }
    if extra:
        summary.update(extra)
    return summary
