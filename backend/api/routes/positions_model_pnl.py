"""Per-row model Day P&L helpers split out of positions.py (pure no-behaviour extraction; positions re-exports every name). Functions that call a name tests patch on positions (_model_resolve_option_s_base_map, _model_price_one_option_candidate, _enrich_model_day_pnl) stay in positions.py."""

from backend.api.helpers.snapshot_sql import price_row_sql
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.routes.positions")


# ---------------------------------------------------------------------------
# Per-row model Day P&L (2026-12-01 redesign)
# ---------------------------------------------------------------------------
#
# Replaces the old portfolio-wide `PositionsResponse.theoretical_daily_loss`
# aggregate (see that field's own schema comment). The old value lived in
# `agent_engine._LIVE_THEO_DAILY_LOSS_CACHE`, a process-memory cache
# populated only once per LIVE background tick — restart-fragile, and
# structurally `None` for the whole closed overnight/weekend window (no
# live tick is possible with no broker connection). Every function below
# is fresh-per-request, DB/pure-math only, exactly like
# `_enrich_position_greeks` right above it and like the derivatives Payoff
# chart's own theoretical reprice (`options.py`, which never uses a
# live-tick-only cache either).
#
# `agent_engine.py`'s `_LIVE_THEO_DAILY_LOSS_CACHE` /
# `_publish_live_theo_daily_loss()` / `get_live_theoretical_daily_loss()`
# and ALL of `grammar.py`'s `_portfolio_theoretical_loss_daily()` /
# `_underlying_theo_legs_since_baseline_and_entry()` / the `alert_state[
# 'underlying_theo_baseline']` σ-calibration cache remain the SEPARATE,
# already-shipped `loss-positions-total` loss-GUARD feature — untouched by
# this change, and not read by anything below EXCEPT the two pure,
# side-effect-free functions explicitly named as reused in each helper's
# own docstring (`agent_engine._capture_opt_leg_baseline`,
# `agent_engine._theo_baseline_reconciles`, `grammar._theo_reprice_fut_leg`,
# `grammar._theo_reprice_opt_leg`) — calibrating/repricing fresh from THIS
# module's own durable inputs, never reading or writing that guard's
# process-memory `alert_state`.


async def _model_prior_trading_day(ref_ist) -> "object":
    """Floor-walk to the most recent REAL trading day strictly BEFORE
    `ref_ist`'s own trading session — i.e. "the close before ref", never
    `ref_ist`'s own session even when that session is itself a trading
    day still in progress.

    `ref_ist` is NOT always wall-clock "now" — see `_enrich_model_
    day_pnl`'s own `anchor_ts` parameter. On the closed-hours snapshot
    path, `ref_ist` is the DISPLAYED batch's own `captured_at` (e.g.
    Friday ~15:30 when a Saturday request is serving Friday's frozen
    snapshot), so this resolves to the close BEFORE Friday (Thursday),
    matching `ltp_base` (`row.prev_close`, itself Friday-session's own
    baseline = Thursday's close) — never wall-clock "today" (which on a
    weekend would wrongly resolve to Friday itself, one session too
    late, miscalibrating σ against the WRONG baseline spot).

    Deliberately NOT a reuse of `routes/brokers.py:_last_completed_
    trading_session_date()` — that helper starts its floor-walk from
    `session_date_of(ref_ist)` itself (ref's own session date) and only
    steps backward when that date ISN'T a trading day, so during a live
    session it would return ref's OWN day, not the day before. This
    helper always steps back one day first, matching its own "the close
    before ref" need.

    Used ONLY to anchor `baseline_ts` for the per-leg σ-calibration below
    — i.e. to compute a reasonable days-to-expiry at "baseline capture
    time". Precision to the exact settlement minute is NOT required: a
    few hours' error in time-to-expiry changes an implied-vol calibration
    by an immaterial amount for any realistic expiry, and
    `agent_engine._theo_baseline_reconciles` (the SAME reconciliation
    guard the separate loss-guard feature already relies on) is the real
    safety net against a calibration that drifts too far — see this
    module's own `_model_price_option_leg` docstring.

    `is_trading_day()` is called WITHOUT `exchange=`/`now=`, so this never
    triggers a live broker probe — same convention `_last_completed_
    trading_session_date()` documents for its own identical call."""
    from datetime import timedelta
    import asyncio as _asyncio
    from backend.brokers.broker_apis import fetch_holidays
    from backend.shared.helpers.date_time_utils import is_trading_day
    from backend.api.algo.expiry_freeze import session_date_of

    try:
        holidays = await _asyncio.to_thread(fetch_holidays, "NSE")
    except Exception:
        holidays = set()
    floor_date = session_date_of(ref_ist) - timedelta(days=1)
    for _ in range(10):
        if is_trading_day(floor_date, holidays):
            break
        floor_date -= timedelta(days=1)
    return floor_date


def _model_classify_rows(rows: list) -> tuple[list[int], dict, set]:
    """Pure Pass-1 classification over *rows* for the model-Day-P&L
    enrichment below — extracted to its own function to keep
    `_enrich_model_day_pnl` under the radon complexity gate, and so
    it's independently testable with no DB/IO.

    Returns `(fut_idx, opt_candidates, anchor_pairs_needed)`:
      - `fut_idx`: row indices parsing as a non-flat futures leg.
      - `opt_candidates`: `{row_idx: (parsed, anchor_exchange, anchor_symbol)}`
        for every non-flat option leg whose underlying-anchor contract
        resolved (`option_underlying_quote_key` — the SAME anchor contract
        `_enrich_position_greeks` already resolves S_now against, so this
        function's S_base and that function's S_now can never disagree on
        WHICH contract they're pricing).
      - `anchor_pairs_needed`: the de-duplicated `(exchange, symbol)` set
        every option candidate needs a baseline close resolved for.

    Non-flat check reuses `grammar._theo_leg_is_non_flat` (the exact
    definition the SEPARATE loss-guard feature already uses for the same
    concept) rather than a bare `quantity == 0` comparison, even though
    `PositionRow.quantity` is a typed `int` with no NaN risk at this layer
    — per the operator's explicit "reuse that helper, don't reinvent it"
    instruction for this redesign."""
    from backend.api.algo.derivatives import parse_tradingsymbol, option_underlying_quote_key
    from backend.api.algo.grammar import _theo_leg_is_non_flat

    fut_idx: list[int] = []
    opt_candidates: dict[int, tuple[dict, str, str]] = {}
    anchor_pairs_needed: set[tuple[str, str]] = set()
    for i, r in enumerate(rows):
        if not _theo_leg_is_non_flat({"quantity": r.quantity}):
            continue
        p = parse_tradingsymbol(r.tradingsymbol)
        if not p:
            continue
        kind = p.get("kind")
        if kind == "fut":
            fut_idx.append(i)
            continue
        if kind != "opt":
            continue
        u_key = option_underlying_quote_key(r.tradingsymbol)
        if not u_key or ":" not in u_key:
            continue
        anchor_exch, anchor_sym = u_key.split(":", 1)
        anchor_exch = anchor_exch.upper()
        p = {**p, "symbol": r.tradingsymbol, "exchange": r.exchange}  # #84: its close
        opt_candidates[i] = (p, anchor_exch, anchor_sym)
        anchor_pairs_needed.add((anchor_exch, anchor_sym))
    return fut_idx, opt_candidates, anchor_pairs_needed


def _model_flatten_entry_rows(raw: dict) -> dict:
    """Flatten `entry_baseline.fetch_entry_baseline_rows()`'s
    `{(account, symbol, session_date): [row, ...]}` (each list already
    sorted most-recent-`filled_at`-first) into the
    `{(account, symbol, side): row}` shape `_model_resolve_leg_baseline_
    inputs()` reads — one row PER SIDE, the most recent of that side
    (both a BUY-side and a SELL-side entry can legitimately coexist for
    the same symbol on the same day — e.g. bought, sold, bought again —
    and the caller picks by the position's OWN current side). A row with
    no resolved `underlying_price` is skipped here — Consumer 1 can
    never calibrate σ against a `None` spot, even though that same row
    is perfectly usable by the payoff-clip consumer's order overlay."""
    out: dict = {}
    for (account, symbol, _session), rows in raw.items():
        for row in rows:
            if row.get("underlying_price") is None:
                continue
            key = (account, symbol, row.get("side"))
            if key not in out:
                out[key] = {**row, "_fills": [row]}
            else:
                out[key]["_fills"].append(row)
    return out


def _model_avg_entry(entry: dict, open_qty: int) -> "tuple[float, float, object] | None":
    """`(underlying_price, fill_price, filled_at)` for the lots acquired
    TODAY that are still open. Several fills at different prices are
    averaged by quantity: a closing fill retires the OLDEST lots first, so
    the still-open *open_qty* are the NEWEST same-side fills — walk them
    newest-first until *open_qty* is covered (the last fill partially) and
    take the quantity-weighted average of their fill price and of the
    underlying price at the time. When the captured fills carry no usable
    quantity, or total less than *open_qty* (a unit mismatch or a missed
    capture), every same-side fill is averaged instead — never the single
    latest fill alone. `None` when a needed price is missing."""
    fills = entry.get("_fills") or [entry]
    need = abs(int(open_qty or 0))
    picked: list = []
    covered = 0
    for f in fills:
        q = int(f.get("quantity") or 0)
        fp, up = f.get("fill_price"), f.get("underlying_price")
        if fp is None or up is None or fp <= 0 or up <= 0:
            continue
        take = q if q > 0 else 1
        if need and q > 0:
            take = min(q, need - covered)
        if take <= 0:
            break
        picked.append((take, float(fp), float(up)))
        covered += take
        if need and covered >= need:
            break
    if not picked:
        return None
    tot = sum(t for t, _p, _u in picked)
    return (sum(t * u for t, _p, u in picked) / tot,
            sum(t * p for t, p, _u in picked) / tot,
            entry.get("filled_at"))


async def _model_resolve_entry_map(rows: list, opt_candidates: dict, ref) -> dict:
    """Batch-fetch the same-session entry-baseline tier for every option
    candidate that FAILS the prior-session `daily_book` settlement-
    baseline gate (`_model_leg_has_resolved_baseline`) — i.e. a leg
    opened/added-to THIS trading session, which has nothing in
    `daily_book` to calibrate against yet. Scoped to *ref*'s own trading
    SESSION (`expiry_freeze.session_date_of(ref)`, never wall-clock
    `date.today()`) so the closed-hours snapshot path (serving e.g.
    Friday's frozen batch on a Saturday request) looks up Friday's own
    session, not Saturday's empty one. Returns `{}` (never raises) when
    nothing needs this tier or the fetch fails."""
    needs_entry = [i for i in opt_candidates if _model_option_portions(rows[i])[1] != 0]
    if not needs_entry:
        return {}
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.api.algo.entry_baseline import fetch_entry_baseline_rows
    from backend.api.database import async_session

    session_date = session_date_of(ref)
    keys = {
        (str(rows[i].account or ""), rows[i].tradingsymbol, session_date)
        for i in needs_entry
    }
    try:
        async with async_session() as session:
            raw = await fetch_entry_baseline_rows(session, keys)
    except Exception as exc:
        logger.warning(f"[MODEL-DAY-PNL] entry-baseline fetch failed: {exc}")
        return {}
    return _model_flatten_entry_rows(raw)


def _model_actual_day_pnl(r) -> "float | None":
    """The row's own ACTUAL Day P&L — the baseline-diff SSOT
    (`pnl_math.baseline_diff_day_pnl_with_fallback`: `realised + unrealised`
    (or the `pnl` fallback) minus `prev_settlement_pnl`), identical to the
    frontend `nav.js:baseDayPnlForPosition`. Correct for every lifecycle
    (opened today, partial close, full close, close+reopen, add-to, flip)
    because it is a difference of two point-in-time totals.

    `None` (never a guess) for a `baseline_stale` row: its Day P&L is a
    snapshot-writer-gap substitute, not a real day figure, so nothing
    model-derived may be built on it (2026-12-16 Model P&L lifecycle audit).
    """
    if r.baseline_stale:
        return None
    from backend.api.algo.pnl_math import baseline_diff_day_pnl_with_fallback
    return baseline_diff_day_pnl_with_fallback(
        r.realised, r.unrealised, r.pnl, r.prev_settlement_pnl or 0.0,
    )


def _model_price_futures_leg(r) -> "float | None":
    """One futures leg's model Day P&L. A future has no implied-vol
    component, so its model Day P&L IS its actual Day P&L — the
    baseline-diff SSOT (`_model_actual_day_pnl`), for every lifecycle.

    2026-12-16 fix: this used to be `qty x (last_price - prev_close)` of
    the CURRENT quantity only. That drops the realised part of a partial
    close, prices today's added lots against yesterday's close, and gets
    the SIGN wrong on a flip (live: a long-100 future flipped short-100
    showed model +2.97L against an actual -1.96L). A position opened today
    (no `prev_settlement_pnl`, not stale) is now covered too — its base is
    0, not "unavailable".

    Returns `None` (never 0) only for a `baseline_stale` row."""
    return _model_actual_day_pnl(r)


def _model_price_futures_leg_now(r) -> "float | None":
    """The raw per-unit `model_price` for ONE futures leg — `last_price`
    itself. See `PositionRow.model_price`'s own docstring: a future has
    no implied-vol component, so its "model" price IS its live traded
    price, with no separate Black-Scholes/Black-76 formula to apply.

    Deliberately NOT gated by `_model_leg_has_resolved_baseline(r)` —
    that gate exists purely for `model_day_pnl`'s DIFF against
    `prev_close`, which this raw current-price field has no need of at
    all. Available strictly MORE often than `model_day_pnl` as a direct
    consequence: a futures leg opened THIS session (no genuine prior-
    session baseline yet) still gets a valid `model_price` the instant
    `last_price` itself resolves to a real positive number.

    Returns `None` (never 0) when `last_price` isn't yet resolved."""
    try:
        last_price = float(r.last_price or 0.0)
    except (TypeError, ValueError):
        return None
    return last_price if last_price > 0 else None


def _model_leg_has_resolved_baseline(r) -> bool:
    """True when *r* has a GENUINE prior-session `daily_book` baseline —
    `prev_settlement_pnl is not None` (the same "has a real baseline"
    signal `_fetch_snapshot_close_map`/`_fetch_baseline_pnl_map` already
    produce for the EXISTING Day P&L) AND `not baseline_stale` (a
    snapshot-writer gap, per `PositionRow.baseline_stale`'s own
    docstring, is NOT a confirmed "no prior session" answer — it's a
    degradation, and must be treated the same as unavailable, not as a
    genuine new-position signal).

    Without this gate, a position OPENED TODAY would still carry a
    non-zero `prev_close` (the broker's own stale `close_price`, left
    untouched by `_override_stale_close_from_snapshot` when no
    `daily_book` row matches — see that function's own "do NOT clobber
    broker-supplied values" comment), and this feature would silently
    price it against a close that predates the position's own entry —
    exactly the "yesterday's close includes a move the book never held"
    bug the existing Day P&L formula already avoids via `prev_settlement_
    pnl`/`base_pnl=0` for a genuinely new position. This function makes
    this feature apply the IDENTICAL "has a real baseline" test."""
    return r.prev_settlement_pnl is not None and not r.baseline_stale


def _model_sibling_anchor_closes(rows: list, anchor_pairs_needed: set) -> dict:
    """Tier (a) of S_base resolution: the underlying's own anchor contract
    IS held as a sibling row in THIS SAME batch (e.g. a GOLD future held
    alongside GOLD options, or an equity holding alongside its own NFO
    option) — use THAT row's own already-correctly-anchored `prev_close`
    directly. Zero DB cost; checked before the DB-fallback tier below.

    Matched on `(exchange, tradingsymbol)` — the identical pair shape
    `_model_classify_rows` resolves for `anchor_pairs_needed` — never a
    bare symbol, so a cross-exchange symbol collision can't substitute
    the wrong instrument's close."""
    from backend.api.algo.grammar import _theo_leg_is_non_flat
    out: dict = {}
    if not anchor_pairs_needed:
        return out
    for r in rows:
        if not _theo_leg_is_non_flat({"quantity": r.quantity}):
            continue
        key = (str(r.exchange or "").upper(), r.tradingsymbol)
        if key not in anchor_pairs_needed or key in out:
            continue
        try:
            pc = float(r.prev_close or 0.0)
        except (TypeError, ValueError):
            continue
        if pc > 0:
            out[key] = pc
    return out


async def _model_fetch_unheld_anchor_baseline(pairs: set, cutoff, prior_trading_day) -> dict:
    """Tier (b)+(c) of S_base resolution, for anchor pairs with NO sibling
    row in the current batch (the underlying isn't itself held right now).
    Batched (one or two round trips total, never per-row) — same pattern
    as `_fetch_baseline_pnl_map`/`_fetch_snapshot_close_map` above.

    Deliberately NOT a reuse of `options.py:_close_from_db()` — that
    helper's tier 1 (`kind='holdings'`) is an unbounded "most recent known
    value" lookup with no session-boundary gate, so for an underlying that
    IS actively traded today (just not by this same account/batch) it
    could return TODAY's in-progress price as the "baseline", corrupting
    a model BASELINE which must be strictly the PRIOR session's
    close. Its tier 2 also filters to `exchange IN ('NSE', 'BSE')` only,
    so an MCX futures anchor could never resolve at all. Both tiers here
    are SESSION-BOUNDARY gated instead:
      (b) `daily_book`, `kind IN ('positions', 'holdings')`,
          `captured_at < cutoff` (the same settlement cutoff
          `_override_stale_close_from_snapshot` uses), narrowed to the
          row whose OWN session (`expiry_freeze.session_date_of
          (captured_at)`) is EXACTLY `prior_trading_day` (fixed
          2026-12-03, same defect class as tier (c) below — see that
          fix's own docstring) — covers an underlying that WAS held/
          snapshotted by some other account before the prior session's
          close.
      (c) `ohlcv_daily` close, `date == prior_trading_day` (EXACT match,
          fixed 2026-12-03 — see below) — covers a pure index (e.g.
          "NIFTY 50") or any anchor never held as a position/holding at
          all. Confirmed live coverage on dev for NIFTY 50 / NIFTY BANK /
          MCX bimonthly future contracts (GOLD/SILVER-cycle) at build
          time.

    *prior_trading_day* is the caller's own already-resolved
    `_model_prior_trading_day(ref)` result — the IDENTICAL "close before
    this session" day the σ-calibration `baseline_ts` anchor (built in
    `_enrich_model_day_pnl`) is derived from, reused here rather than a
    second, independently-reimplemented "prior day" rule.

    Fixed 2026-12-03 (confirmed live prod defect): tier (c) previously
    used `date < session_date` — "the MOST RECENT ohlcv_daily row before
    today", not "the row dated EXACTLY the real prior trading day".
    `ohlcv_daily` is populated only opportunistically, whenever a chart
    happens to be fetched for that symbol — never on a fixed daily
    schedule — so for an anchor with a gap in its chart-fetch history,
    `<` could silently pick a close from days (confirmed: one full day)
    before the real prior session, corrupting σ-calibration against a
    stale spot and materially distorting `model_price`/`model_day_pnl`
    for every option leg anchored to that contract. A row whose own
    `date` doesn't exactly equal `prior_trading_day` is now rejected —
    enforced BOTH in the SQL `WHERE` and again in Python against the
    returned `date` column, so a test (or a future loosening of the
    `WHERE` clause) can't silently reopen this gap. A miss on the exact
    date now means `None` for that one anchor (see caller) — the correct
    "unavailable, not stale" answer per this module's missing-vs-zero
    convention — never a silent substitute.

    Keyed by `(exchange, symbol)` throughout — never a bare symbol — same
    collision-avoidance reasoning as `_model_sibling_anchor_closes`.
    Returns {} (never raises) on any DB error so a baseline-resolution
    problem degrades to "skip these underlyings", never a 500 for the
    whole positions response.

    Fixed 2026-12-03 (tier b, twin of the tier (c) fix above): tier (b)
    previously accepted the single most-recent `daily_book` row with
    `captured_at < cutoff` with no check that row's OWN session actually
    IS `prior_trading_day` — an anchor whose most recent cross-account
    snapshot was a week old would have been served as "yesterday's
    close". `expiry_freeze.session_date_of(captured_at)` (the SAME
    helper `_model_prior_trading_day`/`_model_session_boundary_cutoff`
    already use for this exact "which trading session" question — never
    a second, independently-reimplemented rule) is now compared against
    `prior_trading_day`; a mismatch means `None` for that one anchor,
    same missing-vs-zero convention as tier (c)."""
    if not pairs:
        return {}
    from sqlalchemy import text as _sql_text
    from datetime import datetime as _dt, time as _time, timedelta as _timedelta
    from backend.api.database import async_session
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE as _ist_tz

    out: dict = {}
    exchs = [p[0] for p in pairs]
    syms = [p[1] for p in pairs]
    # The exact [lo, hi) window of prior_trading_day's own trading
    # session — `session_date_of(x) == prior_trading_day` holds exactly
    # when `lo <= x < hi` (same 08:00 IST session-boundary construction
    # `_model_session_boundary_cutoff` already uses). Pushed into the
    # SQL `WHERE`, not just the Python post-filter below: without this,
    # `DISTINCT ON ... ORDER BY captured_at DESC` picks the single
    # LATEST pre-cutoff row for a pair, and a row captured in a LATER
    # (but still pre-cutoff) session — e.g. a weekend re-enable refresh,
    # or an MCX row captured on an NSE holiday — would shadow a genuinely
    # valid row from `prior_trading_day`'s own session further back in
    # time, incorrectly yielding `None` for an anchor the old code
    # (and `ltp_base`'s own baseline) correctly resolved.
    from backend.shared.helpers.market_times import SESSION_RESET as _RESET  # GAP-82
    lo = _dt.combine(prior_trading_day, _RESET, tzinfo=_ist_tz)
    hi = lo + _timedelta(days=1)
    try:
        async with async_session() as session:
            result = await session.execute(_sql_text(f"""
                SELECT DISTINCT ON (exchange, symbol) exchange, symbol, ltp, captured_at
                FROM daily_book
                WHERE kind IN ('positions', 'holdings')
                  AND ltp IS NOT NULL AND ltp > 0 AND {price_row_sql()}
                  AND captured_at >= :lo AND captured_at < :hi
                  AND captured_at < :cutoff
                  AND (UPPER(exchange), symbol) IN (
                      SELECT e, s FROM UNNEST(CAST(:exchs AS text[]), CAST(:syms AS text[])) AS t(e, s)
                  )
                ORDER BY exchange, symbol, captured_at DESC
            """).bindparams(cutoff=cutoff, lo=lo, hi=hi), {"exchs": exchs, "syms": syms})
            for exch, sym, ltp, captured_at_val in result.all():
                # Belt-and-suspenders, mirroring tier (c): re-check in
                # Python even though the SQL window above already
                # enforces it against a real DB — see this function's
                # own docstring for the staleness bug this closes.
                if session_date_of(captured_at_val) != prior_trading_day:
                    continue
                if ltp is not None and float(ltp) > 0:
                    out[(str(exch).upper(), str(sym))] = float(ltp)
    except Exception as exc:
        logger.warning(f"[MODEL-DAY-PNL] daily_book baseline-close query failed: {exc}")

    missing = pairs - out.keys()
    if not missing:
        return out
    exchs2 = [p[0] for p in missing]
    syms2 = [p[1] for p in missing]
    try:
        async with async_session() as session:
            result2 = await session.execute(_sql_text("""
                SELECT DISTINCT ON (exchange, symbol) exchange, symbol, close, date
                FROM ohlcv_daily
                WHERE date = :prior_trading_day
                  AND (UPPER(exchange), symbol) IN (
                      SELECT e, s FROM UNNEST(CAST(:exchs AS text[]), CAST(:syms AS text[])) AS t(e, s)
                  )
                ORDER BY exchange, symbol, date DESC
            """).bindparams(prior_trading_day=prior_trading_day), {"exchs": exchs2, "syms": syms2})
            for exch, sym, close, row_date in result2.all():
                # Belt-and-suspenders: reject any row whose own date isn't
                # EXACTLY prior_trading_day, even though the WHERE clause
                # above already enforces this against a real DB — see this
                # function's own docstring for the staleness bug this
                # double-enforcement closes.
                if row_date != prior_trading_day:
                    continue
                if close is not None and float(close) > 0:
                    out[(str(exch).upper(), str(sym))] = float(close)
    except Exception as exc:
        logger.warning(f"[MODEL-DAY-PNL] ohlcv_daily baseline-close query failed: {exc}")
    return out


def _model_reprice_clock(p: dict, is_mcx: bool, now):
    """`now` capped at the close of the leg's own contract on *now*'s session (#84).

    The leg's market price stops at that close, so the model is re-priced at the
    same moment: an NSE leg served in an MCX evening, or beside a 23:45 MCX
    snapshot row, must not carry hours of extra time decay. *p* carries the row's
    `symbol` and `exchange` (`_model_classify_rows`); an expiring contract stops
    at its own close (`fo_contract.contract_close_hm`)."""
    from datetime import datetime as _dt, time as _time
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.api.algo.grammar import _real_expiry_date_for_symbol
    from backend.api.helpers.fo_contract import contract_close_hm
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE, close_time_for_exchange

    symbol = str(p.get("symbol") or "")
    exchange = str(p.get("exchange") or ("MCX" if is_mcx else "NFO")).upper()
    local = now.astimezone(INDIAN_TIMEZONE)
    day = session_date_of(local)
    expiry = (_real_expiry_date_for_symbol(symbol) if symbol else None) or p.get("expiry")
    hm = (contract_close_hm(exchange, day, symbol) if expiry == day
          else close_time_for_exchange(exchange, day))
    if hm is None:
        return now
    return min(local, _dt.combine(day, _time(*hm), tzinfo=INDIAN_TIMEZONE))


def _model_price_option_leg(p: dict, S_base: float, ltp_base: float, qty: int,
                           is_mcx: bool, baseline_ts, S_now: float, now) -> "tuple[float | None, float | None]":
    """One option leg's model price + model Day P&L — calibrate σ at
    baseline, reprice "now", diff. REUSES the SEPARATE loss-guard
    feature's own pure calibration function VERBATIM, `agent_engine.
    _capture_opt_leg_baseline(p, S_base, ltp_base, qty, is_mcx,
    baseline_ts)`: same implied-vol bisection, same `agent_engine._theo_
    baseline_reconciles` sanity check (returns `None` on a non-
    reconciling calibration — e.g. an expiry-day/near-zero-time-value
    contract — exactly the guard the separate feature relies on), same
    returned baseline-dict shape. NO new Black-Scholes/Black-76 math is
    written here or anywhere in this redesign, and `grammar.py` itself is
    left COMPLETELY UNTOUCHED (2026-12-02 `model_price` addition) — this
    function calls the real-money `loss-positions-total` guard's own
    `grammar._theo_reprice_opt_leg` exactly as before.

    This function differs from that feature ONLY in what it feeds that
    calibration: durable `ltp_base`/`S_base` (this leg's own prior-session
    settlement close + its underlying's own prior-session close) and an
    approximate `baseline_ts` (see `_model_prior_trading_day`), instead of
    a live-tick-captured value frozen once in process memory. Reading
    `agent_engine._capture_opt_leg_baseline` does NOT read or mutate that
    module's `alert_state`/`_LIVE_THEO_DAILY_LOSS_CACHE` — it's a pure
    function of its explicit arguments.

    Returns `(model_price_now, model_day_pnl_delta)` — both `None`
    together on any calibration or reprice failure (an option leg's raw
    price has no existence apart from a resolved baseline; see
    `PositionRow.model_price`'s own docstring). `model_day_pnl_delta` is
    computed via `grammar._theo_reprice_opt_leg` VERBATIM (frozen σ,
    current spot, current time-to-expiry) — unchanged from before this
    field was added. `model_price_now` is extracted from the SAME
    calibrated baseline `b` with ZERO new math and ZERO changes to
    `grammar.py`: `_theo_reprice_opt_leg`'s own formula is `qty ×
    (price_now − ltp_base)`, so calling it again with `qty=1` and
    `ltp_base=0.0` collapses that formula to exactly `price_now`
    (`1 × (price_now − 0.0) == price_now` in IEEE arithmetic) — reusing
    the identical σ/spot/time-to-expiry inputs the delta call just used,
    so the two values can never disagree about whether this leg priced."""
    from backend.api.algo.agent_engine import _capture_opt_leg_baseline
    from backend.api.algo.grammar import _theo_reprice_opt_leg

    b = _capture_opt_leg_baseline(p, S_base, ltp_base, qty, is_mcx, baseline_ts)
    if b is None:
        return None, None
    now = _model_reprice_clock(p, is_mcx, now)
    delta = _theo_reprice_opt_leg(b, S_now, now)
    if delta is None:
        return None, None
    price_now = _theo_reprice_opt_leg({**b, "qty": 1, "ltp_base": 0.0}, S_now, now)
    return price_now, delta


def _model_session_boundary_cutoff(ref):
    """The 08:00 IST start of *ref*'s own trading SESSION — i.e. the
    exact boundary `_override_stale_close_from_snapshot`'s baseline
    queries anchor to, but parameterised by an arbitrary reference point
    instead of wall-clock now.

    Deliberately NOT a call to `exchange_clock.settlement_cutoff_for()`
    — that helper reads the wall clock internally (`_now_ist()`) with no
    `ref=`/override parameter, so it cannot be anchored to a frozen
    closed-hours snapshot's own `captured_at`. This inline equivalent
    (both NON-MCX and MCX default rows share the same 08:00 IST open per
    that helper's own docstring) is a deliberate simplification: it does
    not read a possible DB operator-override of the gate's open_time,
    acceptable because this cutoff only bounds a BASELINE lookup for a
    σ-calibration approximation, protected by `agent_engine._theo_
    baseline_reconciles`."""
    from backend.shared.helpers.session_anchor import session_anchor
    return session_anchor(ref)


def _model_option_portions(r) -> "tuple[int, int]":
    """Split an option row's CURRENT signed quantity into `(carried,
    today)` — the part still held from the prior session (priced against
    its `daily_book` settlement baseline) and the part acquired today
    (priced against its real same-session fill). `carried + today ==
    quantity` always.

    The portions are defined by the CURRENT sign, so every lifecycle falls
    out without a special case: unchanged overnight (all carried), opened
    today (all today), partial close (carried shrinks to what remains),
    add-to (carried + today), close-then-reopen (carried 0, today = the new
    qty) and a flip (overnight sign opposite the current sign, so carried
    0 and the whole remainder is today's).

    `carried` is non-zero only when the leg has a GENUINE prior-session
    baseline (`_model_leg_has_resolved_baseline`). A row with no day trades
    and `overnight_quantity == 0` (a broker row that ships 0; older snapshots omit
    the field) is read as a pure carry, never as "opened today"."""
    qty = int(r.quantity or 0)
    if qty == 0:
        return 0, 0
    carried = 0
    if _model_leg_has_resolved_baseline(r):
        oq = int(r.overnight_quantity or 0)
        if oq == 0 and not (r.day_buy_quantity or r.day_sell_quantity):
            oq = qty
        if oq * qty > 0:
            # Today's closing-direction fills consume the OVERNIGHT lots
            # first (a close of a carried position retires the carried
            # lots), so what is still carried is |oq| minus those fills,
            # capped at the open size. A close followed by a reopen on the
            # same side (oq 100, sold 100, bought 40 -> qty 40) therefore
            # leaves carried 0 and the 40 are today's lots.
            closing = int(r.day_sell_quantity or 0) if oq > 0 else int(r.day_buy_quantity or 0)
            still = max(0, abs(oq) - closing)
            carried = (1 if qty > 0 else -1) * min(still, abs(qty))
    return carried, qty - carried


def _model_resolve_leg_baseline_inputs(
    r, anchor_exch: str, anchor_sym: str, S_base_map: dict, baseline_ts, entry_map: "dict | None",
    portion: str = "carried",
) -> "tuple[float, float, object] | None":
    """`(S_base, ltp_base, baseline_ts)` for ONE portion of an option leg.

    `portion="carried"` — the prior-session `daily_book` settlement tier
    (`S_base` = the anchor's prior close, `ltp_base` = the row's own
    `prev_close`). `portion="today"` — the SAME-SESSION entry-baseline tier
    (`entry_baseline.py`, a real fill captured earlier today), keyed
    `(account, tradingsymbol, side)` with `side` the sign of the TODAY
    portion (see `fetch_entry_baseline_rows()`'s docstring). `None` when the
    portion's baseline can't be resolved."""
    if portion == "carried":
        S_base = S_base_map.get((anchor_exch, anchor_sym))
        if S_base is None or S_base <= 0:
            return None
        try:
            ltp_base = float(r.prev_close or 0.0)
        except (TypeError, ValueError):
            return None
        if ltp_base <= 0:
            return None
        return S_base, ltp_base, baseline_ts

    if not entry_map:
        return None
    _c, today_qty = _model_option_portions(r)
    side = "BUY" if today_qty > 0 else "SELL"
    entry = entry_map.get((str(r.account or ""), r.tradingsymbol, side))
    if entry is None:
        return None
    avg = _model_avg_entry(entry, today_qty)
    if avg is None:
        return None
    S_base, ltp_base, filled_at = avg
    return S_base, ltp_base, filled_at


def _model_stamp_non_option_rows(rows: list, fut_idx: list, opt_candidates: "dict | None" = None, session_date=None) -> None:
    """Stamp `model_day_pnl` (+ `model_day_pnl_basis`) on rows that need no
    option repricing: non-flat futures (`basis="linear"` — no vol term, so
    model == actual by construction), and FLAT (qty 0) F&O rows of either
    kind (`basis="realised"` — a closed leg's realised day P&L is final, so
    it counts toward the model total as itself, labelled as realised rather
    than model-derived). Skips a `baseline_stale` row (None, never a guess).

    Also an option whose real expiry is BEFORE *session_date* (`basis=
    "settled"`): the contract has expired, its price is the settlement and
    there is nothing left to re-price, so the actual Day P&L is final."""
    from backend.api.algo.derivatives import parse_tradingsymbol
    for i, (p, _ae, _as) in (opt_candidates or {}).items():
        if session_date is None or rows[i].model_day_pnl is not None:
            continue
        try:
            from backend.api.algo.grammar import _real_expiry_date_for_symbol
            exp = _real_expiry_date_for_symbol(rows[i].tradingsymbol) or p.get("expiry")
        except Exception:
            exp = p.get("expiry")
        if exp is not None and exp < session_date:
            actual = _model_actual_day_pnl(rows[i])
            if actual is not None:
                rows[i].model_day_pnl = actual
                rows[i].model_day_pnl_basis = "settled"
    for i in fut_idx:
        price_now = _model_price_futures_leg_now(rows[i])
        if price_now is not None:
            rows[i].model_price = price_now
        delta = _model_price_futures_leg(rows[i])
        if delta is not None:
            rows[i].model_day_pnl = delta
            rows[i].model_day_pnl_basis = "linear"
    for r in rows:
        if int(r.quantity or 0) != 0:
            continue
        p = parse_tradingsymbol(r.tradingsymbol)
        if not p or p.get("kind") not in ("fut", "opt"):
            continue
        actual = _model_actual_day_pnl(r)
        if actual is not None:
            r.model_day_pnl = actual
            r.model_day_pnl_basis = "realised"
