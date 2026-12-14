/**
 * dashboardPositionsSummary.js — single-pass per-row Day P&L / prev-market-
 * value summary for dashboard/+page.svelte's hero + equity-card blocks.
 *
 * Perf consolidation (2026-12): dashboard/+page.svelte had four independent
 * `$derived` blocks (`_todayPnl`, `_startingNav`, `_positionsSummary`,
 * `_livePDay`) each walking the (account/strategy-filtered) positions array
 * on every tick and independently calling `baseDayPnlForPosition()` /
 * `positionPrevMv()` per row — the SAME per-row values recomputed up to four
 * times per tick. `summarizePositionsForDashboard()` computes both values
 * ONCE per row; the four `$derived` blocks filter/aggregate from the single
 * resulting array instead of re-deriving.
 *
 * Deliberately NOT a store-level substitution (`positionsDayPnlStore.total` /
 * `.byAccount` / `portfolioAggregates.prevMvByAccount`) — portfolioStore's
 * own aggregates FREEZE to their last good value whenever
 * `positionsStore.meta?.degraded` is true (`_posAgg`'s `posFresh`
 * short-circuit in portfolioStore.svelte.js), while these dashboard blocks
 * always recompute fresh from whatever `_positions` currently holds (no
 * freeze-on-degraded layer of its own — that already happens one level
 * below, inside `positionsStore.value` itself, per CLAUDE.md's "Staleness
 * indicator freeze rule"). Swapping to the store aggregate would silently
 * change hero-stat behaviour during a degraded-fetch window — a real
 * behaviour change this consolidation must not introduce. This module keeps
 * the pre-existing "always fresh, recomputed every tick" semantics exactly,
 * and only removes the duplicate per-row computation.
 *
 * Exception (2026-12-14): `_positionsSummary`'s per-account LIFETIME `pnl`
 * (not `dayPnl`) IS deliberately re-sourced from the frozen-on-degraded
 * `portfolioAggregates.livePositionsPnlByAccount` map via
 * `overrideLifetimePnlFromMap()` below — matching NavBreakdown's P-slot
 * "P&L" column and MarketPulse's Positions Summary `pnl`, which already
 * read that same map, so this card's lifetime figure can never silently
 * drift from those two surfaces for the same account. This means that
 * during a degraded-fetch window the same dashboard row can show a FROZEN
 * `pnl` next to a freshly-recomputed `dayPnl` — an accepted tradeoff that
 * matches the other two surfaces' own behaviour, not an oversight.
 *
 * `baseDayPnlForPosition()` always returns a finite number (nav.js's own
 * doc: every input is `Number(...) || 0`-guarded) — `dayPnl` is therefore
 * never null/NaN. `positionPrevMv()` can legitimately return `null` for an
 * overnight-carried row with no usable `prev_close` — callers must treat
 * `prevMv === null` as "not counted", exactly as the original inline loops
 * did (`if (v != null) { ...; any = true; }`).
 */
import { baseDayPnlForPosition, positionPrevMv } from '$lib/data/nav.js';

/**
 * @typedef {{ account: string, dayPnl: number, prevMv: number|null, pnl: number }} DashboardPositionSummaryRow
 */

/**
 * @param {any[]|null|undefined} positions
 * @returns {DashboardPositionSummaryRow[]}
 */
export function summarizePositionsForDashboard(positions) {
  const rows = Array.isArray(positions) ? positions : [];
  const out = new Array(rows.length);
  for (let i = 0; i < rows.length; i++) {
    const p = rows[i];
    out[i] = {
      account: String(p?.account || ''),
      dayPnl:  baseDayPnlForPosition(p),
      prevMv:  positionPrevMv(p),
      pnl:     Number(p?.pnl) || 0,
    };
  }
  return out;
}

// ── Aggregation helpers ────────────────────────────────────────────────
// Verbatim extractions of the original 4 consumer blocks' reduction logic
// (minus account filtering, which stays page-specific via `_accountFilter`,
// and minus the holdings leg, which `_todayPnl`/`_startingNav` still add on
// top in the .svelte file). Moved here — rather than left inline in
// +page.svelte — so the SHIPPED aggregation logic is directly importable
// and testable, not re-typed inside a test as a parallel copy that could
// silently drift from the real code.

/**
 * Σ `dayPnl` over `rows` (already account-filtered by the caller), with
 * the original `any` tracking: `any` is true whenever at least one row
 * contributed a finite value — equivalent to `rows.length > 0` since
 * `baseDayPnlForPosition()` always returns a finite number (see this
 * module's own header).
 * @param {DashboardPositionSummaryRow[]} rows
 * @returns {{ dayPnl: number, any: boolean }}
 */
export function sumFilteredDayPnl(rows) {
  let dayPnl = 0;
  let any = false;
  for (const p of rows) {
    const v = p.dayPnl;
    if (Number.isFinite(v)) { dayPnl += v; any = true; }
  }
  return { dayPnl, any };
}

/**
 * Σ `prevMv` over `rows` (already account-filtered by the caller),
 * skipping a `null` prevMv row (never coerced to 0) — `any` is true only
 * when at least one row had a usable (non-null) prevMv.
 * @param {DashboardPositionSummaryRow[]} rows
 * @returns {{ prevMv: number, any: boolean }}
 */
export function sumFilteredPrevMv(rows) {
  let prevMv = 0;
  let any = false;
  for (const p of rows) {
    const v = p.prevMv;
    if (v != null) { prevMv += v; any = true; }
  }
  return { prevMv, any };
}

/**
 * Accumulates `dayPnl`/`pnl` into `byAcct` (mutated in place and
 * returned), keyed by each row's own (raw, non-uppercased) `account` —
 * rows with an empty account are skipped entirely (never bucketed under
 * a synthetic `''` key). `byAcct` is expected to already be seeded with
 * zeroed rows for every known account (`_seedSummaryByAcct` in
 * +page.svelte); a row whose account isn't already a key gets a fresh
 * zeroed entry created on the fly.
 * @param {DashboardPositionSummaryRow[]} rows
 * @param {Record<string, { account: string, day_pnl: number, pnl: number, inv_val: number, cur_val: number }>} byAcct
 * @returns {Record<string, { account: string, day_pnl: number, pnl: number, inv_val: number, cur_val: number }>}
 */
export function accumulateByAccount(rows, byAcct) {
  for (const r of rows) {
    const a = r.account;
    if (!a) continue;
    if (!byAcct[a]) byAcct[a] = { account: a, day_pnl: 0, pnl: 0, inv_val: 0, cur_val: 0 };
    byAcct[a].day_pnl += r.dayPnl;
    byAcct[a].pnl     += r.pnl;
  }
  return byAcct;
}

/**
 * Overrides each row's `pnl` (lifetime) in place with `map[account
 * .toUpperCase()]` when that key is present — otherwise the row's existing
 * `pnl` (e.g. the raw `Σ r.pnl` `accumulateByAccount()` just produced) is
 * left untouched. `byAcct` is mutated in place and returned, matching
 * `accumulateByAccount()`'s own style.
 *
 * `map` is expected to be `portfolioAggregates.livePositionsPnlByAccount`
 * (keyed uppercase, per `nav.js:positionsLifetimePnlByAccount()`) — the
 * SAME per-account lifetime-P&L map NavBreakdown's `_pByAcct.lifetimePnl`
 * and MarketPulse's `positionsSummaryData.pnl` already read, so a caller
 * applying this override can never silently drift from those two surfaces
 * for the same account. A `null`/`undefined` map (no successful poll has
 * landed yet, or the page's own strategy-filter guard chose not to call
 * this at all) is a complete no-op.
 * @param {Record<string, { account: string, day_pnl: number, pnl: number, inv_val: number, cur_val: number }>} byAcct
 * @param {Record<string, number>|null|undefined} map
 * @returns {Record<string, { account: string, day_pnl: number, pnl: number, inv_val: number, cur_val: number }>}
 */
export function overrideLifetimePnlFromMap(byAcct, map) {
  for (const row of Object.values(byAcct)) {
    row.pnl = map?.[String(row.account).toUpperCase()] ?? row.pnl;
  }
  return byAcct;
}

/**
 * Σ `dayPnl` over EVERY row in `rows` (no account filter, no `any`
 * tracking) — the firm-wide live-tail-point feed (`_livePDay`).
 * @param {DashboardPositionSummaryRow[]} rows
 * @returns {number}
 */
export function sumAllDayPnl(rows) {
  let s = 0;
  for (const p of rows) s += Number(p.dayPnl) || 0;
  return s;
}
