// NAV SSOT (2026-09 consolidation): the per-account NAV breakdown formula
// (v4) is computed EXCLUSIVELY by the backend now —
// `backend/api/algo/nav.py:compute_firm_nav()["by_account"]`, served via
// `GET /api/nav/by-account`. PerformancePage's NAV grid, NavCard's FIRM
// NAV panel (via /api/auth/firm-nav and /api/auth/me/nav), and the
// dashboard NAV chip (NavTab, via /api/auth/firm-nav) all ultimately read
// numbers derived from that one backend call — there is no parallel
// client-side NAV formula left in this file.
//
// This module used to also carry `navRowForAccount`/`navByAccount` — a
// client-side re-implementation of the v4 formula (removed 2026-09).
// That formula had already drifted from the backend's: it summed
// `unrealised` unconditionally (backend gates on qty != 0), it never
// added the `realised` leg at all (so a same-day full position exit
// silently vanished from NAV in the grid while showing correctly in
// NavCard), and it had no ticker-rescue fallback for stale/zero-LTP
// holdings rows. Eliminating the duplicate — not patching it to match —
// is the fix: any future formula revision now only touches nav.py.
//
// `navTotalRow` (below) is NOT a NAV formula — it's a pure row-summation
// helper for re-aggregating an already-server-computed per-account rows
// array into a TOTAL row after a client-side account filter is applied
// (e.g. PerformancePage's account picker). Safe to keep: summing
// already-correct numbers can't introduce drift.

import { isFOSymbol } from '$lib/data/derivativesMath.js';

// positionsPnlFiltered (below) excludes equity CNC/MIS positions so the
// P pill doesn't double-count with the H pill which covers holdings day MTM.
// Note: MIS-only equity intraday positions (bought+squared, never in holdings)
// are also excluded under this filter — acceptable for an F&O-primary book.
//
// 2026-09 R4 post-ship audit fix: classification used to be the exchange-set
// gate `FO_EXCHANGES = {NFO,MCX,CDS,BFO}` (removed — see git history if the
// exchange-based set is ever needed again), which silently excluded a
// Groww-sourced F&O row reporting `exchange:'NSE'` for an actual NFO
// contract. Now uses the shared `isFOSymbol` predicate (import above),
// same as every other F&O-classification site (Commit 7).

/**
 * Current total profit for a position row — `realised + unrealised` when
 * both are present and finite; falls back to the broker-combined `pnl`
 * field otherwise (Kite's native `pnl` is confirmed = realised+unrealised
 * per Zerodha's own forum statement, and this fallback also covers rows
 * from the persistent cache layer, closed-hours snapshots, and any
 * pre-deploy window where the split fields aren't yet populated).
 *
 * @param {{ realised?: number|null, unrealised?: number|null, pnl?: number|null }} p
 * @returns {number}
 */
export function currentTotalProfit(p) {
  const realised   = Number(p?.realised) || 0;
  const unrealised = Number(p?.unrealised) || 0;
  // Mirrors backend's resolve_realised_unrealised (pnl_math.py) EXACTLY:
  // only fall back to `pnl` when BOTH legs are exactly 0 (not split /
  // not populated). A legitimately-zero single leg (e.g. a fresh open
  // position with realised=0, unrealised>0) must NOT trigger the
  // fallback — must stay in lockstep with the backend rule or live and
  // closed-hours-served rows can silently disagree.
  if (realised || unrealised) {
    return realised + unrealised;
  }
  return Number(p?.pnl) || 0;
}

/**
 * Unrealized-only leg of a position row — the same missing-vs-zero
 * fallback rule as `currentTotalProfit` above (only fall back when
 * BOTH realised and unrealised are exactly 0), but returns just the
 * unrealized leg instead of the total.
 *
 * 2026-11-29 — built for PerformancePage.svelte's NAV card
 * Realized/Unrealized split: Historical Performance's own firm-wide
 * grand total already covers every REALIZED rupee the firm has ever
 * booked (per account+month, synced from the broker P&L ledger). Using
 * `currentTotalProfit` (realised+unrealised) here would double-count a
 * currently-open position's own `realised` leg (e.g. from an earlier
 * partial close) against that same figure once its trade date syncs
 * into Historical Performance. Only in the fallback case (split fields
 * genuinely unpopulated for this row/broker) is the whole `pnl` treated
 * as unrealized — the position is still open, so none of it can have
 * reached Historical Performance's ledger yet.
 *
 * @param {{ realised?: number|null, unrealised?: number|null, pnl?: number|null }} p
 * @returns {number}
 */
export function positionUnrealizedOnly(p) {
  const realised   = Number(p?.realised) || 0;
  const unrealised = Number(p?.unrealised) || 0;
  if (realised || unrealised) {
    return unrealised;
  }
  return Number(p?.pnl) || 0;
}

/**
 * True when a position row's `prev_settlement_pnl` is null NOT because the
 * position genuinely opened today, but because of a `daily_book` snapshot-
 * writer gap — the backend (`pnl_math.is_baseline_gap`) sets
 * `baseline_stale=true` on such a row when the broker confirms a non-zero
 * overnight carry-over (`overnight_quantity != 0`) yet no baseline row was
 * resolved. Row-level UI should render Day P&L as unavailable/stale for a
 * row where this returns true, instead of trusting `baseDayPnlForPosition`'s
 * numeric return for that row at face value — see that function's own doc
 * (and `baselineGapDayPnlSubstitute`) for what it returns on a gap.
 *
 * @param {{ baseline_stale?: boolean|null }} p
 * @returns {boolean}
 */
export function isBaselineGap(p) {
  return p?.baseline_stale === true;
}

/**
 * Day P&L contribution for a `baseline_stale` row — i.e. one where
 * `isBaselineGap(p)` is true, so the real base_pnl is genuinely unknown
 * (not a confirmed 0).
 *
 * Mirrors the backend's `pnl_math.baseline_gap_day_pnl_substitute`
 * EXACTLY (2026-11 6D audit fix, frontend mirror): a prior revision
 * short-circuited a flagged row's Day P&L contribution to a HARD 0.0 in
 * every aggregate (`baseDayPnlForPosition`, `portfolioStore.svelte.js`'s
 * rollups, the derivatives Snapshot/Legs/Payoff totals). That silently
 * collapsed a position that is genuinely losing real money today to "no
 * loss" in the very aggregate the critical-tier `loss-positions-total`
 * agent's `day_val`/`day_pct`/rate-of-change leaves read — the exact
 * direction CLAUDE.md's "Staleness indicator freeze rule" forbids ("any
 * degraded/failed fetch must freeze to last-known-good ... never
 * silently collapse to 0/blank").
 *
 * There is no genuine last-known-good DAY P&L figure for a baseline gap
 * (that is precisely what's missing) — so this uses the row's own
 * lifetime `pnl` (realised + unrealised) as a conservative, always-
 * available substitute. It is not a perfect Day P&L value (a position
 * with large prior-day gains can mask a smaller loss today), but it is
 * never silently read as "flat" the way 0.0 was, and a genuinely large
 * move — the scenario this fix exists for — still reaches the aggregate.
 * Deliberately reads the row's own `pnl` field directly (not
 * `currentTotalProfit(p)`) to match the backend's own substitution
 * EXACTLY — `pnl_math.baseline_gap_day_pnl_substitute` takes `row.pnl`,
 * never a recomputed realised+unrealised sum. `pnl` is never
 * null-coerced to a wrong zero either: a missing `pnl` still needs an
 * explicit 0.0 fallback here, since the row's real total profit is
 * unknown either way in that case.
 *
 * @param {{ pnl?: number|null }} p
 * @returns {number}
 */
export function baselineGapDayPnlSubstitute(p) {
  return Number(p?.pnl) || 0;
}

/**
 * Canonical base Day P&L for a single position row.
 *
 * Atomic formula (proven correct for any position state — new entry, full
 * exit, partial exit, re-entry, flip): `current_total_profit − base_pnl`,
 * where `base_pnl` is that position's total profit frozen at the most
 * recent trading day's close-reset snapshot (0 when none exists, e.g. a
 * position opened today). See `currentTotalProfit` for the realised+
 * unrealised (Kite-pnl-fallback) sourcing.
 *
 * Every frontend surface that renders a per-position Day P&L MUST call this
 * function (or a wrapper that calls it) instead of reading a raw broker
 * day-change field directly.
 *
 * Baseline gap (2026-11 Day P&L audit; 6D follow-up fixed the blind spot
 * below): when `isBaselineGap(p)` is true, `prev_settlement_pnl` being
 * null is NOT a confirmed base_pnl=0 — using 0 here would silently
 * render this row's full LIFETIME P&L as if it were TODAY's P&L (the
 * exact bug this guard exists to prevent). An earlier revision then
 * substituted a hard 0.0 instead — which traded one bug for another:
 * it silently collapsed a position that is genuinely losing real money
 * today to "no loss" in the critical-tier `loss-positions-total`
 * agent's own feed (mirrors the backend fix for the identical blind
 * spot — see `pnl_math.baseline_gap_day_pnl_substitute`). Returns
 * `baselineGapDayPnlSubstitute(p)` (the row's own lifetime `pnl`, a
 * conservative always-available substitute) for such a row instead —
 * never a hard 0, and never null, so every existing numeric caller of
 * this function keeps working unmodified. Row-level UI that wants to
 * show a "—"/stale indicator instead of this value must check
 * `isBaselineGap(p)` separately (e.g. `pulseColumns.js`'s Day P&L
 * column, which renders "—" for `baseline_stale` rows regardless of
 * the numeric value feeding the aggregate).
 *
 * @param {{ realised?: number|null, unrealised?: number|null, pnl?: number|null, prev_settlement_pnl?: number|null, baseline_stale?: boolean|null, tradingsymbol?: string|null, symbol?: string|null }} p
 * @returns {number}
 */
export function baseDayPnlForPosition(p) {
  if (isBaselineGap(p)) return baselineGapDayPnlSubstitute(p);
  const total    = currentTotalProfit(p);
  const basePnl  = p?.prev_settlement_pnl;
  const base     = (basePnl != null && isFinite(Number(basePnl))) ? Number(basePnl) : 0;
  return total - base;
}

/**
 * True for a position opened TODAY — no prior-session baseline (`prev_settlement_pnl`
 * absent, not a snapshot-writer gap) and no overnight carry. Its Day P&L is by
 * definition its lifetime P&L (`base_pnl = 0`), so every surface must show the
 * SAME number in both columns, from the same poll-time `pnl` field. A live-LTP
 * recompute of the lifetime figure (Pulse used to do this) would make the two
 * diverge between polls.
 *
 * @param {{ prev_settlement_pnl?: number|null, baseline_stale?: boolean|null, overnight_quantity?: number|null }} p
 * @returns {boolean}
 */
export function isOpenedToday(p) {
  if (isBaselineGap(p)) return false;
  const base = p?.prev_settlement_pnl;
  if (base != null && isFinite(Number(base))) return false;
  return !(Number(p?.overnight_quantity) || 0);
}

/**
 * Aggregate Day P&L for a positions array — sums `baseDayPnlForPosition(r)`
 * (the atomic baseline-diff formula) across every row. SSOT for all TOTAL
 * row day_pnl calculations.
 */
export function aggregateDayPnlForPositions(rows) {
  return rows.reduce((sum, r) => sum + baseDayPnlForPosition(r), 0);
}

/**
 * Strict per-row model Day P&L: the row's own finite `model_day_pnl`, else
 * `null`. NO fallback. Use where "model" must be genuinely distinct from
 * the actual market Day P&L (payoff overlay, Pulse Model P&L column).
 *
 * What the backend value MEANS (`PositionRow.model_day_pnl_basis`):
 *   "model"    option leg: ACTUAL Day P&L + (model - market) correction on
 *              the still-open quantity, each lifecycle portion priced
 *              against its own baseline (positions.py:_model_price_one_option_candidate)
 *   "linear"   future: no vol term, model == actual
 *   "realised" flat (closed) F&O leg: its realised day P&L, final
 *   "settled"  expired option: settled actual
 *
 * @param {{model_day_pnl?: number|null}|null|undefined} r
 * @returns {number|null}
 */
export function modelDayPnlStrict(r) {
  const v = r?.model_day_pnl;
  return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

/** @param {any} r @returns {boolean} an OPEN (qty != 0) F&O row */
function _isOpenFno(r) {
  const sym = r?.tradingsymbol || r?.symbol;
  if (!isFOSymbol(sym)) return false;
  return (Number(r?.quantity ?? r?.qty) || 0) !== 0;
}

/**
 * True when an OPEN F&O leg has NO resolved model value — the one case where
 * the portfolio Model P&L is not a pure model figure (see
 * `modelDayPnlContribution`). A flat leg is never a gap: the backend stamps
 * its realised day P&L (basis "realised"), which is final.
 *
 * @param {any} r
 * @returns {boolean}
 */
export function modelDayPnlIsGap(r) {
  return _isOpenFno(r) && modelDayPnlStrict(r) == null;
}

/**
 * Per-row contribution to the portfolio-wide model Day P&L aggregate.
 *
 * 2026-12-16 (amends the 2026-12-03 operator rule): the backend now stamps a
 * real `model_day_pnl` on EVERY resolvable F&O row — open legs (actual + model
 * correction), futures (linear), and flat/closed legs (their realised day
 * P&L). So the old blanket "F&O row without a model value -> its actual Day
 * P&L" fallback, which made Model P&L equal Market P&L for every closed or
 * partly closed leg, is gone for flat rows (they carry their own value).
 *
 * What remains: an OPEN F&O leg the backend could not price (no underlying
 * spot yet, no baseline/entry fill, calibration failure). Dropping it would
 * silently under-report (the original 2026-12-03 concern); using its actual
 * Day P&L keeps the total reconciled, but it is NEVER silent — callers
 * surface it through `modelDayPnlHasGap()` (a `*` marker + tooltip). A
 * `baseline_stale` row has no trustworthy actual Day P&L either, so it
 * contributes nothing (still counted as a gap).
 *
 * Equity rows contribute nothing (this pill is F&O-only), preserving the
 * "pure-equity book renders `—`" contract.
 *
 * @param {any} r
 * @returns {number|null}
 */
export function modelDayPnlContribution(r) {
  const v = modelDayPnlStrict(r);
  if (v != null) return v;
  if (!_isOpenFno(r)) return null;
  if (isBaselineGap(r)) return null;
  return baseDayPnlForPosition(r);
}

/**
 * True when ANY row of *rows* is an unresolved open F&O leg
 * (`modelDayPnlIsGap`) — the aggregate then contains an actual-Day-P&L
 * stand-in (or omits a stale leg) and must be marked, never shown as a pure
 * model figure.
 *
 * @param {Array<any>|null|undefined} rows
 * @returns {boolean}
 */
export function modelDayPnlHasGap(rows) {
  for (const r of (rows ?? [])) if (modelDayPnlIsGap(r)) return true;
  return false;
}

/**
 * Portfolio-wide model Day P&L move — Σ `modelDayPnlContribution(row)`.
 * Returns `null`, not `0`, when ZERO rows make a contribution — e.g. a
 * pure-equity book or an empty array — rendered `—`, never `₹0`. Pair with
 * `modelDayPnlHasGap(rows)` for the partial/estimate marker.
 *
 * @param {Array<any>|null|undefined} rows
 * @returns {number|null}
 */
export function sumModelDayPnl(rows) {
  let sum = 0;
  let hadAny = false;
  for (const r of (rows ?? [])) {
    const v = modelDayPnlContribution(r);
    if (typeof v === 'number' && Number.isFinite(v)) {
      sum += v;
      hadAny = true;
    }
  }
  return hadAny ? sum : null;
}

/**
 * Freeze-on-gap guard for the whole-book Exp P&L total (NavStrip P:4 pill).
 *
 * Confirmed live incident (2026-12-14): the pill was observed flickering
 * between a correct whole-book total (+14.68L) and a wildly wrong one
 * (−1.12Cr). Root cause — `portfolioStore.svelte.js`'s `_posAgg` per-cycle
 * sum of each F&O leg's own `exp_pnl` silently SKIPPED any still-open leg
 * whose `exp_pnl` resolved to `null` this cycle (always because its
 * valuation anchor — the underlying spot — hadn't resolved yet; a
 * transient root-spot-cache miss during a tick/poll race — see
 * `computeRootSpotCache`'s own fallback chain). One missing leg out of many
 * can swing the remaining partial sum by an enormous amount for exactly one
 * recompute cycle, with nothing marking the shown figure as incomplete —
 * the exact flicker shape reported live.
 *
 * This is a pure DECISION function, not the aggregator itself — the caller
 * (`_posAgg`) still does the per-leg loop and passes in:
 *   - `hasGap`              — true when ANY open F&O leg's `exp_pnl` was
 *                              null THIS cycle.
 *   - `rawSum`               — the (possibly partial) sum the caller just
 *                              computed this cycle — dangerous when
 *                              `hasGap` is true, correct when it isn't.
 *   - `lastCompleteTotal`    — the last cycle's own COMPLETE (gap-free)
 *                              total; `null` if the book has never had one.
 *   - `wasStale`             — whether the PREVIOUS cycle was already
 *                              stale — gates the diagnostic log to fire
 *                              only on the TRANSITION into staleness, never
 *                              on every cycle while a gap persists.
 *
 * Freeze rule: on a gap, `total` is the frozen `lastCompleteTotal` (which
 * may itself be `null`, if the book has never completed a cycle) — never
 * the dangerous partial `rawSum`. On a normal (gap-free) cycle, `total` is
 * exactly `rawSum` — byte-identical to the pre-fix behaviour; this fix
 * changes NOTHING about the normal case.
 *
 * Diagnostic `logEvent` (real-money audit fix, 2026-12-14) is decided here
 * but EMITTED by the caller (this function has no side effects) in exactly
 * two mutually-exclusive cases:
 *   (a) the staleness TRANSITION (gap this cycle, no gap last cycle) —
 *       carries the dangerous `rawSum` for forensic comparison against
 *       whatever froze in its place;
 *   (b) on a gap-free cycle, the total moved by more than `jumpThreshold`
 *       since the last complete cycle. This total recomputes on every
 *       positions poll/tick (sub-minute cadence), so a genuine market move
 *       shifting a modest book's Exp P&L by this much within one such
 *       cycle is implausible — more likely a computation artifact (e.g.
 *       this exact defect, or a sibling one). `jumpThreshold`'s default
 *       (₹5,00,000) is a diagnostic heuristic, not a precise bound —
 *       callers may override it.
 * The caller must wrap its own emission of `logEvent` so a logging failure
 * can never propagate into the reactive graph.
 *
 * @param {boolean} hasGap
 * @param {number} rawSum
 * @param {number|null} lastCompleteTotal
 * @param {boolean} wasStale
 * @param {number} [jumpThreshold=500000]
 * @returns {{ total: number|null, stale: boolean, logEvent: null|{reason: string, detail: Record<string, any>} }}
 */
export function resolveExpPnlTotal(hasGap, rawSum, lastCompleteTotal, wasStale, jumpThreshold = 500000) {
  if (hasGap) {
    return {
      total: lastCompleteTotal,
      stale: true,
      logEvent: wasStale ? null : {
        reason: 'exp_pnl_stale_transition',
        detail: { rawSumThisCycle: rawSum, frozenTotal: lastCompleteTotal },
      },
    };
  }
  const delta = lastCompleteTotal != null ? rawSum - lastCompleteTotal : null;
  const jumped = delta != null && Math.abs(delta) > jumpThreshold;
  return {
    total: rawSum,
    stale: false,
    logEvent: jumped ? {
      reason: 'exp_pnl_implausible_jump',
      detail: { before: lastCompleteTotal, after: rawSum, delta },
    } : null,
  };
}

/**
 * Compute today's day P&L and lifetime P&L for F&O/derivative positions only.
 * Excludes equity (NSE/BSE) positions to avoid double-counting with the H pill.
 *
 * Applies `baseDayPnlForPosition` (the atomic baseline-diff formula:
 * `current_total_profit − base_pnl`) per row, so this total is consistent
 * with the derivatives Snapshot / Legs / Exp Close / Payoff overlay surfaces,
 * which compute their own per-leg Day P&L via the same helper.
 *
 * Classification uses the shared `isFOSymbol` predicate (2026-09 R4 fix),
 * not the `exchange` field — a Groww-sourced F&O row whose adapter passes
 * `exchange` through unchanged (e.g. reporting 'NSE' for an actual NFO
 * contract) would have been silently excluded by the old `FO_EXCHANGES`
 * gate even though every other F&O-classification site in the app (Commit 7)
 * already agreed it's F&O.
 *
 * @param {Array<{exchange?: string, tradingsymbol?: string|null, symbol?: string|null, pnl?: number, realised?: number|null, unrealised?: number|null, prev_settlement_pnl?: number|null}>} positions
 * @returns {{ pnlTotal: number, dayTotal: number }}
 */
export function positionsPnlFiltered(positions) {
  let pnlTotal = 0;
  let dayTotal  = 0;
  for (const p of (positions ?? [])) {
    const sym = p?.tradingsymbol || p?.symbol;
    if (!isFOSymbol(sym)) continue;
    pnlTotal += Number(p?.pnl || 0);
    dayTotal  += baseDayPnlForPosition(p);
  }
  return { pnlTotal, dayTotal };
}

/**
 * Previous-session market value for a single position row — the
 * canonical Day % denominator (`prev_close × |qty|`, or `avg_cost ×
 * |qty|` as a fallback ONLY for a brand-new intraday position with no
 * prior-session close — `overnight_quantity === 0`). Returns `null` when
 * the row is overnight-carried (`overnight_quantity !== 0`) but has no
 * usable `prev_close` — a genuinely missing baseline, never silently
 * substituted with `avg_cost` (that fallback is reserved for the
 * confirmed-brand-new-position case only).
 *
 * 2026-12 Wave 2 Fix 6 consolidation: extracted verbatim from
 * `portfolioStore.svelte.js`'s `_posTier2` so PerformancePage's
 * positions TOTAL row and MarketPulse's per-account positions summary
 * can share the EXACT same "what was yesterday's market value" formula
 * the store itself uses — before this, three surfaces computed three
 * different denominators for conceptually the same Day % (see CLAUDE.md
 * Wave 2 Fix 6 for the discrepancy).
 *
 * @param {{ prev_close?: number|null, quantity?: number|null, average_price?: number|null, overnight_quantity?: number|null }} p
 * @returns {number|null}
 */
export function positionPrevMv(p) {
  const prevClose = Number(p?.prev_close) || null;
  const qty = Number(p?.quantity ?? 0);
  const avg = Number(p?.average_price ?? 0);
  const oq  = Number(p?.overnight_quantity ?? 0);
  if (prevClose != null && prevClose > 0) return prevClose * Math.abs(qty);
  if (oq === 0 && avg > 0) return avg * Math.abs(qty);
  return null;
}

/**
 * Lifetime P&L (Σ `pnl`) per account for a positions array — raw broker
 * `pnl`, no live-LTP delta. This is the SAME formula
 * `portfolioStore.svelte.js`'s `_livePositionsPnl` scalar (NavStrip P pill
 * slot 2 / MarketPulse TOTAL row) already sums; that scalar now sums FROM
 * this map's own values (2026-12-14 consolidation) so the firm-wide total
 * and this per-account breakdown can never silently disagree.
 *
 * Before this consolidation, NavBreakdown.svelte and MarketPulse.svelte
 * each independently re-derived this same figure — NavBreakdown via
 * `rows.reduce((s, p) => s + Number(p.pnl ?? 0), 0)` on its own filtered
 * row subset, MarketPulse via a pass-through of the backend's per-account
 * `positionsSummary` row's own `pnl` field. Both are now expected to read
 * this map (or the scalar it feeds) instead.
 *
 * Account keys are uppercased, matching every other by-account map in this
 * codebase (`prevMvByAccount`, `liveHoldingsTotalByAccount`, etc.). A row
 * with no `account` field buckets under the literal `''` key — callers
 * decide how to treat/display that (same convention as
 * `_positionsUnrealizedByAccount` in portfolioStore.svelte.js). There is
 * no `'TOTAL'` key in the returned map; sum `Object.values(...)` for the
 * firm-wide total.
 *
 * @param {Array<{account?: string|null, pnl?: number|null}>|null|undefined} rows
 * @returns {Record<string, number>}
 */
export function positionsLifetimePnlByAccount(rows) {
  /** @type {Record<string, number>} */
  const by = {};
  for (const p of (rows ?? [])) {
    const acct = String(p?.account || '').toUpperCase();
    by[acct] = (by[acct] ?? 0) + (Number(p?.pnl) || 0);
  }
  return by;
}

/**
 * Resolves a single account's Expiry P&L value AND whether that value came
 * from the authoritative lognormal-projection source (`expiryByAcct`,
 * usually PositionStrip's own projection) or the raw-`pnl` fallback used
 * when the projection hasn't resolved yet for that account (e.g. an open
 * F&O position with no symbolStore snapshot at popup-open time).
 *
 * This is the SAME substitution-risk shape already flagged for
 * `baselineGapDayPnlSubstitute` above — one P&L figure silently standing
 * in for another. Unlike that case, the fallback value here is still
 * genuinely useful to show (it's real money, just not yet lognormal-
 * projected), so callers should render the VALUE, not hide it behind
 * `—` — but must mark it visibly as an estimate (e.g. a trailing `*`,
 * matching `moneyFmt.js`'s own convention for a figure that isn't
 * authoritative) so a viewer can tell it's not the real projection.
 *
 * @param {string} acct - uppercased account key
 * @param {Map<string, number>|null|undefined} expiryByAcct - authoritative lognormal-projection source
 * @param {Map<string, number>|null|undefined} fallbackByAcct - raw-pnl fallback source
 * @returns {{ value: number|null, isFallback: boolean }}
 */
export function resolveExpiryPnlForAccount(acct, expiryByAcct, fallbackByAcct) {
  if (expiryByAcct?.has(acct)) {
    return { value: expiryByAcct.get(acct), isFallback: false };
  }
  if (fallbackByAcct?.has(acct)) {
    return { value: fallbackByAcct.get(acct), isFallback: true };
  }
  return { value: null, isFallback: false };
}

/**
 * Canonical per-holding Day P&L formula — poll-only (no SSE-tick LTP
 * term; `last_price` is the broker's own polled price). Falls back to
 * the broker's own `day_change_val` when `prev_close` is unusable
 * (`<= 0`/missing) or stale-by-rounding (`|ltp − prev_close| <= 0.005`).
 *
 * 2026-12 Wave 2 Fix 2 consolidation: extracted verbatim from
 * `portfolioStore.svelte.js`'s `_holdTier2` (the NavStrip H:1 SSOT) so
 * `pulseUnified.js`'s own holdings merge can call the IDENTICAL formula
 * instead of a separately-maintained copy that had already diverged
 * (it added a `liveQ.ltp`/batch-quote term `_holdTier2` doesn't have,
 * plus an extra `holdClose === holdAvg` guard) despite a comment
 * there claiming exact parity.
 *
 * @param {{ last_price?: number|null, prev_close?: number|null, quantity?: number|null, day_change_val?: number|null }} h
 * @returns {number}
 */
export function holdingDayPnl(h) {
  const ltp       = Number(h?.last_price ?? 0);
  const prevClose = Number(h?.prev_close) || 0;
  const qty       = Number(h?.quantity ?? 0);
  const dcv       = Number(h?.day_change_val) || 0;
  if (prevClose <= 0) return dcv;
  if (ltp > 0 && qty !== 0 && Math.abs(ltp - prevClose) > 0.005) {
    return (ltp - prevClose) * qty;
  }
  return dcv;
}

/**
 * Previous-session market value for a single HOLDING row —
 * `prev_close × |quantity|`, or `null` when `prev_close` is unusable
 * (`<= 0`/missing). Unlike `positionPrevMv` above, there is no
 * avg-cost fallback tier: a holding is never "brand new today" in the
 * same sense a position can be (the broker's `inv_val` already covers
 * that case for the one caller — dashboard's hero `%` — that needs a
 * cost-basis fallback at all).
 *
 * 2026-12 Wave 2 Fix 7 consolidation: extracted verbatim from
 * `portfolioStore.svelte.js`'s `_holdTier2` so a caller that needs this
 * denominator OUTSIDE the store (dashboard's own `_eqAccounts`-filtered
 * hero %) can read the IDENTICAL formula instead of re-deriving a cost-
 * basis approximation.
 *
 * @param {{ prev_close?: number|null, quantity?: number|null }} h
 * @returns {number|null}
 */
export function holdingPrevMv(h) {
  const prevClose = Number(h?.prev_close) || 0;
  const qty = Number(h?.quantity ?? 0);
  return prevClose > 0 ? prevClose * Math.abs(qty) : null;
}

/**
 * Compute day-change percentage from day P&L and previous market value.
 * Returns null (not 0) when the denominator is non-positive or inputs are
 * non-finite — callers use `?? 0` when a numeric fallback is required.
 *
 * @param {number|null|undefined} dayPnl
 * @param {number|null|undefined} prevMv  - previous market value (close × qty)
 * @returns {number|null}
 */
export function dayChangePct(dayPnl, prevMv) {
  const dpnl = Number(dayPnl), mv = Number(prevMv);
  if (!Number.isFinite(dpnl) || mv <= 0) return null;
  return (dpnl / mv) * 100;
}

/**
 * Sum a list of NAV-by-account rows (as returned by `GET /api/nav/by-account`,
 * or a client-filtered subset of them) into a TOTAL row. Pure summation —
 * not a formula — so it can't drift from the server-computed inputs.
 * Returns null on empty.
 *
 * `cash`/`pos_m2m` (2026-11-30) stay purely informational aggregates —
 * see `NavByAccountRow`'s own docstring (backend/api/routes/nav.py) — and
 * no longer sum to `nav` for a Kite ("v5") row since the 2026-12-03 Kite
 * real-cash NAV fix. `nav_cash`/`nav_positions` (2026-12-04 addition) are
 * the two terms each row's own `nav` was ACTUALLY built from, broker-
 * agnostic by name — `nav_cash + nav_positions + holdings_mtm === nav`
 * holds for every row, so it holds for this TOTAL too. Missing on an
 * older-shaped row (pre-2026-12-04 fixture/cache) contributes 0, never
 * NaN, and is never backfilled from `cash`/`pos_m2m` — a silent fallback
 * there would re-display the exact wrong-for-Kite decomposition this fix
 * exists to remove.
 * @param {Array<{account: string, cash?: number, pos_m2m?: number, holdings_mtm: number, nav: number, nav_cash?: number, nav_positions?: number}>} rows
 */
export function navTotalRow(rows) {
  if (!rows || rows.length === 0) return null;
  return rows.reduce((acc, r) => ({
    account:       'TOTAL',
    cash:          acc.cash          + (Number(r.cash) || 0),
    pos_m2m:       acc.pos_m2m       + (Number(r.pos_m2m) || 0),
    holdings_mtm:  acc.holdings_mtm  + (Number(r.holdings_mtm) || 0),
    nav:           acc.nav           + (Number(r.nav) || 0),
    nav_cash:      acc.nav_cash      + (Number(r.nav_cash) || 0),
    nav_positions: acc.nav_positions + (Number(r.nav_positions) || 0),
  }), { account: 'TOTAL', cash: 0, pos_m2m: 0, holdings_mtm: 0, nav: 0, nav_cash: 0, nav_positions: 0 });
}

/**
 * Combine the two Day P&L legs (positions + holdings) that make up NavCard's
 * firm-level Day P&L, using the same include-not-exclude convention as
 * fundsAggregate.js's sumMarginAvail/sumMarginTotal/sumLiveCashTotal: a
 * `null` leg (no poll has ever landed for that leg this session) never
 * blanks the whole combined total — it simply contributes nothing. `null`
 * is returned only when BOTH legs are null (nothing known at all).
 *
 * Real-money fix (2026-10): `positionsDayPnlStore.total`/
 * `holdingsDayPnlStore.total` now propagate a real `null` (see those
 * shims) instead of silently coercing to `0`. A plain `a + b` would have
 * then let JS's `null → 0` coercion in `+` silently drop one leg and
 * render a confidently-wrong combined figure instead of an honest partial
 * or unknown one.
 *
 * @param {number|null|undefined} positionsDayPnl
 * @param {number|null|undefined} holdingsDayPnl
 * @returns {number|null}
 */
export function combineFirmDayPnlLegs(positionsDayPnl, holdingsDayPnl) {
  if (positionsDayPnl == null && holdingsDayPnl == null) return null;
  return (positionsDayPnl ?? 0) + (holdingsDayPnl ?? 0);
}
