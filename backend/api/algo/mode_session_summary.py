"""
Shared end-of-run performance summary for the non-live execution modes
(sim / replay) — Sprint 27, extended by Sprint 28 with win/loss counts
and max drawdown.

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
    belongs to a later sprint, not here.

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

Sprint 28 — win/loss count and max drawdown.

`_gross_pnl_from_fill_rows()` is no longer replay-specific: it is the
ONE shared per-symbol, flat-trade classifier for BOTH modes. Investigated
before reuse (not assumed): sim's own `AlgoOrder(mode='sim')` rows carry
the identical shape this classifier already reads —
`_sim_write_algo_order_row()` (`actions_sim.py`) sets `transaction_type`/
`quantity`/`initial_price`/`status='OPEN'` at creation time, and
`PaperTradeEngine._paper_update_row_fields()` → `_paper_apply_fill_fields()`
(`paper.py`) flips `status` to `'FILLED'` and sets `fill_price` on a real
fill — the exact fields and status vocabulary `_gross_pnl_from_fill_rows()`
already filters on. So a sim run's win/loss count is derived from THIS
SAME function, scoped to `mode='sim'`, rather than a second, parallel
classifier. Sim's OWN total-P&L source stays `_gross_pnl_from_positions()`
— that one deliberately includes STILL-OPEN position P&L (sim tracks a
live book; replay does not), which is a genuinely different metric from
"how many of this run's CLOSED trades were winners" — the two are
complementary, not duplicates, and both are cheap to compute from data
already being queried for other reasons.

A flat symbol is a win (`sell_value - buy_value > 0`), a loss (`< 0`), or
a SCRATCH (exactly `0`, within a small float-noise epsilon). A scratch
counts as NEITHER a win nor a loss — it gets its own `scratch_count` —
matching standard trading-desk usage where a breakeven trade is not
scored as a losing one. A non-flat symbol (`non_flat`/`hung_positions`)
is excluded from all three counts, exactly as it is already excluded
from `total_pnl`.

`max_drawdown` is computed by `_compute_max_drawdown()` from an ordered,
caller-supplied `pnl_history` series (plain cumulative-P&L values, or
`(tick_index, value)` pairs — both drivers' own in-memory sampling shape;
see `sim/driver.py:_sd_sample_pnl_history()` and
`replay/driver.py:ReplayDriver.record_replay_fill()` /
`_apply_next_tick()`). This is the ONE place the drawdown MATH lives,
even though each driver supplies its own, differently-sourced series:
sim's series is total P&L including unrealized (mirrors its own
`total_pnl_remaining`), replay's is a running total of REALIZED P&L from
closed-trade cycles only (replay has no live positions book to re-value
each tick). The series itself stays in-memory/instance-scoped only — no
persistence, no downsampling — that is Sprint 29's job, which reuses this
exact primitive.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, NamedTuple, Optional, Sequence, Union

from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger(__name__)

# Mirrors `scripts/dhan_pnl_sync.py`'s own `_DHAN_RECON_FLAT_QTY_EPSILON` —
# replay quantities are plain ints, so exact-zero would do, but using the
# same epsilon convention keeps this function consistent with its
# precedent rather than inventing a second comparison rule.
_FLAT_QTY_EPSILON = 1e-6

# A flat symbol's realized value within this of exactly zero is a
# SCRATCH, not a win or a loss — guards against float noise on a
# hand-crafted "exactly breakeven" trade (e.g. BUY 50@100, SELL 50@100)
# without being wide enough to misclassify a genuinely small win/loss.
_SCRATCH_EPSILON = 1e-9

# One sample in a driver's own in-memory `pnl_history` series: either a
# plain cumulative-P&L number, or a `(tick_index, value)` pair (both
# drivers' real shape — see this module's own top-of-file docstring).
# Only the VALUE half is ever consumed by `_compute_max_drawdown()`; the
# index half is carried purely for Sprint 29's future reuse (downsampling
# / charting onto the session recording), never read here.
PnlHistorySample = Union[float, int, "tuple[int, float]", "list[Any]"]


class FillRowPnlResult(NamedTuple):
    """Return shape of `_gross_pnl_from_fill_rows()` — a plain 5-tuple
    (so existing positional-unpack/tuple-equality callers still work)
    with named fields for readability at new call sites.
    """
    total_pnl: float
    non_flat: int
    win_count: int
    loss_count: int
    scratch_count: int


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
) -> FillRowPnlResult:
    """Shared per-symbol, flat-trade classifier for BOTH modes — derived
    from `AlgoOrder(mode=mode)` FILL rows. See this module's own
    top-of-file docstring ("Sprint 28") for the full rationale on why
    this is no longer replay-only.

    For replay (which tracks no live positions book at all), this is
    ALSO the gross-P&L source: the caller uses `total_pnl`/`non_flat`
    directly. For sim (which tracks a live positions book via
    `_gross_pnl_from_positions()`), the caller uses only
    `win_count`/`loss_count`/`scratch_count` from here — sim's own
    `total_pnl`/`hung_positions` keep coming from the live book.

    Returns a `FillRowPnlResult` 5-tuple:
      - `total_pnl`: Σ(sell_value − buy_value) over FLAT symbols only.
      - `non_flat`: count of symbols still carrying a non-zero net
        quantity over the queried window — replay's analogue of sim's
        `hung_positions`, since replay genuinely tracks no live
        open/closed state of its own. EXCLUDED from all of `total_pnl`,
        `win_count`, `loss_count` and `scratch_count`.
      - `win_count` / `loss_count` / `scratch_count`: among FLAT symbols
        only, how many closed with a positive / negative / exactly-zero
        (within `_SCRATCH_EPSILON`) realized value. A scratch counts as
        NEITHER a win nor a loss (see top-of-file docstring).
    """
    if not session_started_at:
        return FillRowPnlResult(0.0, 0, 0, 0, 0)
    try:
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from sqlalchemy import select, and_
    except Exception as e:
        logger.warning(f"[MODE-SESSION-SUMMARY] fill-row P&L imports failed: {e}")
        return FillRowPnlResult(0.0, 0, 0, 0, 0)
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
            f"[MODE-SESSION-SUMMARY] fill-row P&L query failed (mode={mode!r}): {e}"
        )
        return FillRowPnlResult(0.0, 0, 0, 0, 0)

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
    win_count = 0
    loss_count = 0
    scratch_count = 0
    for bucket in by_symbol.values():
        net_qty = bucket["buy_qty"] - bucket["sell_qty"]
        if abs(net_qty) <= _FLAT_QTY_EPSILON:
            realized = bucket["sell_value"] - bucket["buy_value"]
            total_pnl += realized
            if realized > _SCRATCH_EPSILON:
                win_count += 1
            elif realized < -_SCRATCH_EPSILON:
                loss_count += 1
            else:
                scratch_count += 1
        else:
            non_flat += 1
    return FillRowPnlResult(total_pnl, non_flat, win_count, loss_count, scratch_count)


def _compute_max_drawdown(
    pnl_history: Optional[Sequence[PnlHistorySample]],
) -> float:
    """Standard peak-to-trough max drawdown over an ordered cumulative-
    P&L series: ``max(peak_so_far - value)`` scanning forward, where
    ``peak_so_far`` is the running maximum up to and including the
    current point.

    `pnl_history` accepts either a sequence of plain numbers, or a
    sequence of `(tick_index, value)` pairs (both real drivers' own
    in-memory sampling shape — see this module's own top-of-file
    docstring); only the VALUE half of a pair is ever used here.

    `None` or an empty series → `0.0` (nothing to compute a decline
    over — never an error, never a missing key). A single-point series
    → `0.0` (no second point to decline FROM). A monotonically
    increasing series → `0.0` exactly, by construction: the running
    peak always equals the current value on such a series, so
    `peak - value` is always `0`.
    """
    if not pnl_history:
        return 0.0
    values: list[float] = []
    for item in pnl_history:
        if isinstance(item, (tuple, list)):
            raw = item[-1] if item else None
        else:
            raw = item
        try:
            values.append(float(raw))
        except (TypeError, ValueError):
            continue
    if not values:
        return 0.0

    peak = values[0]
    max_dd = 0.0
    for v in values:
        if v > peak:
            peak = v
        decline = peak - v
        if decline > max_dd:
            max_dd = decline
    return max_dd


async def compute_session_summary(
    *,
    mode: str,
    session_started_at: Optional[datetime],
    tick_index: int = 0,
    positions_rows: Optional[list[dict]] = None,
    regime: Optional[str] = None,
    total_fees: Optional[float] = None,
    pnl_history: Optional[Sequence[PnlHistorySample]] = None,
    extra: Optional[dict] = None,
) -> dict:
    """Cheap end-of-session/iteration stats — total P&L, fees, position
    counts, win/loss counts, max drawdown. Shared by `SimDriver` and
    `ReplayDriver`.

    Parameters
    ----------
    mode:
        ``"sim"`` or ``"replay"`` — scopes the `AlgoOrder` queries (fees,
        the fill-row win/loss classifier, and replay's own gross-P&L
        derivation) to this mode only, so a sim run's stats never
        include a replay row sharing the same `created_at` window, and
        vice versa.
    session_started_at:
        The window's lower bound for the `AlgoOrder` queries — sim passes
        its own per-iteration `self.iteration_started_at`; replay passes
        its session's own `started_at`. `None` short-circuits every
        query to `0.0`/`0` (mirrors the pre-extraction sim behaviour of
        `_compute_iteration_fees()` returning early with no
        `iteration_started_at`).
    positions_rows:
        Sim's own live positions-book rows. When provided (even an empty
        list), gross P&L and the open/"hung" count come from here. When
        `None` (replay's case — it tracks no positions book at all),
        gross P&L and the open count are derived from `AlgoOrder(mode=
        mode)` FILL rows instead — see `_gross_pnl_from_fill_rows()`.
        Either way, `win_count`/`loss_count`/`scratch_count` ALWAYS come
        from `_gross_pnl_from_fill_rows()` — see Sprint 28's top-of-file
        docstring for why this one classifier now serves both modes.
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
    pnl_history:
        Caller's own in-memory, per-tick cumulative-P&L series (see
        `_compute_max_drawdown()`'s own docstring for the accepted
        shapes). `None` (the default) → `max_drawdown: 0.0`, never a
        missing key.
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

    # Always computed — both modes need `win_count`/`loss_count`/
    # `scratch_count` from here now; replay additionally needs
    # `total_pnl`/`non_flat` from it (sim's own come from the live
    # positions book instead). See Sprint 28's top-of-file docstring.
    fill_result = await _gross_pnl_from_fill_rows(
        mode=mode, session_started_at=session_started_at,
    )

    if positions_rows is not None:
        total_pnl, hung = _gross_pnl_from_positions(positions_rows)
    else:
        total_pnl, hung = fill_result.total_pnl, fill_result.non_flat

    max_drawdown = _compute_max_drawdown(pnl_history)

    summary: dict[str, Any] = {
        "tick_index":          tick_index,
        "total_pnl_remaining": total_pnl,
        "total_fees":          round(float(fees), 2),
        "net_pnl_remaining":   round(total_pnl - float(fees), 2),
        "hung_positions":      hung,
        "regime":              regime,
        "win_count":           fill_result.win_count,
        "loss_count":          fill_result.loss_count,
        "scratch_count":       fill_result.scratch_count,
        "max_drawdown":        max_drawdown,
    }
    if extra:
        summary.update(extra)
    return summary
