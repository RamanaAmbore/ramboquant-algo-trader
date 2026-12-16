/**
 * candidateMetricsSummary.js — single-pass per-leg metrics for the
 * derivatives page's enabled-candidate basket.
 *
 * Perf consolidation (2026-12): derivatives/+page.svelte's `candidatesDayPnl`,
 * `candidatesDayPnlPct`, `candidatesModelDayPnl` and `candidatesExpCostBasis`
 * each independently walked `candidatePositions` at 4Hz (`_throttledTick`)
 * with the IDENTICAL per-leg inclusion filter (`_isLegEnabled(c)` plus the
 * `_includeHoldings`/`kind==='eq'` gate) — `candidatesDayPnl` and
 * `candidatesDayPnlPct` additionally both called the day-P&L accessor
 * (`_candDayPnl`) for the SAME leg independently.
 * `summarizeEnabledCandidates()` computes every per-leg value ONCE per tick;
 * the four `sumEnabled*` reducers below then aggregate from that single
 * pre-filtered array instead of re-walking the source array and
 * re-deriving per-leg values.
 *
 * Pure — takes the leg-accessor functions as parameters so this module has
 * no dependency on the page's own component state or Svelte reactivity, and
 * can be exercised directly in Vitest.
 *
 * NOT used by `_netStrategyCost` (uses a different filter — `kind==='opt'`
 * only, no `_includeHoldings` gate, no `_throttledTick` dependency) or
 * `_legsDayPnlTotal` (reads `_legsTotalsBase`, a different source array
 * entirely) — both stay their own independent derived in the page.
 */

/**
 * @typedef {{ dayPnl: number, prevMvAbs: number, costBasisAbs: number, model: number|null, openFno?: boolean }} CandidateMetricsRow
 */

/**
 * @param {any[]|null|undefined} candidates
 * @param {{
 *   isLegEnabled: (c: any) => boolean,
 *   includeHoldings: boolean,
 *   dayPnlFor: (c: any) => number,
 *   modelDayPnlFor: (c: any) => number|null,
 * }} opts
 * @returns {CandidateMetricsRow[]}
 */
export function summarizeEnabledCandidates(candidates, opts) {
  const { isLegEnabled, includeHoldings, dayPnlFor, modelDayPnlFor } = opts;
  const rows = Array.isArray(candidates) ? candidates : [];
  const out = [];
  for (const c of rows) {
    if (!isLegEnabled(c)) continue;
    if (!includeHoldings && c.kind === 'eq') continue;
    const prevClose = Number(c?.prev_close) || 0;
    const qty       = Number(c?.qty) || 0;
    const avgCost   = Number(c?.avg_cost) || 0;
    out.push({
      dayPnl:       dayPnlFor(c),
      prevMvAbs:    Math.abs(prevClose * qty),
      costBasisAbs: Math.abs(avgCost * qty),
      model:        modelDayPnlFor(c),
      // An OPEN F&O leg (opt/fut, qty != 0) — see sumEnabledModelDayPnl.
      openFno:      (c?.kind === 'opt' || c?.kind === 'fut') && qty !== 0,
    });
  }
  return out;
}

/**
 * Σ `dayPnl` over `rows`, or `fallback` when `rows` is empty (the
 * sticky-last-value gap while `candidatePositions` is briefly empty
 * during a 5s poll refresh).
 * @param {CandidateMetricsRow[]} rows
 * @param {number|null} fallback
 * @returns {number|null}
 */
export function sumEnabledDayPnl(rows, fallback) {
  if (!rows.length) return fallback;
  let s = 0;
  for (const r of rows) s += r.dayPnl;
  return s;
}

/**
 * Σ `dayPnl` ÷ Σ `|prevMvAbs|`, via the caller-supplied `dayChangePct`
 * helper, or `fallback` when `rows` is empty.
 * @param {CandidateMetricsRow[]} rows
 * @param {(dayPnl: number, prevMv: number) => number|null} dayChangePct
 * @param {number|null} fallback
 * @returns {number|null}
 */
export function sumEnabledDayPnlPct(rows, dayChangePct, fallback) {
  if (!rows.length) return fallback;
  let daySum = 0, mvSum = 0;
  for (const r of rows) { daySum += r.dayPnl; mvSum += r.prevMvAbs; }
  return dayChangePct(daySum, mvSum);
}

/**
 * Σ `model` over `rows`, skipping a non-finite/null contribution (never
 * coerced to 0), or `fallback` when `rows` is empty. Returns `null`
 * (never a fabricated 0) when every row's `model` is null/non-finite.
 * @param {CandidateMetricsRow[]} rows
 * @param {number|null} fallback
 * @returns {number|null}
 */
export function sumEnabledModelDayPnl(rows, fallback) {
  if (!rows.length) return fallback;
  let s = /** @type {number|null} */ (null);
  for (const r of rows) {
    const v = r.model;
    if (typeof v === 'number' && Number.isFinite(v)) s = (s ?? 0) + v;
    // 2026-12-16: an enabled OPEN F&O leg with no model value makes the
    // total unknowable — hide it (null) rather than show a partial sum
    // under the "Day Mdl P&L" label.
    else if (r.openFno) return null;
  }
  return s;
}

/**
 * Σ `costBasisAbs` over `rows`, or `fallback` when `rows` is empty.
 * @param {CandidateMetricsRow[]} rows
 * @param {number|null} fallback
 * @returns {number|null}
 */
export function sumEnabledCostBasis(rows, fallback) {
  if (!rows.length) return fallback;
  let s = 0;
  for (const r of rows) s += r.costBasisAbs;
  return s;
}
