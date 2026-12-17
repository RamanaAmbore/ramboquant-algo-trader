/**
 * Source guards for the 2026-12 derivation/SSOT audit fixes whose behaviour is
 * only observable inside a mounted component. Each asserts the shipped
 * source reads the shared helper/signal rather than a hand-rolled copy.
 */
import { describe, it, expect } from 'vitest';
// @ts-ignore
import mpSrc from '../../MarketPulse.svelte?raw';
// @ts-ignore
import ocSrc from '../../order/OrderCard.svelte?raw';
// @ts-ignore
import dashSrc from '../../../routes/(algo)/dashboard/+page.svelte?raw';

describe('instruments-cache reads in $derived track $instrumentsCacheVersion', () => {
  it('MarketPulse _underlyingsWithActivePositions', () => {
    const i = mpSrc.indexOf('const _underlyingsWithActivePositions = $derived.by');
    expect(i).toBeGreaterThan(0);
    expect(mpSrc.slice(i, i + 700)).toContain('$instrumentsCacheVersion');
  });
  it('OrderCard _qv', () => {
    const i = ocSrc.indexOf('const _qv = $derived.by');
    expect(i).toBeGreaterThan(0);
    expect(ocSrc.slice(i, i + 500)).toContain('$instrumentsCacheVersion');
  });
});

describe('dashboard day-change % comes from symbolStore, never a raw ohlc.close', () => {
  it('no ohlc.close recompute remains; reads liveSnap/getSnapshot day_change_pct', () => {
    expect(dashSrc).not.toMatch(/q\.ohlc|\.ohlc\?\.close|\(ltp - close\) \/ close/);
    expect(dashSrc).toContain('day_change_pct');
    expect(dashSrc).toContain('publishPulseQuotes');
    expect(dashSrc).toContain('liveSnap(');
  });
});

// @ts-ignore
import plSrc from '../../derivatives/pageLoad.js?raw';
// @ts-ignore
import spSrc from '../../SymbolPanel.svelte?raw';
// @ts-ignore
import cwSrc from '../../ChartWorkspace.svelte?raw';
// @ts-ignore
import derivSrc from '../../../routes/(algo)/admin/derivatives/+page.svelte?raw';
import { isOptionSymbol, isFutureSymbol } from '$lib/data/decomposeSymbol.js';

const stripComments = (/** @type {string} */ s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/.*$/gm, '$1');

describe('no bare CE/PE/FUT suffix regex classifies a symbol', () => {
  for (const [name, src] of [['pageLoad.js', plSrc], ['SymbolPanel', spSrc], ['ChartWorkspace', cwSrc], ['derivatives page', derivSrc], ['MarketPulse', mpSrc]]) {
    it(name, () => {
      const code = stripComments(src);
      expect(code).not.toMatch(/\/\(CE\|PE\)\$\/|\/FUT\$\/|\/CE\$\/|\/PE\$\/\.test|endsWith\('FUT'\)/);
    });
  }
  it('classifier semantics', () => {
    expect(isOptionSymbol('RELIANCE')).toBe(false);
    expect(isFutureSymbol('NIFTY26DECFUT')).toBe(true);
  });
});

// @ts-ignore
import otSrc from '../../order/OrderTicket.svelte?raw';
// @ts-ignore
import ncSrc from '../../NavCard.svelte?raw';
// @ts-ignore
import nbSrc from '../../NavBreakdown.svelte?raw';

describe('2026-12 derivation audit — remaining source guards', () => {
  it('OrderTicket DTE uses the exchange-aware close, not a flat 15:30', () => {
    const i = otSrc.indexOf('const _dte = $derived.by');
    const blk = otSrc.slice(i, i + 1800);
    expect(blk).toContain('resolveExpiryCloseDateTime(');
    expect(blk).not.toContain("T15:30:00+05:30");
  });
  it('NavCard day-change % is null (never 0) without a NAV basis', () => {
    expect(ncSrc).toMatch(/shareDayPct = \$derived\(shareNav > 0 \? \(shareDayPnl \/ shareNav \* 100\) : null\)/);
    expect(ncSrc).toContain('function pctLabel');
    expect(ncSrc).not.toContain('Math.abs(firmDayPct ?? 0)');
  });
  it('NavBreakdown holdings Value has no local market-value re-derivation', () => {
    const i = nbSrc.indexOf('const _hByAcct = $derived.by');
    const blk = nbSrc.slice(i, i + 1500);
    expect(blk).toContain('liveHoldingsValueByAccount?.[key] ?? null');
    expect(blk).not.toContain('liveSnap(');
    expect(blk).not.toContain('last_price');
  });
  it('derivatives _netStrategyCost reads legCost, not a private avg_cost ?? 0', () => {
    const i = derivSrc.indexOf('const _netStrategyCost = $derived.by');
    const blk = derivSrc.slice(i, i + 900);
    expect(blk).toContain('legCost(c, legAnalyticsBySymbol[c.symbol])');
    expect(blk).not.toContain('Number(c.avg_cost ?? 0)');
  });
});
