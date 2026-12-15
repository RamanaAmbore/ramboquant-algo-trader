import { describe, it, expect } from 'vitest';
import { resolveTicketScope, checkSubmitSymbolAgreement, nextExplicitPick, applyContractPick, swapTab, resolvePickedSymbol, ticketHostContext, checkIndependentSources } from '../order/ticketSymbolScope.js';

const base = {
  hostSymbol: 'GOLDM26DEC125000CE', hostExchange: 'MCX',
  localSymbol: 'GOLDM26DEC125000CE', contextSymbol: 'GOLDM26DEC125000CE',
  activeTab: 'ticket', pickedExchange: '', pickedSymbol: '',
};

describe('resolveTicketScope', () => {
  it('unchanged symbol keeps host exchange and context', () => {
    expect(resolveTicketScope(base)).toEqual({ symbol: 'GOLDM26DEC125000CE', exchange: 'MCX', diverged: false });
  });
  it('in-panel pick of another strike wins over host symbol (incident)', () => {
    const r = resolveTicketScope({ ...base, localSymbol: 'GOLDM26DEC126000CE', contextSymbol: 'GOLDM26DEC126000CE', pickedExchange: 'MCX', pickedSymbol: 'GOLDM26DEC126000CE' });
    expect(r).toEqual({ symbol: 'GOLDM26DEC126000CE', exchange: 'MCX', diverged: true });
  });
  it('host exchange never leaks onto a different picked symbol', () => {
    const r = resolveTicketScope({ ...base, hostExchange: 'NFO', localSymbol: 'RELIANCE', contextSymbol: 'RELIANCE' });
    expect(r.exchange).toBe('');
    expect(r.diverged).toBe(true);
  });
  it('stale picked exchange for another symbol is ignored', () => {
    const r = resolveTicketScope({ ...base, localSymbol: 'INFY', contextSymbol: 'INFY', pickedExchange: 'BSE', pickedSymbol: 'TCS' });
    expect(r.exchange).toBe('');
  });
  it('chain tab (local = root) keeps the ticket on the context contract', () => {
    const r = resolveTicketScope({ ...base, activeTab: 'chain', localSymbol: 'GOLDM' });
    expect(r.symbol).toBe('GOLDM26DEC125000CE');
  });
  it('two successive changes follow the latest', () => {
    const a = resolveTicketScope({ ...base, localSymbol: 'TCS', contextSymbol: 'TCS' });
    const b = resolveTicketScope({ ...base, localSymbol: 'INFY', contextSymbol: 'INFY' });
    expect([a.symbol, b.symbol]).toEqual(['TCS', 'INFY']);
  });
});

describe('checkSubmitSymbolAgreement', () => {
  it('equal symbols ok, case-insensitive', () => {
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'infy', displayedSymbol: 'INFY' }).ok).toBe(true);
  });
  it('different strike refused', () => {
    const r = checkSubmitSymbolAgreement({ payloadSymbol: 'GOLDM26DEC125000CE', displayedSymbol: 'GOLDM26DEC126000CE' });
    expect(r.ok).toBe(false);
  });
  it('bare root resolving to its own contract ok', () => {
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'GOLD26DECFUT', displayedSymbol: 'GOLD' }).ok).toBe(true);
  });
  it('bare root must not match a longer root', () => {
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'GOLDM26DECFUT', displayedSymbol: 'GOLD' }).ok).toBe(false);
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'BANKNIFTY26DECFUT', displayedSymbol: 'NIFTY' }).ok).toBe(false);
  });
  it('no expectation = ok; empty payload refused', () => {
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'X', displayedSymbol: '' }).ok).toBe(true);
    expect(checkSubmitSymbolAgreement({ payloadSymbol: '', displayedSymbol: 'X' }).ok).toBe(false);
  });
});

const parseRoot = (s) => { const m = String(s).toUpperCase().match(/^([A-Z&]+)\d/); return m ? m[1] : String(s).toUpperCase(); };
// Instruments-row stand-in: underlying family per tradingsymbol.
const FAM = { SILVER100DECFUT: 'SILVER100', SILVERM26DECFUT: 'SILVERM', SILVER26DECFUT: 'SILVER',
  GOLD10G26DECFUT: 'GOLD10G', GOLD26DECFUT: 'GOLD', SENSEX5026DECFUT: 'SENSEX50', SENSEX26DEC80000CE: 'SENSEX' };
const rootOf = (s) => FAM[s] ?? null;

describe('checkSubmitSymbolAgreement — exact family via instruments row', () => {
  it('SILVER must not accept SILVER100 / GOLD must not accept GOLD10G / SENSEX must not accept SENSEX50', () => {
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'SILVER100DECFUT', displayedSymbol: 'SILVER', rootOf }).ok).toBe(false);
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'GOLD10G26DECFUT', displayedSymbol: 'GOLD', rootOf }).ok).toBe(false);
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'SENSEX5026DECFUT', displayedSymbol: 'SENSEX', rootOf }).ok).toBe(false);
  });
  it('same family accepted', () => {
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'SILVER26DECFUT', displayedSymbol: 'SILVER', rootOf }).ok).toBe(true);
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'SENSEX26DEC80000CE', displayedSymbol: 'SENSEX', rootOf }).ok).toBe(true);
  });
  it('row missing falls back to the regex', () => {
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'FOO26DECFUT', displayedSymbol: 'FOO', rootOf }).ok).toBe(true);
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'FOOD26DECFUT', displayedSymbol: 'FOO', rootOf }).ok).toBe(false);
  });
  it('dated contract expected => exact equality only', () => {
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'GOLDM26DEC125000CE', displayedSymbol: 'GOLDM26DEC125000CE', rootOf }).ok).toBe(true);
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'GOLDM26DEC125000PE', displayedSymbol: 'GOLDM26DEC125000CE', rootOf }).ok).toBe(false);
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'GOLDM26DEC126000CE', displayedSymbol: 'GOLDM26DEC125000CE', rootOf }).ok).toBe(false);
  });
  it('a throwing rootOf degrades to the regex', () => {
    const bad = () => { throw new Error('x'); };
    expect(checkSubmitSymbolAgreement({ payloadSymbol: 'GOLD26DECFUT', displayedSymbol: 'GOLD', rootOf: bad }).ok).toBe(true);
  });
});

describe('same-root pick on Chain then tab swap (2026-12-15 incident path)', () => {
  const OLD = 'GOLDM26DEC125000CE', NEW = 'GOLDM26DEC126000CE';
  const start = { local: OLD, context: OLD, explicit: OLD };

  it('keeps the NEW contract through Chain -> Ticket', () => {
    let st = swapTab(start, 'chain', parseRoot);
    expect(st.local).toBe('GOLDM');
    st = applyContractPick(st, NEW, 'chain', parseRoot);
    expect(st.context).toBe(NEW);
    st = swapTab(st, 'ticket', parseRoot);
    expect(st.local).toBe(NEW);
    const scope = resolveTicketScope({ hostSymbol: OLD, hostExchange: 'MCX', localSymbol: st.local, contextSymbol: st.context,
      activeTab: 'ticket', pickedExchange: 'MCX', pickedSymbol: NEW });
    expect(scope.symbol).toBe(NEW);
    // The guard's expectation is independent of the scope and equals the pick.
    expect(st.explicit).toBe(NEW);
    expect(checkSubmitSymbolAgreement({ payloadSymbol: scope.symbol, displayedSymbol: st.explicit, rootOf }).ok).toBe(true);
    // ... and would REFUSE an order that still carried the OLD contract.
    expect(checkSubmitSymbolAgreement({ payloadSymbol: OLD, displayedSymbol: st.explicit, rootOf }).ok).toBe(false);
  });
  it('successive picks follow the latest', () => {
    let st = swapTab(start, 'chain', parseRoot);
    st = applyContractPick(st, NEW, 'chain', parseRoot);
    st = applyContractPick(st, 'GOLDM26DEC127000PE', 'chain', parseRoot);
    st = swapTab(st, 'ticket', parseRoot);
    expect(st.local).toBe('GOLDM26DEC127000PE');
    expect(st.explicit).toBe('GOLDM26DEC127000PE');
  });
  it('a bare same-root pick on Chain is a browse and keeps the contract expectation', () => {
    expect(nextExplicitPick(OLD, 'GOLDM', true, parseRoot)).toBe(OLD);
    expect(nextExplicitPick(OLD, 'GOLDM', false, parseRoot)).toBe('GOLDM'); // ticket tab: bare pick is explicit
    expect(nextExplicitPick(OLD, 'SILVER', true, parseRoot)).toBe('SILVER');
  });
  it('different-root contract pick on Chain also updates context', () => {
    const st = applyContractPick(start, 'SILVER26DECFUT', 'chain', parseRoot);
    expect([st.context, st.explicit]).toEqual(['SILVER26DECFUT', 'SILVER26DECFUT']);
  });
});

describe('resolvePickedSymbol — virtual root (A)', () => {
  const map = { SILVER: 'SILVER26DECFUT', GOLD: 'GOLD27FEBFUT', COPPER: 'COPPER26DECFUT' };
  const rv = (v, ex) => (ex === 'MCX' ? (map[v] ?? v) : v);
  it('virtual SILVER/GOLD/COPPER on MCX resolve to a real MCX future, never the bare root', () => {
    for (const root of ['SILVER', 'GOLD', 'COPPER']) {
      const r = resolvePickedSymbol(root, { virtual: true, exchange: 'MCX' }, rv);
      expect(r.symbol).toBe(map[root]);
      expect(r.symbol).toMatch(/\d{2}[A-Z]{3}FUT$/);
      expect(r.exchange).toBe('MCX');
      expect(r.unresolved).toBe(false);
    }
  });
  it('an unresolvable virtual root is flagged, so the ticket blocks', () => {
    const r = resolvePickedSymbol('MCXBULLDEX', { virtual: true, exchange: 'MCX' }, rv);
    expect(r.unresolved).toBe(true);
  });
  it('a non-virtual pick (NSE equity SILVER ETF) is untouched', () => {
    expect(resolvePickedSymbol('SILVER', { virtual: false, exchange: 'NSE' }, rv)).toEqual({ symbol: 'SILVER', exchange: 'NSE', unresolved: false });
  });
});

describe('ticketHostContext — divergence drops host side/qty/price/product (C)', () => {
  const host = { side: 'SELL', qty: 50, product: 'NRML', price: 101.5, trigger: 99 };
  it('un-diverged keeps host context', () => {
    expect(ticketHostContext(false, host)).toEqual(host);
  });
  it('diverged: a close ticket (SELL) never becomes a naked SELL; price/product/qty cleared', () => {
    expect(ticketHostContext(true, host)).toEqual({ side: null, qty: 0, product: undefined, price: undefined, trigger: undefined });
  });
});

describe('checkIndependentSources (D)', () => {
  const A = 'GOLDM26DEC125000CE', B = 'GOLDM26DEC126000CE';
  it('all sources agree', () => {
    expect(checkIndependentSources({ payloadSymbol: B, explicitPick: B, pickerSymbol: B, depthSymbol: B }).ok).toBe(true);
  });
  it('depth last polled a different symbol => refused', () => {
    const r = checkIndependentSources({ payloadSymbol: B, explicitPick: B, pickerSymbol: B, depthSymbol: A });
    expect(r).toMatchObject({ ok: false, source: 'depth' });
  });
  it('picker shows a different contract => refused', () => {
    expect(checkIndependentSources({ payloadSymbol: A, explicitPick: B, pickerSymbol: B }).ok).toBe(false);
    expect(checkIndependentSources({ payloadSymbol: B, explicitPick: B, pickerSymbol: A }).source).toBe('picker');
  });
  it('empty sources are skipped (no depth poll yet)', () => {
    expect(checkIndependentSources({ payloadSymbol: B, explicitPick: B, pickerSymbol: '', depthSymbol: '' }).ok).toBe(true);
  });
});
