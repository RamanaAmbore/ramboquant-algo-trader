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
import dashboardPositionsSummarySrc from '../../data/dashboardPositionsSummary.js?raw';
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
    // 2026-12 perf consolidation moved the per-row `positionPrevMv(p)` call
    // out of `_startingNav` and into the shared single-pass helper
    // (`dashboardPositionsSummary.js:summarizePositionsForDashboard`, which
    // `_positionsSummarized` calls) so it's computed once per row instead
    // of independently inside 3+ separate loops. `_startingNav` itself now
    // reads the precomputed `p.prevMv` field. The regression this test
    // guards against — a revert to the old `Math.abs(avg_cost × qty)`
    // cost-basis formula — is checked in both places: the shared helper
    // (where `positionPrevMv` is actually called) and `_startingNav`'s own
    // block (which must read `p.prevMv`, not re-derive it, and must still
    // call `holdingPrevMv(h)` for the holdings leg).
    expect(dashboardPositionsSummarySrc).toMatch(/positionPrevMv\(p\)/);
    expect(dashboardPositionsSummarySrc).not.toMatch(/Math\.abs\(Number\(p\.average_price\) \* Number\(p\.quantity\)\)/);

    const start = dashboardSrc.indexOf('const _startingNav = $derived.by(() => {');
    expect(start).toBeGreaterThan(-1);
    const end = dashboardSrc.indexOf('\n  });', start);
    const block = dashboardSrc.slice(start, end);
    expect(block).toMatch(/sumFilteredPrevMv\(/);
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

  // 2026-12-14 fix: `_positionsSummary`'s per-account `pnl` used to be the
  // raw `Σ r.pnl` just `accumulateByAccount()`'d above — an independent
  // re-derivation from this card's own filtered row subset, the SAME
  // per-account/firm-wide mismatch risk already fixed for NavBreakdown's
  // P-slot "P&L" column and MarketPulse's Positions Summary `pnl` (both
  // above). Now it reads the identical `portfolioAggregates.
  // livePositionsPnlByAccount` map those two surfaces already read, gated
  // on the same `$selectedStrategyId == null` identity precondition the
  // sibling `_holdingsSummary` override (tested above) already uses.
  it('_positionsSummary row.pnl override delegates to overrideLifetimePnlFromMap, gated on $selectedStrategyId == null', () => {
    const start = dashboardSrc.indexOf('const _positionsSummary = $derived.by(() => {');
    expect(start, '_positionsSummary block not found').toBeGreaterThan(-1);
    const end = dashboardSrc.indexOf('\n  });', start);
    const block = dashboardSrc.slice(start, end);
    expect(block, 'overrideLifetimePnlFromMap call must sit inside a $selectedStrategyId == null guard').toMatch(
      /if \(\$selectedStrategyId == null\)\s*\{\s*overrideLifetimePnlFromMap\(byAcct, portfolioAggregates\.livePositionsPnlByAccount\);/
    );
    // accumulateByAccount still seeds day_pnl / the initial pnl accumulation
    // — the override only runs AFTER it, not instead of it.
    expect(block).toMatch(/accumulateByAccount\(_accountFilter\(_positionsSummarized, _eqAccounts\), byAcct\);/);
  });

  it('overrideLifetimePnlFromMap is imported from the shared dashboardPositionsSummary.js module, not re-implemented inline', () => {
    expect(dashboardSrc).toMatch(/overrideLifetimePnlFromMap,?\s*\n?\s*\} from '\$lib\/data\/dashboardPositionsSummary\.js';/);
    expect(dashboardPositionsSummarySrc).toMatch(/export function overrideLifetimePnlFromMap\(byAcct, map\) \{/);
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
  it('positionsTotalsRow (positionsTotals.js) sums positionPrevMv(r), not the old cur_val-minus-day_change algebra', () => {
    const src = positionsTotalsSrc;
    expect(src).toMatch(/const prevVal = rows\.reduce\(\(s, r\) => s \+ \(positionPrevMv\(r\) \?\? 0\), 0\);/);
    expect(src).not.toMatch(/total_cur_val - total_day_change/);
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
    expect(block).toMatch(/Number\(r\._cur_val_fallback \|\| 0\)/);
  });

  it('positionsSummaryData sources day_prev_val from portfolioAggregates.prevMvByAccount', () => {
    // Moved (no behaviour change) to pulseDerivations.js buildPositionsSummaryRows;
    // MarketPulse still owns the $derived and hands portfolioAggregates in.
    expect(marketPulseSrc).toMatch(/const positionsSummaryData = \$derived\.by\(\(\) => \{[\s\S]*?portfolioAggregates,/);
    const start = pulseDerivationsSrc.indexOf('export function buildPositionsSummaryRows(');
    expect(start).toBeGreaterThan(-1);
    const end = pulseDerivationsSrc.indexOf('\n}', start);
    const block = pulseDerivationsSrc.slice(start, end);
    expect(block).toMatch(/portfolioAggregates\.prevMvByAccount\?\.\[acctKey\]/);
  });

  it('currency-switch effect reads visibility flags as tracked deps, before untrack()', () => {
    const idx = marketPulseSrc.indexOf('currencyStore.version;\n    const _pinnedVisible');
    expect(idx).toBeGreaterThan(-1);
  });

  // 2026-12-14 fix: positionsSummaryData's `pnl` field used to pass
  // through the backend's own `r.pnl` unchanged — an independent source
  // from the store-sourced `day_pnl` in the same row, risking the exact
  // per-account/TOTAL mismatch the day_pnl re-sourcing fix (above) already
  // eliminated for that field. Now both the per-account and TOTAL branches
  // read portfolioStore's own map/scalar pair.
  it('positionsSummaryData sources pnl (lifetime) from portfolioAggregates.livePositionsPnl/ByAccount, not a backend r.pnl pass-through', () => {
    // Moved (no behaviour change) to pulseDerivations.js buildPositionsSummaryRows;
    // MarketPulse still owns the $derived and hands portfolioAggregates in.
    expect(marketPulseSrc).toMatch(/const positionsSummaryData = \$derived\.by\(\(\) => \{[\s\S]*?portfolioAggregates,/);
    const start = pulseDerivationsSrc.indexOf('export function buildPositionsSummaryRows(');
    expect(start).toBeGreaterThan(-1);
    const end = pulseDerivationsSrc.indexOf('\n}', start);
    const block = pulseDerivationsSrc.slice(start, end);
    expect(block).toMatch(/portfolioAggregates\.livePositionsPnl \?\? 0/);
    expect(block).toMatch(/portfolioAggregates\.livePositionsPnlByAccount\?\.\[acctKey\]/);
    expect(block).not.toMatch(/pnl:\s*Number\(r\.pnl\)\s*\|\|\s*0/);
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
