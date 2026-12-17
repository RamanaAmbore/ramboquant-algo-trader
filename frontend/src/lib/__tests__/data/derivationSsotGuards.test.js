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
