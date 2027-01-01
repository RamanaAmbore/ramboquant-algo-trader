/** #99: screen intervals that mirror a backend value are checked against the backend source. */
// @ts-ignore
import { readFileSync } from 'node:fs';
// @ts-ignore
import { fileURLToPath } from 'node:url';
import { describe, it, expect } from 'vitest';
import { STRATEGY_REFRESH_MS } from '$lib/data/cadence.js';
// @ts-ignore
import pulseSrc from '$lib/MarketPulse.svelte?raw';
// @ts-ignore
import derivSrc from '../../../routes/(algo)/admin/derivatives/+page.svelte?raw';
// @ts-ignore
import storesSrc from '$lib/data/marketDataStores.svelte.js?raw';

const backend = (/** @type {string} */ f) =>
  readFileSync(fileURLToPath(new URL(`../../../../../backend/shared/helpers/${f}`, import.meta.url)), 'utf8');
const num = (/** @type {string} */ src, /** @type {RegExp} */ re) => Number(String(src.match(re)?.[1]).replace(/_/g, ''));

const cadence = backend('cadence.py');
const settings = backend('settings.py');

describe('screen intervals match the backend', () => {
  it('the strategy refresh equals the analytics cache TTL', () => {
    expect(STRATEGY_REFRESH_MS).toBe(num(cadence, /^STRATEGY_ANALYTICS_TTL_S = (\d+)/m) * 1000);
  });
  it('the pulse tick seed is derived from the same TTL', () => {
    expect(settings).toMatch(/"pulse\.tick_interval_ms",\s+"int", STRATEGY_ANALYTICS_TTL_S \* 1000,/);
  });
  it('the book poller default matches it', () => {
    expect(num(storesSrc, /let _bookForegroundMs = ([\d_]+);/)).toBe(STRATEGY_REFRESH_MS);
  });
  it('the fill-watch backstop default matches the polling.slow_ms seed', () => {
    const seed = num(settings, /"polling\.slow_ms", "int", (\d+)/);
    expect(num(storesSrc, /let _fillWatchIntervalMs = ([\d_]+);/)).toBe(seed);
  });
  it('Pulse and the derivatives page read the shared constant, not a literal', () => {
    expect(pulseSrc).toContain('let _tickMs = STRATEGY_REFRESH_MS;');
    expect(derivSrc).toContain('const _STRAT_REFRESH_MS = STRATEGY_REFRESH_MS;');
    expect(derivSrc).toContain('marketAwareInterval(loadStrategy, _STRAT_REFRESH_MS)');
  });
});
