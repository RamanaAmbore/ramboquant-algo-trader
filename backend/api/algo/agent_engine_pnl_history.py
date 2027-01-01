"""P&L history, theoretical baselines and live theoretical daily-loss helpers.

Extracted verbatim from agent_engine.py (no behaviour change); the facade
re-exports every name.
"""

from backend.shared.helpers.ramboq_logger import get_logger
from backend.shared.helpers.session_anchor import session_date_of

logger = get_logger("backend.api.algo.agent_engine")  # same logger object as the facade


# Max samples per (section, scope) bucket in alert_state['pnl_history'].
# At a 5-minute background refresh that's 200 × 5 = 1000 minutes of
# history per bucket — well past any rate window we ship. At the 2-second
# simulator tick it's ~400 seconds (6+ minutes), comfortably above the
# default 10-minute rate window for fabricated sim runs.
_PNL_HISTORY_CAP = 200


def _v2_positions_pct_raw(row: dict):
    """Return the percentage figure to record in pnl_history for a
    POSITIONS row (fix #10 wiring): prefer the margin-based
    `day_change_pct_margin` column (see `background._apply_positions_margin_pct`)
    over the notional-based `day_change_percentage` when the row carries
    it, so the `pnl_rate_pct` rate metric — which reads this same
    history bucket — is fixed by the same margin-denominator change as
    the static `day_pct` metric. NaN (margin unavailable for that
    account) resolves to None (skip), never a silent fallback to the
    broken notional figure. Rows without the new column at all (e.g. an
    older in-memory alert_state predating this fix, or `df_margins`
    unavailable this tick) fall back to `day_change_percentage`."""
    import math
    if 'day_change_pct_margin' in row:
        v = row.get('day_change_pct_margin')
        if v is None:
            return None
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return None
        return None if math.isnan(fv) else fv
    return row.get('day_change_percentage')


def _update_pnl_history(alert_state: dict, now, sum_positions, sum_holdings,
                        market_state: dict | None = None) -> None:
    """
    Append the current per-(section, scope) P&L snapshot to
    `alert_state['pnl_history']` so the rate evaluator has something
    to compute ΔP&L/min against.

    The retired check-and-alert engine used to maintain this dict; when
    it was replaced by the v2 grammar engine, the writer was lost.
    The reader (V2Context._rate_window_samples) stayed in place but
    found an empty list and returned None — every rate-metric agent
    silently never fired.

    Key shape matches V2Context's lookup: `(section, scope)` where
    section is 'holdings' / 'positions' and scope is the per-row
    account id (incl. 'TOTAL' for the aggregate row).

    Trimming: each bucket caps at _PNL_HISTORY_CAP entries (oldest
    dropped). Session reset: when `alert_state['session_date']` no
    longer matches the trading-session date of `now` (`session_date_of`:
    the day rolls at SESSION_RESET, not at midnight, so an MCX session keeps
    its history past 00:00), the whole pnl_history is wiped so the previous
    session's tail doesn't leak into this one's rate window.

    Fix #6b — `market_state` (the `nse_open`/`mcx_open` flags from
    `_build_context`, computed by the caller BEFORE calling this
    function) does two things:

      (a) Segment-anchored baseline: `session_start` tracks the moment a
          market segment actually opened today (09:15 NSE / 09:00 MCX),
          not "whenever the background poller first ran" (~08:00 IST —
          the old anchor made the 15-min opening-gap gate expire around
          08:19, a full 40+ minutes before NSE even opens, providing
          ZERO protection against the volatility it exists to suppress).
          Anchored to the LATEST-opening segment that's currently open
          (conservative — keeps the gate live until every relevant
          segment has cleared its own open, not just the first one).
      (b) Don't record P&L history for a segment while it's still
          closed — samples are only appended once at least one market
          segment is actually open, so the very first rate-window
          samples of the day never span the closed→open discontinuity
          (which would itself look like a huge, fake "rate of change").

    `market_state=None` (back-compat / simulator convenience) falls back
    to the old unconditional-append behaviour — sim ticks aren't tied to
    wall-clock market hours, so "is a segment open" isn't a meaningful
    gate there; the simulator's own scenario clock decides what's live.
    """
    today = session_date_of(now) if hasattr(now, 'date') else None
    last_date = alert_state.get('session_date')
    if today and last_date != today:
        alert_state['pnl_history'] = {}
        alert_state['session_date'] = today
        alert_state.pop('session_start', None)
        alert_state.pop('_segment_open_seen', None)

    any_open = False
    if market_state is not None:
        any_open = bool(market_state.get('nse_open') or market_state.get('mcx_open')
                        or market_state.get('nfo_open'))
        seen = alert_state.setdefault('_segment_open_seen', {})
        for seg_key, flag_key in (('equity', 'nse_open'), ('equity', 'nfo_open'),
                                  ('commodity', 'mcx_open')):
            if market_state.get(flag_key) and seg_key not in seen:
                seen[seg_key] = now
        if seen:
            alert_state['session_start'] = max(seen.values())

    if 'session_start' not in alert_state:
        alert_state['session_start'] = now   # cold start / no segment open yet

    if market_state is not None and not any_open:
        return  # fix #6b — nothing open yet; don't record the closed-market noise

    hist_map = alert_state.setdefault('pnl_history', {})

    def _append(section: str, df):
        if df is None or getattr(df, 'empty', True):
            return
        if 'account' not in getattr(df, 'columns', []):
            return
        # Partial-outage guard (2026-09 alerts audit item 5) — when some
        # (not all) accounts failed to fetch this tick, `df`'s TOTAL row
        # silently omits the failed account(s)' contribution. Recording
        # that distorted TOTAL into pnl_history would poison a FUTURE
        # tick's rate-of-change window (once accounts recover, the ROC
        # calc would diff against this tick's understated total as if it
        # were real). Skip ONLY the TOTAL sample this tick — per-account
        # buckets for accounts that DID fetch successfully are unaffected
        # and still get their sample (their own history isn't corrupted
        # by a sibling account's outage).
        skip_total = bool((getattr(df, 'attrs', {}) or {}).get('partial_outage'))
        for _, row in df.iterrows():
            acct = str(row.get('account', '') or '')
            if not acct:
                continue
            if skip_total and acct == 'TOTAL':
                continue
            # Positions track day P&L velocity; holdings track total unrealized.
            if section == 'positions':
                try:
                    pnl = float(row.get('day_change_val', 0) or 0)
                except (TypeError, ValueError):
                    continue
                pct_raw = _v2_positions_pct_raw(row)
            else:
                try:
                    pnl = float(row.get('pnl', 0) or 0)
                except (TypeError, ValueError):
                    continue
                # pnl_pct is optional — holdings always have it. Fall back to
                # None when not present so the field_idx=2 path returns None.
                pct_raw = row.get('pnl_percentage')
            try:
                pct = float(pct_raw) if pct_raw is not None else None
            except (TypeError, ValueError):
                pct = None
            key = (section, acct)
            bucket = hist_map.setdefault(key, [])
            bucket.append((now, pnl, pct))
            if len(bucket) > _PNL_HISTORY_CAP:
                # Drop oldest in chunks of 1 so we stay at cap.
                del bucket[:len(bucket) - _PNL_HISTORY_CAP]

    _append('positions', sum_positions)
    _append('holdings',  sum_holdings)


# ═══════════════════════════════════════════════════════════════════════════
#  Underlying-scoped theoretical-vs-market loss divergence (per-underlying
#  rate-of-change gate)
# ═══════════════════════════════════════════════════════════════════════════
#
# See `grammar.py`'s module-level comment above `_scope_positions_any_
# underlying` for the full design rationale (baseline-reprice formula, why
# σ is calibrated ONCE and frozen rather than every tick). This section is
# the WRITE side: both sibling functions below are called once per tick
# from the SAME call site that already calls `_update_pnl_history` (see
# `run_cycle`), immediately after it, so they can read the `session_date`
# that function just set/reconciled for this tick rather than re-deriving
# the day-rollover boundary themselves.

_UNDERLYING_THEO_BASELINE_KEY = 'underlying_theo_baseline'


def _theo_baseline_reconciles(reprice: float, ltp_base: float) -> bool:
    """σ-calibration sanity check — after calibrating `sigma_base` from
    `ltp_base`, reprice at that σ and compare back to `ltp_base` within a
    tolerance (1% of ltp_base, or ₹0.50, whichever is larger). A
    reconciled reprice means the bisection genuinely bracketed a
    solution; a failed one (bisection hit `DEFAULT_IV`/an edge fallback —
    typically a near-zero-time-value / expiry-day contract) would
    otherwise bake a fake divergence into every later tick for that leg
    until it's closed."""
    tol = max(0.01 * abs(ltp_base), 0.50)
    return abs(reprice - ltp_base) <= tol


def _capture_opt_leg_baseline(parsed: dict, S_base: float, ltp_base: float,
                              qty: int, is_mcx: bool, now, dcv_base: float = 0.0) -> "dict | None":
    """Calibrate σ for ONE option leg and return its baseline entry, or
    None when the time-to-expiry is degenerate or the calibration
    doesn't reconcile (advisor point 2 — the calibration-failure guard).
    Extracted from `_capture_leg_theo_baseline` to keep it under the
    radon complexity gate.

    `dcv_base` is the leg's own `day_change_val` at the same moment the
    rest of the baseline is captured — see `_capture_leg_theo_baseline`'s
    docstring for why this is needed (shared reference point for
    `grammar_tokens.metric_underlying_market_loss._metric_underlying_market_loss`)."""
    from backend.api.algo.derivatives import (
        implied_vol, implied_vol_76, black_scholes, black_76,
        days_to_expiry, DEFAULT_RISK_FREE,
    )
    strike = parsed.get('strike')
    opt_type = parsed.get('opt_type')
    if strike is None or opt_type not in ('CE', 'PE'):
        return None
    # 2026-11-26 fix — was a flat (23, 30)/(15, 30) literal, the exact
    # bug class CLAUDE.md flagged as a known residual at this line.
    # Routes through the market-calendar SSOT so a baseline captured
    # during the winter window isn't miscalibrated ~25 minutes early.
    from backend.api.helpers.fo_contract import contract_close_hm
    close_time = contract_close_hm(  # #140: an expiring index stops at the cash close
        "MCX" if is_mcx else "NFO", parsed['expiry'], parsed.get('root') or "",
    ) or (15, 30)
    try:
        T_base = days_to_expiry(parsed['expiry'], ref=now, close_time=close_time) / 365.0
    except Exception:
        return None
    if T_base <= 0:
        return None  # degenerate at/past expiry — IV undefined, retry next tick
    try:
        if is_mcx:
            sigma_base = implied_vol_76(ltp_base, S_base, strike, T_base, DEFAULT_RISK_FREE, opt_type)
            reprice = black_76(S_base, strike, T_base, DEFAULT_RISK_FREE, sigma_base, opt_type)
        else:
            sigma_base = implied_vol(ltp_base, S_base, strike, T_base, DEFAULT_RISK_FREE, opt_type)
            reprice = black_scholes(S_base, strike, T_base, DEFAULT_RISK_FREE, sigma_base, opt_type)
    except Exception:
        return None
    if not _theo_baseline_reconciles(reprice, ltp_base):
        return None  # calibration failure guard (advisor point 2) — retry next tick
    return {'kind': 'opt', 'ltp_base': ltp_base, 'S_base': S_base,
            'sigma_base': sigma_base, 'K': float(strike), 'opt_type': opt_type,
            'expiry': parsed['expiry'], 'root': parsed.get('root'), 'is_mcx': is_mcx, 'qty': qty,
            'dcv_base': dcv_base}


def _capture_leg_theo_baseline(row: dict, now, spot_prices: dict):
    """Calibrate ONE leg's baseline-reprice entry for `alert_state[
    'underlying_theo_baseline']`, or return None when it can't be
    captured yet THIS tick (missing spot, non-positive LTP, degenerate
    time-to-expiry, or a σ-calibration that doesn't reconcile) — the
    caller simply retries next tick, never baking in a bad baseline.
    `row` is one `ctx.position_rows` entry for an already-confirmed
    non-flat F&O leg.

    Also captures `dcv_base` — the leg's own `day_change_val` at this
    SAME moment — so `grammar_tokens.metric_underlying_market_loss._metric_underlying_market_loss` can later
    measure "change since baseline capture" instead of raw day_change_val
    (which is measured from prev_close, a DIFFERENT reference point than
    this baseline's own ltp_base/S_base/sigma_base — see the module
    comment above `grammar_tokens.scope_positions_any_underlying.
    _scope_positions_any_underlying` for why the two sides of the
    divergence gate must share one reference point)."""
    from backend.api.algo.derivatives import parse_tradingsymbol, is_mcx_underlying
    sym = row.get('tradingsymbol') or ''
    try:
        parsed = parse_tradingsymbol(sym)
    except Exception:
        parsed = None
    if not parsed or not parsed.get('expiry'):
        return None
    underlying = parsed.get('root')
    if not underlying:
        return None
    try:
        S_base = float(spot_prices.get(underlying))
    except (TypeError, ValueError):
        return None
    if S_base <= 0:
        return None
    try:
        ltp_base = float(row.get('last_price') or 0)
        qty = int(row.get('quantity') or 0)
    except (TypeError, ValueError):
        return None
    if ltp_base <= 0 or qty == 0:
        return None
    try:
        dcv_base = float(row.get('day_change_val', 0) or 0)
    except (TypeError, ValueError):
        dcv_base = 0.0
    is_mcx = is_mcx_underlying(underlying)
    kind = parsed.get('kind')
    if kind == 'fut':
        return {'kind': 'fut', 'ltp_base': ltp_base, 'S_base': S_base,
                'is_mcx': is_mcx, 'qty': qty, 'dcv_base': dcv_base}
    if kind != 'opt':
        return None
    return _capture_opt_leg_baseline(parsed, S_base, ltp_base, qty, is_mcx, now, dcv_base)


def _ae_sum_positions_partial_outage(sum_positions) -> bool:
    """True when `background._fetch_positions_direct` flagged this tick's
    `sum_positions` frame as missing one or more (not all) accounts'
    contribution — same `attrs['partial_outage']` signal
    `grammar_tokens.scope_positions_total._scope_positions_total`
    already guards on. Shared by both
    underlying-divergence writer functions below so neither has to poke
    at `.attrs` independently."""
    if sum_positions is None:
        return False
    return bool((getattr(sum_positions, 'attrs', {}) or {}).get('partial_outage'))


def _update_underlying_theo_baseline(alert_state: dict, now, position_rows, spot_prices: dict,
                                     *, sum_positions=None) -> None:
    """Sibling to `_update_pnl_history` — captures/retires per-leg
    baseline-reprice entries in `alert_state['underlying_theo_baseline']`
    (keyed by tradingsymbol), one entry per currently-held non-flat F&O
    leg. Read-only from `grammar._underlying_theoretical_loss`'s
    perspective; this function is the sole mutator.

    - A leg with no existing baseline entry gets ONE captured the first
      tick it's seen with a usable spot + reconciling σ calibration
      (`_capture_leg_theo_baseline`) — whether that's a position carried
      from market open or one opened mid-day. A leg that can't be
      captured yet is simply retried next tick.
    - A leg that disappears (closed, or quantity goes to 0) has its
      baseline entry dropped on the SAME tick — no stale legs accumulate
      across a session.
    - Reset keys off `alert_state['session_date']` — the SAME day-
      rollover boundary `_update_pnl_history` already derives and sets,
      read here rather than re-derived, since the call site always runs
      this function immediately after that one on the same tick.
    - Outage guard (fix #5 class — "absent ≠ recovered/closed"): when
      `position_rows` is empty (a full fetch failure, or genuinely no
      F&O book at all — Kite keeps an intraday-closed leg's row at
      qty=0, it does NOT simply vanish, so an empty list here means no
      real read happened) OR `sum_positions` carries the partial-outage
      attrs flag (one account's rows silently missing), this function
      does NOTHING — no capture, no drop. Without this guard, a single
      bad poll would wipe every frozen σ baseline, and the next clean
      poll would silently RE-baseline at the CURRENT (already-moved)
      price — collapsing theoretical loss back to ~0 against a fresh
      baseline and defeating the whole feature, exactly the bug class
      fix #5 closed for latch recovery.
    """
    # Day-rollover reset is TIME-based, not data-based — it must still run
    # even on an outage tick (e.g. the very first tick of a new day before
    # any fetch has succeeded yet), so a stale prior-day baseline never
    # survives into today regardless of fetch health.
    session_date = alert_state.get('session_date')
    if session_date and alert_state.get('_underlying_theo_baseline_date') != session_date:
        alert_state[_UNDERLYING_THEO_BASELINE_KEY] = {}
        alert_state['_underlying_theo_baseline_date'] = session_date

    if not position_rows or _ae_sum_positions_partial_outage(sum_positions):
        return  # outage guard — never capture/drop legs off untrustworthy data

    baseline = alert_state.setdefault(_UNDERLYING_THEO_BASELINE_KEY, {})
    spot_prices = spot_prices or {}
    live_symbols = set()
    for row in position_rows:
        sym = row.get('tradingsymbol') or ''
        if not sym:
            continue
        try:
            if int(row.get('quantity') or 0) == 0:
                continue  # flat leg — nothing to baseline
        except (TypeError, ValueError):
            continue
        live_symbols.add(sym)
        if sym in baseline:
            continue  # already baselined this session — σ stays frozen
        entry = _capture_leg_theo_baseline(row, now, spot_prices)
        if entry is not None:
            baseline[sym] = entry

    for sym in list(baseline.keys()):
        if sym not in live_symbols:
            del baseline[sym]


def _update_underlying_pnl_history(alert_state: dict, now, position_rows,
                                   *, sum_positions=None,
                                   market_state: dict | None = None) -> None:
    """Sibling to `_update_pnl_history` — appends a per-underlying P&L
    sample to its OWN namespaced bucket, `('positions_underlying',
    <underlying>)`, so `pnl_rate_abs`/`pnl_rate_pct` can be evaluated
    under the `positions.any_underlying` scope
    (grammar_tokens.metric_pnl_rate_abs/metric_pnl_rate_pct's resolvers
    key off this namespace when a row carries `underlying` and no real
    `account`).

    Deliberately a SEPARATE section name from `'positions'` (the existing
    per-account/TOTAL bucket) — NOT reused — since an account id could in
    principle collide with an underlying string and corrupt both
    buckets' history.

    `day_change_val_sum` is the same per-underlying sum `underlying_
    market_loss` computes. The pct slot (field_idx=2) is recorded as
    `None` — no per-underlying margin denominator exists in this codebase
    today (fix #10's `day_change_pct_margin` is account-level only), so
    `pnl_rate_pct` is deliberately inert for this scope; use
    `pnl_rate_abs` for underlying-scoped rate conditions. This is a
    scoped, documented limitation, not a silent bug.

    Partial-outage guard: skips appending ANY underlying sample on a tick
    where EITHER `position_rows` carries no rows at all (full-outage/
    never-fetched tick) OR `sum_positions` carries the partial-outage
    attrs flag (`_ae_sum_positions_partial_outage` — one account's rows
    silently missing while others' are present) — mirrors `_update_pnl_
    history`'s own TOTAL-bucket skip for the identical reason: a
    per-underlying sum across accounts is exactly as vulnerable to a
    silently-missing account's contribution as the TOTAL row is. Recording
    a sample built from an understated sum would poison a FUTURE tick's
    rate-of-change window once the missing account recovers — the same
    failure mode `_update_pnl_history`'s own partial-outage guard exists
    to prevent for the TOTAL bucket.

    Reuses the SAME `market_state`-gated close-market skip and
    `_PNL_HISTORY_CAP` trimming `_update_pnl_history` already applies —
    not re-derived here independently, since both functions are always
    called back-to-back on the same tick with the same `market_state`.
    """
    if market_state is not None:
        any_open = bool(market_state.get('nse_open') or market_state.get('mcx_open')
                        or market_state.get('nfo_open'))
        if not any_open:
            return  # fix #6b parity — don't record the closed-market noise

    if not position_rows or _ae_sum_positions_partial_outage(sum_positions):
        return

    hist_map = alert_state.setdefault('pnl_history', {})
    sums: dict = {}
    for row in position_rows:
        u = row.get('underlying')
        if not u:
            continue
        try:
            v = float(row.get('day_change_val', 0) or 0)
        except (TypeError, ValueError):
            continue
        sums[u] = sums.get(u, 0.0) + v

    for underlying, total in sums.items():
        key = ('positions_underlying', underlying)
        bucket = hist_map.setdefault(key, [])
        bucket.append((now, total, None))
        if len(bucket) > _PNL_HISTORY_CAP:
            del bucket[:len(bucket) - _PNL_HISTORY_CAP]


# ═══════════════════════════════════════════════════════════════════════════
#  Portfolio-wide theoretical-total-loss history (leaf 2's rate window —
#  2026-11-28 redesign of `loss-positions-total`)
# ═══════════════════════════════════════════════════════════════════════════
#
# Leaf 1 (`theoretical_total_loss`) is a LEVEL, not a delta — it carries a
# constant per-leg offset `qty × (ltp_base − avg_cost)` for every F&O leg
# currently in the book (see `grammar._underlying_theo_legs_since_
# baseline_and_entry`'s own docstring). Opening, closing, or partially
# closing ANY leg — or an underlying's own availability flipping — steps
# this level with ZERO real P&L movement. Without a guard, closing a
# profitable leg (a NEGATIVE step in THIS specific signed value) would
# read as "the book is bleeding" to the rate window and could falsely
# fire leaf 2. The composition guard below clears the ONE bucket (never
# the whole `pnl_history` dict) whenever the exact set of non-flat F&O
# legs (by `(tradingsymbol, quantity)`) changes from the prior tick, so
# the rate window restarts clean on the new composition instead of
# computing a rate across a composition-driven step.
#
# Known, accepted residual: this guard tracks TRADES (symbol/qty
# changes), not an underlying's theoretical value flipping between
# available/unavailable with the SAME composition (e.g. a baseline
# capture race on the first tick of a new leg, or a transient spot-feed
# gap recovering). That narrower edge case is not covered — engineering
# a full solution would need per-underlying availability tracking on top
# of the composition set, which is out of scope for this redesign.

_PORTFOLIO_THEO_TOTAL_COMPOSITION_KEY = '_portfolio_theo_total_composition'


def _portfolio_theo_total_composition(position_rows) -> frozenset:
    """The exact set of `(tradingsymbol, quantity)` for every currently
    non-flat F&O leg — equity rows carry no truthy `underlying` and are
    excluded automatically. Shared by the writer below (to detect a
    composition change) and tests (to assert the guard's own trigger
    condition without re-deriving it).

    Uses `grammar._theo_safe_qty`/`_theo_leg_is_non_flat` — NEVER a bare
    `int(...)` — a NaN or otherwise malformed `quantity` must read as 0
    (flat/excluded), not raise. This function runs once per tick inside
    `run_cycle`, unguarded by any per-agent try/except; an uncaught
    exception here would abort evaluation for EVERY agent that tick, not
    just this one."""
    from backend.api.algo.grammar import _theo_safe_qty, _theo_leg_is_non_flat
    return frozenset(
        (r.get('tradingsymbol') or '', _theo_safe_qty(r))
        for r in (position_rows or [])
        if r.get('underlying') and _theo_leg_is_non_flat(r)
    )


def _update_portfolio_theo_total_history(alert_state: dict, now, position_rows,
                                         spot_prices: dict, df_margins,
                                         *, sum_positions=None,
                                         market_state: dict | None = None) -> None:
    """Writer for leaf 2's rate-of-change window — appends a `(now,
    value, pct)` sample to `alert_state['pnl_history'][grammar.
    PORTFOLIO_THEO_TOTAL_RATE_KEY]` once per tick, where `value` is leaf
    1's own `grammar._portfolio_theoretical_loss_since_entry()` and `pct`
    is that value expressed as a % of the TOTAL account margin base
    (`pnl_math.account_margin_base` — the SAME denominator `day_pct`/
    `pnl_pct` already use for Positions-scope percentages), so `theo_
    total_rate_pct` isn't permanently None. `pct` is None (not 0) when
    margin data is unavailable — missing-vs-zero convention.

    Outage guards mirror `_update_underlying_pnl_history`: skips
    entirely (no append, no composition update) on a closed-market tick
    (`market_state` gated), an empty `position_rows` (full-outage/never-
    fetched tick), or a partial-outage-flagged `sum_positions`. A tick
    where `value` itself is None (no F&O book at all) also records
    nothing — never a fake 0.

    Composition guard: see the inline comment at the composition-guard
    block below — it tracks BOTH the exact leg set and which underlyings
    successfully contributed this tick, clearing the bucket on either
    changing.
    """
    if market_state is not None:
        any_open = bool(market_state.get('nse_open') or market_state.get('mcx_open')
                        or market_state.get('nfo_open'))
        if not any_open:
            return  # closed-market tick — don't record the noise
    if not position_rows or _ae_sum_positions_partial_outage(sum_positions):
        return

    # Local import (matches this module's existing convention of never
    # importing from `grammar.py` at module top — see the local imports
    # elsewhere in this file, e.g. `_capture_leg_theo_baseline`).
    from backend.api.algo.grammar import (
        PORTFOLIO_THEO_TOTAL_RATE_KEY, _portfolio_theoretical_loss_since_entry,
        _portfolio_theoretical_contributing_underlyings,
    )
    from types import SimpleNamespace

    hist_map = alert_state.setdefault('pnl_history', {})
    key = PORTFOLIO_THEO_TOTAL_RATE_KEY

    ctx_like = SimpleNamespace(
        position_rows=position_rows, spot_prices=spot_prices or {},
        alert_state=alert_state, now=now,
    )

    # Composition guard — two independent signals, both must stay
    # unchanged for the rate window to survive this tick: (1) the exact
    # leg set (symbol, qty) — catches a trade (open/close/partial); (2)
    # which underlyings successfully CONTRIBUTED to leaf 1 this tick —
    # catches an underlying flipping between available/unavailable with
    # the SAME leg set (a baseline-capture race, a transient spot-feed
    # gap, an expiry-day IV-calibration failure). Either changing clears
    # the bucket, never just one.
    leg_composition = _portfolio_theo_total_composition(position_rows)
    contributing = _portfolio_theoretical_contributing_underlyings(ctx_like)
    composition = (leg_composition, contributing)
    prior = alert_state.get(_PORTFOLIO_THEO_TOTAL_COMPOSITION_KEY)
    if prior is not None and prior != composition:
        hist_map.pop(key, None)  # composition changed — restart the rate window clean
    alert_state[_PORTFOLIO_THEO_TOTAL_COMPOSITION_KEY] = composition

    value = _portfolio_theoretical_loss_since_entry(ctx_like)
    if value is None:
        return  # nothing to record this tick — not a 0, not a failure

    pct = None
    try:
        from backend.api.algo.pnl_math import account_margin_base
        base = account_margin_base(df_margins, 'TOTAL')
        if base:
            pct = (value / base) * 100.0
    except Exception:
        pct = None

    bucket = hist_map.setdefault(key, [])
    bucket.append((now, value, pct))
    if len(bucket) > _PNL_HISTORY_CAP:
        del bucket[:len(bucket) - _PNL_HISTORY_CAP]


# ── Portfolio-wide underlying-divergence rate-of-change window (2026-12
#    redesign of `loss-positions-underlying-divergence` from a per-
#    underlying guard to one portfolio-wide number) ───────────────────────
#
# Mirrors `_update_portfolio_theo_total_history` immediately above —
# same outage guards, same composition-guard shape, same cap — applied
# to the SIGNED (market − theoretical) divergence total instead of the
# raw theoretical total. See `grammar_tokens.metric_underlying_loss_
# divergence_total_signed` for the shared per-underlying walk both this
# writer and the metric resolver read, so the two can never drift onto
# different "which underlyings are available this tick" answers.

_PORTFOLIO_DIVERGENCE_TOTAL_COMPOSITION_KEY = '_portfolio_divergence_total_composition'


def _update_portfolio_divergence_total_history(alert_state: dict, now, position_rows,
                                               spot_prices: dict, df_margins,
                                               *, sum_positions=None,
                                               market_state: dict | None = None) -> None:
    """Writer for the portfolio-wide underlying-divergence guard's own
    rate-of-change window — appends a `(now, value, pct)` sample to
    `alert_state['pnl_history'][grammar.PORTFOLIO_DIVERGENCE_RATE_KEY]`
    once per tick, where `value` is `grammar_tokens.metric_underlying_
    loss_divergence_total_signed._portfolio_underlying_divergence_
    total()`'s own output and `pct` is that value expressed as a % of
    the TOTAL account margin base (`pnl_math.account_margin_base` — the
    SAME denominator `day_pct`/`pnl_pct`/leaf 2's theo-total sibling
    already use), so `divergence_total_rate_pct` isn't permanently None.
    `pct` is None (not 0) when margin data is unavailable — missing-vs-
    zero convention.

    Outage guards mirror `_update_portfolio_theo_total_history` exactly:
    skips entirely (no append, no composition update) on a closed-
    market tick (`market_state` gated), an empty `position_rows` (full-
    outage/never-fetched tick), or a partial-outage-flagged `sum_
    positions`. A tick where `value` itself is None (no F&O book at all,
    or nothing resolved this tick) also records nothing — never a fake
    0.

    Composition guard: two independent signals, both must stay
    unchanged for the rate window to survive this tick — (1) the exact
    leg set `(symbol, qty)`, reused UNCHANGED via `_portfolio_theo_
    total_composition` (a trade is a trade, regardless of which rate
    bucket is watching it); (2) which underlyings successfully
    contributed to THIS metric's own total this tick
    (`_portfolio_underlying_divergence_contributing`, NOT the theo-only
    `_portfolio_theoretical_contributing_underlyings` sibling — the two
    availability rules are confirmed to disagree on a qty=0-leg
    underlying, see that function's own docstring). Either signal
    changing clears the bucket, never just one.
    """
    if market_state is not None:
        any_open = bool(market_state.get('nse_open') or market_state.get('mcx_open')
                        or market_state.get('nfo_open'))
        if not any_open:
            return  # closed-market tick — don't record the noise
    if not position_rows or _ae_sum_positions_partial_outage(sum_positions):
        return

    # Local import — matches this module's existing convention of never
    # importing grammar.py/grammar_tokens at module top (see `_update_
    # portfolio_theo_total_history`'s own local-import comment).
    from backend.api.algo.grammar import PORTFOLIO_DIVERGENCE_RATE_KEY
    from backend.api.algo.grammar_tokens.metric_underlying_loss_divergence_total_signed import (
        _portfolio_underlying_divergence_total, _portfolio_underlying_divergence_contributing,
    )
    from types import SimpleNamespace

    hist_map = alert_state.setdefault('pnl_history', {})
    key = PORTFOLIO_DIVERGENCE_RATE_KEY

    ctx_like = SimpleNamespace(
        position_rows=position_rows, spot_prices=spot_prices or {},
        alert_state=alert_state, now=now,
    )

    leg_composition = _portfolio_theo_total_composition(position_rows)
    contributing = _portfolio_underlying_divergence_contributing(ctx_like)
    composition = (leg_composition, contributing)
    prior = alert_state.get(_PORTFOLIO_DIVERGENCE_TOTAL_COMPOSITION_KEY)
    if prior is not None and prior != composition:
        hist_map.pop(key, None)  # composition changed — restart the rate window clean
    alert_state[_PORTFOLIO_DIVERGENCE_TOTAL_COMPOSITION_KEY] = composition

    value = _portfolio_underlying_divergence_total(ctx_like)
    if value is None:
        return  # nothing to record this tick — not a 0, not a failure

    pct = None
    try:
        from backend.api.algo.pnl_math import account_margin_base
        base = account_margin_base(df_margins, 'TOTAL')
        if base:
            pct = (value / base) * 100.0
    except Exception:
        pct = None

    bucket = hist_map.setdefault(key, [])
    bucket.append((now, value, pct))
    if len(bucket) > _PNL_HISTORY_CAP:
        del bucket[:len(bucket) - _PNL_HISTORY_CAP]


def _ae_dispatch_divergence_total_history_writer(
    alert_state: dict, now, position_rows, context: dict, sum_positions,
    *, bypass_schedule: bool, base_ctx,
) -> None:
    """Thin wrapper around `_update_portfolio_divergence_total_history`
    for `run_cycle`'s own single call site — isolates the try/except
    here so `run_cycle` itself gains only ONE extra line (a bare call),
    not a second inline try/except block, keeping `run_cycle` under the
    radon complexity gate. Mirrors the theo-total writer's own inline
    try/except shape exactly — this sits upstream of EVERY agent's
    evaluation this tick, so a failure here must never abort the whole
    cycle for every other agent too."""
    try:
        _update_portfolio_divergence_total_history(
            alert_state, now, position_rows, context.get("spot_prices") or {},
            context.get("df_margins"), sum_positions=sum_positions,
            market_state=None if bypass_schedule else base_ctx,
        )
    except Exception as exc:
        logger.warning(
            f"[AGENT-ENGINE] portfolio divergence-total history writer "
            f"failed (non-fatal, skipping this tick's sample): {exc}"
        )


# ── Live-read publish of leaf 3 (`theoretical_daily_loss`) for the HTTP
#    layer — NavStrip's "Adjusted Market Change" node (2026-11-28/29) ──────
#
# `_portfolio_theoretical_loss_daily(ctx)` (grammar.py) needs `ctx.position_
# rows`/`ctx.spot_prices`/`ctx.alert_state`/`ctx.now` — all four live only
# inside the background performance task's own long-lived `alert_state`
# closure (background.py:_task_performance), which a route handler can
# never reach directly. Rather than rebuild those four inputs from scratch
# at request time (which would duplicate `_perf_run_agent_engine`'s own
# position/spot-price assembly in `background.py`, a file out of scope for
# this change) or re-run/re-freeze the baseline from a route (explicitly
# forbidden — see `_update_underlying_theo_baseline`'s own docstring on why
# the baseline is captured exactly once per session), this publishes the
# value `run_cycle` already computes it from, once per LIVE tick, into a
# small in-process cache a route can read synchronously. No new math — this
# is a cache of `_portfolio_theoretical_loss_daily`'s own existing output.
_LIVE_THEO_DAILY_LOSS_CACHE: dict = {"value": None, "computed_at": None}


def _publish_live_theo_daily_loss(
    *, alert_state: dict, now, position_rows, spot_prices: dict,
    sum_positions=None, sim_mode: bool = False, replay_mode: bool = False,
) -> None:
    """Refresh `_LIVE_THEO_DAILY_LOSS_CACHE` from THIS tick's own inputs.

    Never runs for a sim/replay tick — `sim_mode`/`replay_mode` must be
    derived by the caller the SAME way `_cycle_process_agent` already does
    at its own `sim_mode`/`replay_mode` lines (never re-derived
    independently here), or `_sim_alert_state`'s fabricated baseline could
    leak onto the live NavStrip. Also skips — leaving the last good cached
    value in place — on a closed-market tick with no `position_rows` at
    all (full outage/never-fetched) or a partial-outage-flagged `sum_
    positions`, same outage guards `_update_portfolio_theo_total_history`
    uses immediately above this one at the same call site: a degraded
    tick must never overwrite a good cached value with an understated one.

    A genuine `None` from `_portfolio_theoretical_loss_daily` (the book
    holds no F&O underlying right now) DOES publish — that is a real
    answer, not a failure, and must not be confused with "no tick yet".

    Observability (2026-12-01): each early-return/skip branch below logs
    an INFO line (visible at prod's INFO floor, unlike DEBUG) so a
    NavStrip "Theoretical Day P&L" slot stuck on "—" with real F&O
    positions held is diagnosable from logs alone via
    `grep "[THEO-DAILY-LOSS]"` — purely additive, no behaviour change."""
    if sim_mode or replay_mode:
        logger.info(
            "[THEO-DAILY-LOSS] skipped this tick: sim_mode=%s replay_mode=%s "
            "(never publish a fabricated sim/replay baseline onto the live cache)",
            sim_mode, replay_mode,
        )
        return
    if not position_rows or _ae_sum_positions_partial_outage(sum_positions):
        logger.info(
            "[THEO-DAILY-LOSS] skipped this tick: %s — freezing to last "
            "cached value (last computed_at=%s)",
            "no position_rows (full outage/never-fetched)" if not position_rows
            else "partial-outage-flagged sum_positions",
            _LIVE_THEO_DAILY_LOSS_CACHE.get("computed_at"),
        )
        return
    from types import SimpleNamespace
    from backend.api.algo.grammar import _portfolio_theoretical_loss_daily
    ctx_like = SimpleNamespace(
        position_rows=position_rows, spot_prices=spot_prices or {},
        alert_state=alert_state, now=now,
    )
    try:
        value = _portfolio_theoretical_loss_daily(ctx_like)
    except Exception as exc:
        logger.info(
            "[THEO-DAILY-LOSS] skipped this tick: reprice exception %r — "
            "keeping last cached value (last computed_at=%s)",
            exc, _LIVE_THEO_DAILY_LOSS_CACHE.get("computed_at"),
        )
        return  # never let a reprice failure clobber the last good cache
    _LIVE_THEO_DAILY_LOSS_CACHE["value"] = value
    _LIVE_THEO_DAILY_LOSS_CACHE["computed_at"] = now


def get_live_theoretical_daily_loss(now) -> "float | None":
    """Read-only accessor for the HTTP layer (`routes/positions.py`) —
    today's theoretical Day P&L move across the whole F&O book (frozen-vol
    Black-Scholes/Black-76 reprice since this morning's per-session
    baseline), as published by the last LIVE (non-sim, non-replay) tick.

    Returns `None` — never a coerced 0.0, per this codebase's missing-vs-
    zero convention — when:
      - no live tick has published yet this process (cold start, or the
        engine idle-gated on dev with no sim/replay driver running), or
      - the cached tick's own session has rolled over — same 08:00 IST
        session boundary `expiry_freeze.session_date_of` applies elsewhere
        (Exp P&L, Day P&L baseline) — so a stale pre-rollover value is
        never shown next to today's live Day P&L, or
      - the last live tick's own `_portfolio_theoretical_loss_daily()`
        genuinely found no F&O underlying held (an honest answer, not an
        outage)."""
    computed_at = _LIVE_THEO_DAILY_LOSS_CACHE.get("computed_at")
    if computed_at is None:
        return None
    from backend.api.algo.expiry_freeze import session_date_of
    try:
        if session_date_of(computed_at) != session_date_of(now):
            logger.info(
                "[THEO-DAILY-LOSS] stale cache (last computed_at=%s, session "
                "rolled over to now=%s) — returning None",
                computed_at, now,
            )
            return None
    except Exception:
        return None
    return _LIVE_THEO_DAILY_LOSS_CACHE.get("value")
