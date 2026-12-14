/**
 * wave2ConsolidationSourceGrep.test.js — source-grep regression pins for
 * the 2026-12 Wave 2 fixes that don't have their own dedicated unit test
 * (fixes already covered by direct pure-function tests — nav.test.js,
 * fundsAggregate.test.js, derivativesMath.test.js, portfolioStore.test.js —
 * are not re-pinned here).
 *
 * These are plain `.svelte` component source files, not importable under
 * Vitest (no svelte-compiler plugin registered) — the established `?raw`
 * source-grep convention (lastRefreshAtMarketGate.test.js,
 * performancePageFillWatchBackstop.test.js, portfolioStore.test.js's own
 * R4a block) is used throughout.
 */
import { describe, it, expect } from 'vitest';
// @ts-ignore
import dashboardSrc from '../../../routes/(algo)/dashboard/+page.svelte?raw';
// @ts-ignore
import navBreakdownSrc from '../../NavBreakdown.svelte?raw';
// @ts-ignore
import performancePageSrc from '../../PerformancePage.svelte?raw';
// @ts-ignore
import marketPulseSrc from '../../MarketPulse.svelte?raw';

describe('dashboard/+page.svelte — Wave 2 Fix 5 strategy-filter guard', () => {
  it('row.pnl override is gated on $selectedStrategyId == null (never applied under an active strategy filter)', () => {
    const start = dashboardSrc.indexOf('const _holdingsSummary = $derived.by(() => {');
    expect(start, '_holdingsSummary block not found').toBeGreaterThan(-1);
    const end = dashboardSrc.indexOf('\n  });', start);
    const block = dashboardSrc.slice(start, end);
    expect(block, 'liveHoldingsTotalByAccount override must sit inside a $selectedStrategyId == null guard').toMatch(
      /if \(\$selectedStrategyId == null\)\s*\{\s*row\.pnl = portfolioAggregates\.liveHoldingsTotalByAccount/
    );
  });

  it('_margins / util_pct dead code is gone (Wave 2 Fix 9)', () => {
    expect(dashboardSrc).not.toMatch(/const _margins = \$derived/);
    expect(dashboardSrc).not.toMatch(/util_pct:/);
  });

  it('_startingNav uses positionPrevMv/holdingPrevMv, not the old cost-basis formula (Wave 2 Fix 7)', () => {
    const start = dashboardSrc.indexOf('const _startingNav = $derived.by(() => {');
    expect(start).toBeGreaterThan(-1);
    const end = dashboardSrc.indexOf('\n  });', start);
    const block = dashboardSrc.slice(start, end);
    expect(block).toMatch(/positionPrevMv\(p\)/);
    expect(block).toMatch(/holdingPrevMv\(h\)/);
    expect(block).not.toMatch(/Math\.abs\(Number\(p\.average_price\) \* Number\(p\.quantity\)\)/);
  });

  it('_todayPct guards the null numerator explicitly before calling dayChangePct', () => {
    const start = dashboardSrc.indexOf('const _todayPct = $derived(');
    expect(start).toBeGreaterThan(-1);
    const end = dashboardSrc.indexOf(');', start) + 2;
    const block = dashboardSrc.slice(start, end);
    expect(block).toMatch(/_todayPnl != null \? dayChangePct\(_todayPnl, _startingNav\) : null/);
  });
});

describe('NavBreakdown.svelte — Wave 2 Fix 8/9 shared-helper reads', () => {
  it('_mByAcct/_cByAcct read liveCashOf(f), not a hand-copied !==0 ternary', () => {
    expect(navBreakdownSrc).toMatch(/const liveCash\s*=\s*liveCashOf\(f\);/);
    expect(navBreakdownSrc.match(/const liveCash\s*=\s*liveCashOf\(f\);/g)?.length).toBe(2);
  });

  it('_mByAcct/_mTotal read fundsRowUtilPct(f), not a hand-copied 0-1 fraction', () => {
    expect(navBreakdownSrc).toMatch(/const utilPct\s*=\s*fundsRowUtilPct\(f\);/);
    expect(navBreakdownSrc).toMatch(/const utilPct\s*=\s*fundsRowUtilPct\(\{\s*avail_margin:\s*availMargin,\s*used_margin:\s*usedMargin\s*\}\);/);
  });

  it('_hByAcct reads portfolioAggregates.liveHoldingsValueByAccount / liveHoldingsTotalByAccount', () => {
    expect(navBreakdownSrc).toMatch(/portfolioAggregates\.liveHoldingsValueByAccount\?\.\[key\]/);
    expect(navBreakdownSrc).toMatch(/portfolioAggregates\.liveHoldingsTotalByAccount\?\.\[key\]/);
  });

  it('_cByAcct reads portfolioAggregates.longOptionsCashPaidByAccount, not a bare endsWith classifier', () => {
    expect(navBreakdownSrc).toMatch(/portfolioAggregates\.longOptionsCashPaidByAccount\?\.\[acct\.toUpperCase\(\)\]/);
    expect(navBreakdownSrc).not.toMatch(/tradingsymbol \?\? ''\)\.endsWith\('CE'\)/);
  });
});

describe('PerformancePage.svelte — Wave 2 Fix 6 shared denominator', () => {
  it('makePositionsTotals sums positionPrevMv(r), not the old cur_val-minus-day_change algebra', () => {
    const start = performancePageSrc.indexOf('function makePositionsTotals(rows) {');
    expect(start).toBeGreaterThan(-1);
    const end = performancePageSrc.indexOf('\n  }', start);
    const block = performancePageSrc.slice(start, end);
    expect(block).toMatch(/const total_prev_val = rows\.reduce\(\(s, r\) => s \+ \(positionPrevMv\(r\) \?\? 0\), 0\);/);
    expect(block).not.toMatch(/total_cur_val - total_day_change/);
  });
});

describe('MarketPulse.svelte — Wave 2 Fix 3/4/6 shared-helper reads', () => {
  it('longOptCashByAccount reads portfolioAggregates.longOptionsCashPaidByAccount', () => {
    expect(marketPulseSrc).toMatch(/portfolioAggregates\.longOptionsCashPaidByAccount \?\? \{\}/);
  });

  it('subtotals.hCurVal falls back to the row\'s own _cur_val_fallback accumulator, never a bare 0', () => {
    const start = marketPulseSrc.indexOf('const subtotals = $derived.by(() => {');
    expect(start).toBeGreaterThan(-1);
    const end = marketPulseSrc.indexOf('\n    return { hDayPnl', start);
    const block = marketPulseSrc.slice(start, end);
    expect(block).toMatch(/Number\(r\._cur_val_fallback \|\| 0\)/);
  });

  it('positionsSummaryData sources day_prev_val from portfolioAggregates.prevMvByAccount', () => {
    const start = marketPulseSrc.indexOf('const positionsSummaryData = $derived.by(() => {');
    expect(start).toBeGreaterThan(-1);
    const end = marketPulseSrc.indexOf('\n  });', start);
    const block = marketPulseSrc.slice(start, end);
    expect(block).toMatch(/portfolioAggregates\.prevMvByAccount\?\.\[acctKey\]/);
  });

  it('currency-switch effect reads visibility flags as tracked deps, before untrack()', () => {
    const idx = marketPulseSrc.indexOf('currencyStore.version;\n    const _pinnedVisible');
    expect(idx).toBeGreaterThan(-1);
  });
});
