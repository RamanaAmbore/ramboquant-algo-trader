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
persistence, no downsampling, at the point it is SAMPLED.

Sprint 29 — persisted, downsampled equity curve.

`compute_session_summary()` now ALSO downsamples that same `pnl_history`
input (via `_downsample_pnl_history()`, below) into an `equity_curve` key
on its own returned dict — the SAME dict that was already being stamped
onto `ModeSession.summary` at session-close time (Sprint 27). No second
persistence path, no second column: a past session's equity curve is
simply one more key inside the summary JSON blob that already exists.

`_downsample_pnl_history()` buckets the (normalized) series into at most
`max_points // 2` contiguous, chronological buckets and keeps BOTH the
min-value point and the max-value point from every bucket (deduplicated
to one point when they're the same index — e.g. a flat bucket). This is
deliberately NOT a naive uniform stride (`series[::stride]`): a stride
can step clean over a sharp spike/dip sitting between two sampled
indices, silently contradicting `max_drawdown`'s own already-computed
value (a chart that doesn't show the dip the number claims happened).
Because every bucket's own min and max are always kept, the downsampled
series' global min and global max are PROVABLY identical to the full
series' global min/max — see
`TestDownsamplePnlHistory::test_downsampled_global_min_max_matches_full_series`
and the dedicated between-two-stride-points dip test.

Sprint 30 — buy-and-hold benchmark curve.

`compute_session_summary()` now ALSO returns a `benchmark_curve` key —
a simple equal-weight buy-and-hold comparison for the symbol(s) genuinely
TRADED this run, computed from price data each driver already captures
for its own charting (never a second historical fetch for the same
range). Shape and downsampling are byte-identical to `equity_curve`'s
own (`[tick_index, value]` pairs, through the SAME `_downsample_pnl_
history()`).

**Which symbols count as "involved".** `_benchmark_symbol_fills()`
derives this from the SAME `AlgoOrder(mode=mode, status='FILLED')` rows
`_gross_pnl_from_fill_rows()` already classifies (both now share one
query, `_fetch_filled_algo_orders()`) — never a second, independently
filtered way to decide "was this symbol in this run". A symbol whose
only fill rows are malformed (qty<=0, no usable price, an invalid side)
is excluded, mirroring `_gross_pnl_from_fill_rows()`'s own per-row
validity rule (duplicated here rather than shared code, since that
function returns only an aggregate tuple — never a structured per-
symbol breakdown — and its own return shape is deliberately left
untouched this sprint).

**Weighting rule (documented + tested explicitly, not left
ambiguous): EQUAL weight per involved symbol.** `_build_benchmark_
return_series()` is the plain, unweighted mean of each included
symbol's own return at each tick — never notional- or volume-weighted.
Each included symbol contributes at EVERY tick on the grid (the
included set is fixed up front, so the average's denominator never
changes mid-series — a symbol entering/leaving the composite would
otherwise produce a visible jump unrelated to any real price move):
before a symbol's own first observed tick it contributes a return of
`0` (as if bought at its own first observed price and held flat until
then); at or after that tick, its return is `(forward_filled_price /
first_price) - 1`, where the price is the most recently observed value
at or before that tick (never interpolated); after its own last
observation (e.g. a closed leg, or a capture gap) the last observed
price keeps being used — a flat buy-and-hold assumption, not a guess at
a later price.

**Exclusion rule (documented + tested explicitly): a symbol whose own
first OR last captured price is missing, zero, or otherwise
unavailable is excluded from the composite entirely** — never averaged
in at a fabricated price. This keeps one bad symbol from poisoning the
whole benchmark.

**Scaling — not notional-weighted, a separate uniform step.** The
dimensionless composite return is multiplied by `C`, the sum of each
INCLUDED symbol's own first (earliest `created_at`) fill's `qty ×
price` — the strategy's own real deployed capital, taken from the same
fill rows already used to determine involvement (never a second
fetch). This brings the series onto a rupee scale roughly comparable to
`equity_curve` for the same chart, without changing the equal-weighting
of the return math itself (`C` is a single scalar applied uniformly
after averaging).

**Tick alignment.** The composite is evaluated on the EXACT tick
indices `pnl_history` itself was sampled at (`_normalize_pnl_history_
points()`'s own index set) — never a separately invented timeline —
so `benchmark_curve` and `equity_curve` always land on directly
comparable x-axis positions before downsampling. Each driver supplies
its own `price_history: {symbol: [(tick_index, price), ...]}` via a
small adapter (`SimDriver._sd_benchmark_price_series()` /
`ReplayDriver._rd_benchmark_price_series()`) that normalizes its own
already-captured price data into this one common shape — see each
adapter's own docstring for how its driver guarantees the tick index
lines up exactly with `pnl_history`'s own.

`None`/empty `price_history`, no involved symbols, or no overlap at all
with `pnl_history`'s own tick grid all degrade to `benchmark_curve:
[]` — never a missing key, never a raised exception (the whole
computation is wrapped in `compute_session_summary()`'s own
best-effort guard).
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


async def _fetch_filled_algo_orders(
    *, mode: str, session_started_at: Optional[datetime],
) -> list:
    """Shared `AlgoOrder(mode=mode, status='FILLED', created_at>=
    session_started_at)` fetch — Sprint 30 extraction of what used to
    be `_gross_pnl_from_fill_rows()`'s own inline query, so `compute_
    session_summary()` can fetch these rows ONCE and feed them to both
    that function (win/loss classification) and the buy-and-hold
    benchmark's symbol-involvement determination, rather than two
    independent DB round-trips for the identical filter.

    Byte-identical query/degrade behaviour to the pre-extraction
    inline code: `[]` (never raises) on a missing import or a query
    failure, and short-circuits to `[]` with no DB call at all when
    `session_started_at` is falsy.
    """
    if not session_started_at:
        return []
    try:
        from backend.api.database import async_session
        from backend.api.models import AlgoOrder
        from sqlalchemy import select, and_
    except Exception as e:
        logger.warning(f"[MODE-SESSION-SUMMARY] fill-row fetch imports failed: {e}")
        return []
    try:
        async with async_session() as s:
            rows = (await s.execute(
                select(AlgoOrder).where(and_(
                    AlgoOrder.mode == mode,
                    AlgoOrder.status == "FILLED",
                    AlgoOrder.created_at >= session_started_at,
                ))
            )).scalars().all()
        return list(rows)
    except Exception as e:
        logger.warning(
            f"[MODE-SESSION-SUMMARY] fill-row fetch failed (mode={mode!r}): {e}"
        )
        return []


async def _gross_pnl_from_fill_rows(
    *, mode: str, session_started_at: Optional[datetime],
    rows: Optional[list] = None,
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

    `rows` (Sprint 30, additive, default `None`) lets a caller that has
    ALREADY fetched the identical rows (via `_fetch_filled_algo_
    orders()`) pass them straight in, skipping a second DB round-trip.
    `None` (every pre-Sprint-30 caller) preserves the exact original
    behaviour — fetch internally via `_fetch_filled_algo_orders()`.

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
    if rows is None:
        rows = await _fetch_filled_algo_orders(
            mode=mode, session_started_at=session_started_at,
        )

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


# Sprint 29 — equity-curve downsampling cap. The plan's own text says "a
# few hundred points"; 300 sits in the middle of that range and, at
# `max_points // 2 = 150` buckets × 2 points/bucket, produces a curve
# detailed enough to show real shape on a chart without storing an
# unbounded series (a long-running sim/replay session samples once per
# tick, so an uncapped series could run into the tens of thousands of
# points).
_EQUITY_CURVE_MAX_POINTS = 300


def _normalize_pnl_history_points(
    pnl_history: Optional[Sequence[PnlHistorySample]],
) -> list[tuple[int, float]]:
    """Parse `pnl_history` into an ordered list of real `(tick_index,
    value)` pairs, skipping any unparseable entry — the same leniency
    `_compute_max_drawdown()` already applies, kept as a SEPARATE helper
    here (rather than reusing that function's own inline loop) because
    downsampling needs the index half of each sample too, which
    `_compute_max_drawdown()` deliberately discards.

    A plain-number entry (no tuple/list — e.g. the hand-written
    `[0, 100, 50, 150, 30, 200]` fixtures throughout this module's own
    test suite) is assigned its own position in the sequence (the
    `enumerate()` index) as its tick_index, since there is no other
    index to recover. A `(tick_index, value)` pair uses its own first
    element verbatim.
    """
    if not pnl_history:
        return []
    points: list[tuple[int, float]] = []
    for i, item in enumerate(pnl_history):
        if isinstance(item, (tuple, list)):
            if not item:
                continue
            idx_raw = item[0] if len(item) > 1 else i
            raw = item[-1]
        else:
            idx_raw = i
            raw = item
        try:
            idx = int(idx_raw)
        except (TypeError, ValueError):
            idx = i
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        points.append((idx, value))
    return points


def _downsample_pnl_history(
    pnl_history: Optional[Sequence[PnlHistorySample]],
    max_points: int = _EQUITY_CURVE_MAX_POINTS,
) -> list[list[Union[int, float]]]:
    """Downsample a driver's raw `pnl_history` series into a chart-ready
    equity curve, never losing the series' own true global min/max point.

    Output shape: a list of `[tick_index, value]` PAIRS (plain lists, not
    tuples — tuples don't round-trip through JSON the same way a list
    does, and this dict is persisted verbatim onto `ModeSession.summary`,
    a JSON column). `tick_index` is a plain `int`, `value` a plain
    `float` — both JSON-safe.

    `None` or an empty series → `[]`, never a missing key, never `None`.

    A series with `<= max_points` real (parseable) points is returned
    UNCHANGED (every point kept, same values, normalized to the
    `[idx, value]` list shape) — the common case for a short sim/replay
    run, where downsampling would just be lossy for no benefit.

    A longer series is split into `max(1, max_points // 2)` contiguous,
    chronological buckets (each bucket a plain slice of the ORIGINAL,
    time-ordered series — never a value-sorted resequencing). From each
    bucket, both the point with the bucket's own minimum value and the
    point with its own maximum value are kept (in their original
    chronological order within the bucket), collapsed to a single point
    when they're the same index (e.g. a perfectly flat bucket). This
    keeps the output at or under `max_points` in the typical case, while
    GUARANTEEING the downsampled series' global min and max exactly
    equal the full series' global min and max: the full series' true
    global min point sits inside exactly one bucket, and that bucket's
    own per-bucket min is (by definition) that same point — so it is
    never dropped. The identical argument holds for the global max.
    """
    points = _normalize_pnl_history_points(pnl_history)
    if not points:
        return []
    if len(points) <= max_points:
        return [[idx, val] for idx, val in points]

    num_buckets = max(1, max_points // 2)
    n = len(points)
    bucket_size = n / num_buckets  # float — spreads buckets evenly.

    out: list[list[Union[int, float]]] = []
    for b in range(num_buckets):
        start = int(b * bucket_size)
        end = int((b + 1) * bucket_size) if b < num_buckets - 1 else n
        if start >= end:
            continue
        bucket = points[start:end]
        min_point = min(bucket, key=lambda p: p[1])
        max_point = max(bucket, key=lambda p: p[1])
        if min_point[0] == max_point[0]:
            out.append([min_point[0], min_point[1]])
        elif min_point[0] < max_point[0]:
            out.append([min_point[0], min_point[1]])
            out.append([max_point[0], max_point[1]])
        else:
            out.append([max_point[0], max_point[1]])
            out.append([min_point[0], min_point[1]])
    return out


# ---------------------------------------------------------------------------
# Sprint 30 — buy-and-hold benchmark curve.
# ---------------------------------------------------------------------------

def _benchmark_symbol_fills(rows: "list") -> dict[str, dict[str, float]]:
    """For every row in `rows` that passes the identical qty/price/side
    validity rule `_gross_pnl_from_fill_rows()`'s own per-row loop
    applies, record the EARLIEST (by `created_at`) valid fill per
    symbol: its quantity, price, and `qty * price` notional.

    The KEYS of the returned dict are Sprint 30's definition of
    "symbols involved in this run" for the buy-and-hold benchmark — a
    symbol whose only fill rows are malformed (qty<=0, no usable
    price, an invalid side) is correctly excluded, matching
    `_gross_pnl_from_fill_rows()`'s own treatment of the identical row.

    `rows` need not arrive pre-sorted — ties on `created_at` (or a
    `None` value) are broken by `rows`' own iteration order, which is
    deterministic for a given query result even with no explicit
    `ORDER BY`.
    """
    valid: list[tuple] = []
    for o in rows:
        try:
            qty = float(o.quantity or 0)
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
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
        sym = getattr(o, "symbol", None)
        if not sym:
            continue
        created = getattr(o, "created_at", None)
        valid.append((created, sym, qty, price))

    valid.sort(key=lambda r: r[0] if r[0] is not None else datetime.min)
    out: dict[str, dict[str, float]] = {}
    for _created, sym, qty, price in valid:
        if sym in out:
            continue
        out[sym] = {"qty": qty, "price": price, "notional": qty * price}
    return out


def _build_benchmark_return_series(
    symbol_price_series: dict[str, list[tuple[int, float]]],
    tick_grid: Sequence[int],
) -> list[tuple[int, float]]:
    """Equal-weight composite buy-and-hold RETURN series (dimensionless
    — NOT yet scaled to rupees; see `_compute_benchmark_curve()` for
    the capital-scaling step).

    `symbol_price_series`: `{symbol: [(tick_index, price), ...]}`. Each
    series is re-sorted by `tick_index` here (defensive — the caller
    is expected to already hand these in ascending order). A series
    whose own first OR last price is missing/<=0 is excluded (defense
    in depth — see this module's own exclusion-rule docstring at the
    top of the file; `_compute_benchmark_curve()` applies the identical
    check up front too, to know which symbols contributed to `C`).

    `tick_grid`: the EXACT tick indices `compute_session_summary()`'s
    own `pnl_history` input was sampled at — the composite is evaluated
    at exactly these indices, never a separately invented timeline, so
    the benchmark curve and the equity curve always land on the same
    x-axis positions before downsampling. Must be ascending (the
    forward-fill walk below assumes it).

    Each INCLUDED symbol contributes at EVERY tick in `tick_grid` — the
    included set is fixed up front, so the composite average's
    denominator never changes mid-series:
      - Before a symbol's own first observed tick: contributes a
        return of `0` (as if bought at its own first observed price,
        held flat until then).
      - At or after its first observed tick: its return at `t` is the
        most recently observed price AT OR BEFORE `t` (forward-filled,
        never interpolated), divided by its own first price, minus 1.
      - After its own last observed tick (a closed leg, or a capture
        gap): the LAST observed price keeps being used — flat
        buy-and-hold, never a guessed later price.

    Returns `[]` when no symbol survives the exclusion rule, or
    `tick_grid` is empty.
    """
    if not symbol_price_series or not tick_grid:
        return []

    per_symbol_returns: dict[str, dict[int, float]] = {}
    for sym, series in symbol_price_series.items():
        if not series:
            continue
        ordered = sorted(series, key=lambda p: p[0])
        first_price = ordered[0][1]
        last_price_ever = ordered[-1][1]
        if not first_price or first_price <= 0:
            continue
        if not last_price_ever or last_price_ever <= 0:
            continue

        returns_for_grid: dict[int, float] = {}
        si = 0
        last_seen: Optional[float] = None
        for t in tick_grid:
            while si < len(ordered) and ordered[si][0] <= t:
                last_seen = ordered[si][1]
                si += 1
            returns_for_grid[t] = (
                0.0 if last_seen is None else (last_seen / first_price) - 1.0
            )
        per_symbol_returns[sym] = returns_for_grid

    if not per_symbol_returns:
        return []

    n = len(per_symbol_returns)
    out: list[tuple[int, float]] = []
    for t in tick_grid:
        total = sum(rs[t] for rs in per_symbol_returns.values())
        out.append((t, total / n))
    return out


def _compute_benchmark_curve(
    rows: "list",
    price_history: Optional[dict[str, Sequence[tuple[int, float]]]],
    pnl_history: Optional[Sequence[PnlHistorySample]],
) -> list[list[Union[int, float]]]:
    """Orchestrates the buy-and-hold benchmark for `compute_session_
    summary()`'s new `benchmark_curve` key:

      1. Which symbols were genuinely traded this run, and their
         opening notional (`_benchmark_symbol_fills()`).
      2. The equal-weight composite RETURN series on the equity curve's
         own tick grid (`_build_benchmark_return_series()`).
      3. Scale the composite by `C` — the sum of each INCLUDED symbol's
         own first-fill notional (its real deployed capital) — a
         single uniform multiplier applied AFTER averaging, so it
         never changes the equal-weighting of the return math itself.
      4. Downsample through the EXACT SAME `_downsample_pnl_history()`
         `equity_curve` itself uses — never a second downsampler.

    `None`/empty inputs at any stage degrade to `[]` — never raises,
    never a missing key (mirrors `equity_curve`'s own contract; the
    caller also wraps this in its own best-effort guard).
    """
    if not price_history:
        return []
    fill_specs = _benchmark_symbol_fills(rows)
    if not fill_specs:
        return []

    candidate_series: dict[str, list[tuple[int, float]]] = {
        sym: sorted(series, key=lambda p: p[0])
        for sym, series in price_history.items()
        if sym in fill_specs and series
    }
    if not candidate_series:
        return []

    tick_points = _normalize_pnl_history_points(pnl_history)
    if not tick_points:
        return []
    tick_grid = sorted({idx for idx, _ in tick_points})

    # Same first/last-price exclusion `_build_benchmark_return_series()`
    # applies internally — recomputed here (cheap) so `C` can never
    # drift from what the return math actually averaged over.
    included_symbols = [
        sym for sym, series in candidate_series.items()
        if series[0][1] and series[0][1] > 0
        and series[-1][1] and series[-1][1] > 0
    ]
    if not included_symbols:
        return []

    composite = _build_benchmark_return_series(candidate_series, tick_grid)
    if not composite:
        return []

    capital = sum(fill_specs[sym]["notional"] for sym in included_symbols)
    scaled: list[tuple[int, float]] = [(t, r * capital) for t, r in composite]
    return _downsample_pnl_history(scaled, max_points=_EQUITY_CURVE_MAX_POINTS)


async def compute_session_summary(
    *,
    mode: str,
    session_started_at: Optional[datetime],
    tick_index: int = 0,
    positions_rows: Optional[list[dict]] = None,
    regime: Optional[str] = None,
    total_fees: Optional[float] = None,
    pnl_history: Optional[Sequence[PnlHistorySample]] = None,
    price_history: Optional[dict[str, Sequence[tuple[int, float]]]] = None,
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
        missing key. Sprint 29 — this SAME input also feeds
        `equity_curve` (via `_downsample_pnl_history()`); `None`/empty
        → `equity_curve: []`, never a missing key either. Sprint 30 —
        also the tick grid `benchmark_curve` is evaluated on (via
        `_normalize_pnl_history_points()`).
    price_history:
        Sprint 30 — caller's own `{symbol: [(tick_index, price), ...]}`
        price data, already captured for its own charting (see
        `SimDriver._sd_benchmark_price_series()` / `ReplayDriver.
        _rd_benchmark_price_series()`). Feeds the `benchmark_curve` key
        (buy-and-hold composite of the symbols genuinely traded this
        run — see `_compute_benchmark_curve()`). `None` (the default)
        → `benchmark_curve: []`, never a missing key.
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

    # Sprint 30 — fetched ONCE here, shared by `_gross_pnl_from_fill_
    # rows()` (via its own additive `rows=` kwarg) and the benchmark's
    # symbol-involvement determination below, rather than two
    # independent DB round-trips for the identical filter.
    fill_rows = await _fetch_filled_algo_orders(
        mode=mode, session_started_at=session_started_at,
    )

    # Always computed — both modes need `win_count`/`loss_count`/
    # `scratch_count` from here now; replay additionally needs
    # `total_pnl`/`non_flat` from it (sim's own come from the live
    # positions book instead). See Sprint 28's top-of-file docstring.
    fill_result = await _gross_pnl_from_fill_rows(
        mode=mode, session_started_at=session_started_at, rows=fill_rows,
    )

    if positions_rows is not None:
        total_pnl, hung = _gross_pnl_from_positions(positions_rows)
    else:
        total_pnl, hung = fill_result.total_pnl, fill_result.non_flat

    max_drawdown = _compute_max_drawdown(pnl_history)
    equity_curve = _downsample_pnl_history(pnl_history)

    try:
        benchmark_curve = _compute_benchmark_curve(
            fill_rows, price_history, pnl_history,
        )
    except Exception as e:
        logger.warning(f"[MODE-SESSION-SUMMARY] benchmark curve computation failed: {e}")
        benchmark_curve = []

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
        "equity_curve":        equity_curve,
        "benchmark_curve":     benchmark_curve,
    }
    if extra:
        summary.update(extra)
    return summary
