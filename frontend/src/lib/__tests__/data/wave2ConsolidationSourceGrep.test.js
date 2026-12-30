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
import bookRowsSrc from '../../data/bookRows.js?raw';
// @ts-ignore
import navBreakdownSrc from '../../NavBreakdown.svelte?raw';
// @ts-ignore
import performancePageSrc from '../../PerformancePage.svelte?raw';
// @ts-ignore
import marketPulseSrc from '../../MarketPulse.svelte?raw';
import pulseDerivationsSrc from '../../data/pulseDerivations.js?raw';
import pulseCellRenderersSrc from '../../data/pulseCellRenderers.js?raw';
// @ts-ignore
import positionsTotalsSrc from '../../data/positionsTotals.js?raw';

describe('dashboard/+page.svelte — summaries and hero come from the book selector', () => {
  it('summary rows are totalsBy over the selected store rows, no lifetime override', () => {
    expect(dashboardSrc).toMatch(/totalsBy\(kept/);
    expect(dashboardSrc).not.toMatch(/row\.pnl = portfolioAggregates/);
    expect(dashboardSrc).not.toMatch(/overrideLifetimePnlFromMap|dashboardPositionsSummary/);
  });

  it('_margins / util_pct dead code is gone (Wave 2 Fix 9)', () => {
    expect(dashboardSrc).not.toMatch(/const _margins = \$derived/);
    expect(dashboardSrc).not.toMatch(/util_pct:/);
  });

  it('hero previous value is the selector prev_mv, not a cost-basis formula', () => {
    expect(dashboardSrc).toMatch(/const _startingNav = \$derived\(_heroTotals\.prev_mv > 0 \? _heroTotals\.prev_mv : null\);/);
    expect(dashboardSrc).not.toMatch(/Math\.abs\(Number\(p\.average_price\) \* Number\(p\.quantity\)\)/);
    expect(bookRowsSrc).toMatch(/positionPrevMv\(r\)/);
    expect(bookRowsSrc).toMatch(/holdingPrevMv\(h\)/);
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

  // 2026-12-14 fix: _pByAcct's lifetimePnl used to be an independent
  // `rows.reduce((s, p) => s + Number(p.pnl ?? 0), 0)` re-derivation over
  // this popup's own filtered row subset — now it reads the SAME
  // portfolioAggregates map the firm-wide P pill slot 2 total sums from.
  it('_pByAcct.lifetimePnl reads portfolioAggregates.livePositionsPnlByAccount, not a local reduce over rows', () => {
    expect(navBreakdownSrc).toMatch(/portfolioAggregates\.livePositionsPnlByAccount\?\.\[acctKey\]/);
    expect(navBreakdownSrc).not.toMatch(/rows\.reduce\(\(s, p\) => s \+ Number\(p\.pnl \?\? 0\), 0\)/);
  });

  // 2026-12-14 fix: a fallback-sourced Expiry P&L (resolveExpiryPnlForAccount's
  // isFallback=true) must be visibly marked, never shown identically to the
  // real lognormal projection.
  it('expiry column valueFormatter appends a trailing * marker when expiryIsFallback is true', () => {
    expect(navBreakdownSrc).toMatch(/resolveExpiryPnlForAccount\(acct, expiryByAcct, _expiryFallback\)/);
    expect(navBreakdownSrc).toMatch(/p\.data\?\.expiryIsFallback\)\s*\?\s*`\$\{txt\}\*`\s*:\s*txt/);
  });
});

describe('PerformancePage.svelte — Wave 2 Fix 6 shared denominator', () => {
  it('positionsTotalsRow (positionsTotals.js) sums the selector rows, not the old cur_val-minus-day_change algebra', () => {
    expect(positionsTotalsSrc).toMatch(/sumRows\(rows\)/);
    expect(bookRowsSrc).toMatch(/prev_mv/);
    expect(positionsTotalsSrc).not.toMatch(/total_cur_val - total_day_change/);
    expect(performancePageSrc).toContain('positionsTotalsRow(');
    expect(performancePageSrc).not.toContain('function makePositionsTotals');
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
    // #187: the fallback lives in bookRows.holdingRowValue (behaviour in bookRows.test.js).
    expect(block).toMatch(/hCurVal \+= holdingRowValue\(r, Number\(r\.ltp\) \|\| 0\)/);
  });

  it('summary grids are summaryRows over the store rows (same rows as the grids)', () => {
    expect(marketPulseSrc).toMatch(/summaryRows\(portfolioStore\.positions\.rows/);
    expect(marketPulseSrc).toMatch(/summaryRows\(portfolioStore\.holdings\.rows/);
    expect(pulseDerivationsSrc).not.toMatch(/buildPositionsSummaryRows|buildHoldingsSummaryRows/);
  });

  it('currency-switch effect reads visibility flags as tracked deps, before untrack()', () => {
    const idx = marketPulseSrc.indexOf('currencyStore.version;\n    const _pinnedVisible');
    expect(idx).toBeGreaterThan(-1);
  });

  // 2026-12-14 fix (watchlist/movers SSOT sweep): sparkRenderer's live-tail
  // override used to look up `_liveLtpSnap[sym]` with the row's bare
  // `tradingsymbol` only. For an MCX mover row (bare commodity root, e.g.
  // "CRUDEOIL") that silently never picked up a genuine live SSE tick —
  // ticks land on the resolved front-month contract key (`quote_symbol`),
  // the SAME key mkResolveCellLtp (pulseColumns.js) already prefers for
  // that row's own LTP cell. Now resolved via the same quote_symbol-first
  // lookup, so the sparkline tail and the LTP cell can no longer disagree
  // for the same row.
  it('sparkRenderer resolves the live-tail override via row.quote_symbol before the bare tradingsymbol', () => {
    // Moved (no behaviour change) to pulseCellRenderers.js buildSparkHtml.
    const start = pulseCellRenderersSrc.indexOf('export function buildSparkHtml(');
    expect(start, 'buildSparkHtml not found').toBeGreaterThan(-1);
    const end = pulseCellRenderersSrc.indexOf('\n}', start);
    const block = pulseCellRenderersSrc.slice(start, end);
    expect(block).toMatch(/const quoteSym = row\.quote_symbol \? String\(row\.quote_symbol\)\.toUpperCase\(\) : null;/);
    expect(block).toMatch(/const liveTail = \(quoteSym && _liveLtpSnap\[quoteSym\] > 0\) \? _liveLtpSnap\[quoteSym\] : _liveLtpSnap\[sym\];/);
    expect(block).not.toMatch(/const liveTail = _liveLtpSnap\[sym\];/);
  });
});
