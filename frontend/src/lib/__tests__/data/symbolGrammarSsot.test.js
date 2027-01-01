/** #81 / #93: every screen-side symbol parser reads the decomposeSymbol grammar, '&' roots included. */
import { describe, it, expect, afterAll } from 'vitest';
import { rootOf, seedRootMap } from '$lib/data/rootOf.js';
import { resolveWingTradingsymbol } from '$lib/data/spreadGate.js';
import { parseDerivSymbol } from '$lib/data/pulseLoad.js';
import { parseSymbolFallback } from '$lib/data/pulseUnified.js';
import { expiryPnl } from '$lib/data/expiryPnl.js';
import * as grammar from '$lib/data/decomposeSymbol.js';
// @ts-ignore
import rootOfSrc from '../../data/rootOf.js?raw';
// @ts-ignore
import spreadSrc from '../../data/spreadGate.js?raw';
// @ts-ignore
import loadSrc from '../../data/pulseLoad.js?raw';
// @ts-ignore
import unifiedSrc from '../../data/pulseUnified.js?raw';
// @ts-ignore
import pnlSrc from '../../data/expiryPnl.js?raw';
// @ts-ignore
import resolveSrc from '../../data/resolveUnderlying.js?raw';
// @ts-ignore
import spSrc from '../../SymbolPanel.svelte?raw';
// @ts-ignore
import cwSrc from '../../ChartWorkspace.svelte?raw';
// @ts-ignore
import otSrc from '../../order/OrderTicket.svelte?raw';
// @ts-ignore
import ppSrc from '../../PerformancePage.svelte?raw';

afterAll(() => seedRootMap({}, {}));

describe("'&' roots group like any other root", () => {
  it('virtual root', () => {
    seedRootMap({ 'M&M': ['M&M26JUNFUT', 'M&M26JULFUT'] }, {});
    expect(rootOf('M&M26JUNFUT', 'MCX')).toBe('M&M');
    expect(rootOf('m&m26julfut', 'MCX')).toBe('M&M_NEXT');
    expect(rootOf('M&M26JUN3000CE', 'MCX')).toBe('M&M26JUN3000CE');
  });

  it('wing strike', () => {
    expect(resolveWingTradingsymbol('M&M25APR3000CE', 100)).toBe('M&M25APR3100CE');
    expect(resolveWingTradingsymbol('M&MFIN25APR300PE', 20)).toBe('M&MFIN25APR280PE');
  });
});

describe('parsers keep their shapes on the shared grammar', () => {
  it('wing: weekly and non-options', () => {
    expect(resolveWingTradingsymbol('NIFTY2542422000CE', 100)).toBe('NIFTY2542422100CE');
    expect(resolveWingTradingsymbol('NIFTY25APRFUT', 100)).toBeNull();
    expect(resolveWingTradingsymbol('RELIANCE', 100)).toBeNull();
  });

  it('pulse anchor parser', () => {
    expect(parseDerivSymbol('CRUDEOIL26JUN8500PE')).toEqual({ underlying: 'CRUDEOIL', expiry: '2026-06-01', kind: 'PE' });
    expect(parseDerivSymbol('M&M25APRFUT')).toEqual({ underlying: 'M&M', expiry: '2025-04-01', kind: 'FUT' });
    expect(parseDerivSymbol('NIFTY2542422000CE')).toEqual({ underlying: 'NIFTY', expiry: '2025-04-24', kind: 'CE' });
    expect(parseDerivSymbol('RELIANCE')).toBeNull();
    expect(parseDerivSymbol('')).toBeNull();
  });

  it('pulse row fallback stays monthly only', () => {
    expect(parseSymbolFallback('M&M25APR3000CE')).toEqual({ underlying: 'M&M', kind: 'opt', strike: 3000, opt_type: 'CE', expiry: '25APR' });
    expect(parseSymbolFallback('CRUDEOIL26JUNFUT')).toEqual({ underlying: 'CRUDEOIL', kind: 'fut', strike: null, opt_type: null, expiry: '26JUN' });
    expect(parseSymbolFallback('NIFTY2542422000CE').underlying).toBeNull();
    expect(parseSymbolFallback('PRINCEPIPE').underlying).toBeNull();
  });

  it('option strike from the text alone', () => {
    const f = grammar.optionStrikeFromSymbol;
    expect(f('NIFTY26JAN22000CE')).toEqual({ strike: 22000, optType: 'CE' });
    expect(f('NIFTY2542422000PE')).toEqual({ strike: 22000, optType: 'PE' });
    expect(f('BAJAJ-AUTO25APR9000CE')).toEqual({ strike: 9000, optType: 'CE' });
    expect(f('ABC100CE')).toEqual({ strike: 100, optType: 'CE' });
    expect(f('NIFTYNXT5025624400CE')).toBeNull();
    expect(f('RELIANCE')).toBeNull();
    expect(expiryPnl({ symbol: 'M&M25APR3000CE', qty: 2, avg_cost: 10, kind: 'opt' }, 3100)).toBe(180);
  });

  it('ticket lot-reset test keeps its loose shape', () => {
    for (const s of ['NIFTY26JAN22000CE', 'NIFTY2542422000PE', 'M&M26JUNFUT', 'RELIANCE', 'PRINCEPIPE']) {
      expect(grammar.looksLikeContract(s), s).toBe(true);
    }
    expect(grammar.looksLikeContract('INFY')).toBe(false);
    expect(grammar.looksLikeContract('M&M')).toBe(false);
  });

  it('futures helpers', () => {
    expect(grammar.futureRoot('M&M26JUNFUT')).toBe('M&M');
    expect(grammar.futureRoot('M&M26JUN3000CE')).toBeNull();
    expect(grammar.futureMonthKey('GOLD27FEBFUT')).toBe(2701);
    expect(grammar.futureMonthKey('GOLD')).toBe(Infinity);
  });
});

describe('no private copy of the grammar remains in the converted files', () => {
  it('data modules and components', () => {
    const regexCopy = /\[A-Z&?\]\+\??\)\(?\\d\{2\}|_OPT_(?:SYM_RE|MONTHLY_TAIL|WEEKLY_TAIL)|\\d\(\?:CE\|PE(?:\|FUT)?\)\)?\$\/|\(CE\|PE\)\$\/i/;
    for (const [name, src] of Object.entries({ rootOfSrc, spreadSrc, loadSrc, unifiedSrc, pnlSrc, resolveSrc, spSrc, cwSrc, otSrc, ppSrc })) {
      expect(src, name).not.toMatch(regexCopy);
      expect(src, name).not.toMatch(/\/CE\$\|PE\$\|FUT\$\/|\(\?:CE\|PE\|FUT\)\$\//);
    }
  });
});
