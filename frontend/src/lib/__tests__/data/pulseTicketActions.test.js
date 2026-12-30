import { describe, it, expect, vi, beforeEach } from 'vitest';
vi.mock('$lib/data/portfolioStore.svelte.js', () => ({ portfolioStore: { positions: { rows: [] } } }));
vi.mock('$lib/api', () => ({ fetchBrokerOrder: vi.fn() }));
vi.mock('$lib/account', () => ({ setAccountColorRank: vi.fn(), isRealAcct: (a) => !!a && a !== 'TOTAL' }));
import { createPulseTicketActions } from '../../data/pulseTicketActions.js';

function mk(over = {}) {
  let realAccounts = over.realAccounts ?? ['AC1'];
  let instr = over.getInstrument === undefined ? (s) => ({ ls: 75, e: 'NFO', s }) : over.getInstrument;
  let fnf = over.findNearestFuture ?? null;
  const openTicket = vi.fn();
  const fetchAccounts = over.fetchAccounts ?? vi.fn(async () => ({ accounts: [{ account_id: 'ZZ1' }, { account_id: '' }] }));
  const api = createPulseTicketActions({
    getInstrument: () => instr,
    getFindNearestFuture: () => fnf,
    getInstrumentsReady: () => Promise.resolve(),
    getRealAccounts: () => realAccounts,
    setRealAccounts: (a) => { realAccounts = a; },
    fetchAccounts, openTicket,
  });
  return { api, openTicket, fetchAccounts, get realAccounts() { return realAccounts; },
           setInstr: (f) => { instr = f; }, setFnf: (f) => { fnf = f; } };
}

describe('createPulseTicketActions', () => {
  it('computes side from signed position qty', () => {
    const { api } = mk();
    expect(api._computeTicketSide({ src: { p: 1 }, qty_pos: 5 })).toBe('SELL');
    expect(api._computeTicketSide({ src: { p: 1 }, qty_pos: -5 })).toBe('BUY');
    expect(api._computeTicketSide({ src: {}, qty_pos: 5 })).toBe('BUY');
  });

  it('lazy-loads real accounts once and only when empty', async () => {
    const m = mk({ realAccounts: [] });
    await m.api._ensureRealAccountsLoaded();
    expect(m.realAccounts).toEqual(['ZZ1']);
    await m.api._ensureRealAccountsLoaded();
    expect(m.fetchAccounts).toHaveBeenCalledTimes(1);
  });

  it('close click on a long position opens a SELL close ticket sized to the position', async () => {
    const m = mk();
    await m.api._openTicketFromRow({
      tradingsymbol: 'RELIANCE', exchange: 'NSE', account: 'AC1', src: { p: 1 }, qty_pos: 10, product: 'CNC',
    });
    expect(m.openTicket).toHaveBeenCalledTimes(1);
    const p = m.openTicket.mock.calls[0][0];
    expect(p).toMatchObject({ side: 'SELL', action: 'close', currentQty: 10, qty: 10, lotSize: 75, account: 'AC1', accounts: ['AC1'] });
  });

  it('row without a position opens a fresh BUY/open ticket at one lot', async () => {
    const m = mk();
    await m.api._openTicketGeneric({ tradingsymbol: 'TCS', exchange: 'NSE', account: 'TOTAL', src: {} });
    const p = m.openTicket.mock.calls[0][0];
    expect(p).toMatchObject({ side: 'BUY', action: 'open', qty: 75, currentQty: 0, account: '' });
  });

  it('draft promotion carries qty, side, price and the draft id, and restricts tabs', async () => {
    // getInstrument getter returns a function-or-null; null means instruments-cache miss
    const m2 = mk();
    m2.setInstr(null);
    m2.setFnf((root) => ({ e: 'MCX' }));
    await m2.api._openTicketFromDraftRow({ tradingsymbol: 'goldm25dec100000ce', qty_pos: -2, avg_combined: 12.5, draftId: 7, account: 'AC1' });
    const p = m2.openTicket.mock.calls[0][0];
    expect(p).toMatchObject({ side: 'SELL', action: 'open', qty: 2, price: 12.5, _draftId: 7, allowedTabs: ['ticket', 'chart'] });
  });

  it('reads late-bound deps at call time (instrument lookup assigned after creation)', async () => {
    const m = mk({ getInstrument: null });
    m.setInstr((s) => ({ ls: 25 }));
    await m.api._openTicketGeneric({ tradingsymbol: 'NIFTY', exchange: 'NFO', src: {} });
    expect(m.openTicket.mock.calls[0][0].lotSize).toBe(25);
  });

  it('unknown lot size sends 0 (never 1) from the generic and draft openers', async () => {
    const m = mk({ getInstrument: null });
    await m.api._openTicketGeneric({ tradingsymbol: 'NIFTY26JANFUT', exchange: 'NFO', src: {} });
    expect(m.openTicket.mock.calls[0][0]).toMatchObject({ qty: 0, lotSize: 0 });
    await m.api._openTicketFromDraftRow({ tradingsymbol: 'NIFTY26JANFUT', qty_pos: 0, draftId: 1 });
    expect(m.openTicket.mock.calls[1][0]).toMatchObject({ qty: 0, lotSize: 0 });
  });

  it('falls back to the row lot_size on a cache miss', async () => {
    const m = mk({ getInstrument: null });
    await m.api._openTicketGeneric({ tradingsymbol: 'NIFTY26JANFUT', exchange: 'NFO', lot_size: 75, src: {} });
    expect(m.openTicket.mock.calls[0][0]).toMatchObject({ qty: 75, lotSize: 75 });
  });
});
