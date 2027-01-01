/** #95: one index spot-name map (resolveUnderlying.INDEX_LTP_KEY) feeds every consumer. */
import { describe, it, expect } from 'vitest';
import { INDEX_LTP_KEY, INDEX_NAME_TO_ROOT, KITE_INDEX_QUOTE_KEY_TO_ROOT } from '$lib/data/resolveUnderlying.js';
import { INDEX_TO_UNDERLYING } from '$lib/data/pulseUnified.js';
import { quoteKeyFor, FO_STOCK_UNDERLYINGS } from '$lib/data/indexConstituents.js';
// @ts-ignore
import mpSrc from '../../MarketPulse.svelte?raw';
// @ts-ignore
import cwSrc from '../../ChartWorkspace.svelte?raw';
// @ts-ignore
import pulseSrc from '../../data/pulseUnified.js?raw';
// @ts-ignore
import icSrc from '../../data/indexConstituents.js?raw';

const NAMES = ['NIFTY 50', 'NIFTY BANK', 'NIFTY FIN SERVICE', 'NIFTY MID SELECT', 'SENSEX', 'BANKEX'];

describe('index maps derive from INDEX_LTP_KEY', () => {
  it('reverse map covers every LTP-key row', () => {
    expect(Object.keys(INDEX_NAME_TO_ROOT).sort()).toEqual([...NAMES].sort());
    for (const [root, v] of Object.entries(INDEX_LTP_KEY)) expect(INDEX_NAME_TO_ROOT[v.tradingsymbol]).toBe(root);
  });

  it('ticket/chart map keeps NIFTY NEXT 50 and gains no watch-only aliases', () => {
    expect(KITE_INDEX_QUOTE_KEY_TO_ROOT).toEqual({ ...INDEX_NAME_TO_ROOT, 'NIFTY NEXT 50': 'NIFTYNXT50' });
  });

  it('watched-index map is unchanged', () => {
    expect(INDEX_TO_UNDERLYING).toEqual({
      'NIFTY 50': 'NIFTY', 'NIFTY BANK': 'BANKNIFTY', 'NIFTY FIN SERVICE': 'FINNIFTY',
      'NIFTY IT': 'NIFTYIT', 'NIFTY MID SELECT': 'MIDCPNIFTY', 'NIFTY MIDCAP 100': 'MIDCPNIFTY',
      'NIFTY MIDCAP 50': 'MIDCPNIFTY', 'NIFTY MIDCAP 150': 'MIDCPNIFTY', 'NIFTY NXT 50': 'NIFTYNXT50',
      'NIFTY SMLCAP 100': 'SMALLCAP', 'NIFTY SMLCAP 250': 'SMALLCAP', 'NIFTY SMALLCAP 100': 'SMALLCAP',
      'NIFTY SMALLCAP 50': 'SMALLCAP', 'SENSEX': 'SENSEX', 'BANKEX': 'BANKEX', 'INDIA VIX': 'INDIAVIX',
    });
  });

  it('quote keys: only the BSE indices leave NSE', () => {
    expect(quoteKeyFor('SENSEX')).toBe('BSE:SENSEX');
    expect(quoteKeyFor('BANKEX')).toBe('BSE:BANKEX');
    expect(quoteKeyFor('NIFTY 50')).toBe('NSE:NIFTY 50');
    expect(quoteKeyFor('NIFTY')).toBe('NSE:NIFTY');
    expect(quoteKeyFor('INDIA VIX')).toBe('NSE:INDIA VIX');
    expect(FO_STOCK_UNDERLYINGS.has('SENSEX')).toBe(false);
  });

  it('no consumer keeps its own root <-> spot-name table', () => {
    for (const src of [mpSrc, cwSrc, pulseSrc, icSrc]) {
      expect(src).not.toMatch(/'NIFTY FIN SERVICE':\s*'(?:FINNIFTY|NSE:)|FINNIFTY:\s*'NIFTY FIN SERVICE'/);
    }
  });
});
