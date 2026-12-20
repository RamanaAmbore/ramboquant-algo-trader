// @ts-nocheck
import { describe, it, expect } from 'vitest';
import { resolveRequestQty, isFoInstrument, LOT_UNRESOLVED_MSG, CONTRACT_UNRESOLVED_MSG } from '../order/lotQty.js';
import { buildPlacePayload, formatSubmitSummary } from '../order/orderTicketSubmit.js';

describe('isFoInstrument', () => {
  it('dated contracts and F&O exchanges are F&O; cash equity is not', () => {
    expect(isFoInstrument({ symbol: 'GOLDM26DEC125000CE', exchange: 'MCX' })).toBe(true);
    expect(isFoInstrument({ symbol: 'NIFTY26DECFUT' })).toBe(true);
    expect(isFoInstrument({ symbol: 'SILVER', exchange: 'MCX' })).toBe(true);
    expect(isFoInstrument({ symbol: 'RELIANCE', exchange: 'NSE' })).toBe(false);
    expect(isFoInstrument({ symbol: 'PRINCEPIPE', exchange: 'NSE' })).toBe(false); // ends in PE, no digit
  });
});

describe('resolveRequestQty — lots come ONLY from the instrument row (P1-1)', () => {
  const fo = { symbol: 'GOLDM26DEC125000CE', exchange: 'MCX', instrumentType: 'CE', lots: 2 };
  it('F&O with a resolved row lot size sends LOTS', () => {
    const r = resolveRequestQty({ ...fo, instrumentLs: 10, lotSize: 10, qty: 20 });
    expect(r).toMatchObject({ ok: true, quantity: 2, lotSize: 10, isFO: true });
  });
  it('F&O with lotSize 0/1 at submit is BLOCKED, never sends contracts', () => {
    for (const ls of [0, 1, undefined]) {
      const r = resolveRequestQty({ ...fo, instrumentLs: 10, lotSize: ls, qty: 200 });
      expect(r.ok).toBe(false);
      expect(r.error).toBe(LOT_UNRESOLVED_MSG);
    }
  });
  it('F&O with the instrument row missing (cache cold) is BLOCKED', () => {
    expect(resolveRequestQty({ ...fo, instrumentLs: 0, lotSize: 10 }).ok).toBe(false);
    expect(resolveRequestQty({ ...fo, instrumentLs: null, lotSize: 10 }).ok).toBe(false);
  });
  it('a ticket lot size that disagrees with the row is BLOCKED', () => {
    expect(resolveRequestQty({ ...fo, instrumentLs: 10, lotSize: 100 }).ok).toBe(false);
  });
  it('a verified lot-size-1 F&O row is allowed (row says 1, ticket says 1)', () => {
    expect(resolveRequestQty({ ...fo, instrumentLs: 1, lotSize: 1 })).toMatchObject({ ok: true, quantity: 2, lotSize: 1 });
  });
  it('equity sends raw shares', () => {
    const r = resolveRequestQty({ symbol: 'INFY', exchange: 'NSE', instrumentType: 'EQ', instrumentLs: 0, lotSize: 0, qty: 7 });
    expect(r).toMatchObject({ ok: true, quantity: 7, isFO: false });
  });
  it('basket equity leg (lots only) multiplies lots by lot size', () => {
    const r = resolveRequestQty({ symbol: 'INFY', exchange: 'NSE', lots: 3, lotSize: 1 });
    expect(r.quantity).toBe(3);
  });
});

describe('virtual root never resolves to an equity row (P0-2 / A)', () => {
  it('MCX-exchange symbol paired with an EQ row (NSE Silver ETF) is refused', () => {
    for (const root of ['SILVER', 'GOLD', 'COPPER']) {
      const r = resolveRequestQty({ symbol: root, exchange: 'MCX', instrumentType: 'EQ', instrumentLs: 1, lotSize: 1, lots: 1, qty: 1 });
      expect(r.ok).toBe(false);
      expect(r.error).toBe(CONTRACT_UNRESOLVED_MSG);
    }
  });
});

describe('buildPlacePayload', () => {
  const base = {
    mode: 'live', side: 'BUY', resolvedSymbol: 'GOLDM26DEC125000CE', symbol: 'GOLDM26DEC125000CE',
    exchange: 'MCX', resolvedExchange: 'MCX', qty: 100, lots: 2, lotSize: 10,
    instrumentLs: 10, instrumentType: 'CE', currentQty: 0, product: 'NRML', type: 'LIMIT',
    variety: 'regular', validity: 'DAY', showLimit: true, showTrigger: false,
    roundToTick: (v) => Number(v), price: 100, trigger: 0, account: 'A', chase: false, chaseAgg: 'low',
    strategyId: null, draftId: null,
  };
  it('sends lots and expect_lot_size for F&O', () => {
    const p = buildPlacePayload(base);
    expect(p.quantity).toBe(2);
    expect(p.expect_lot_size).toBe(10);
  });
  it('throws (never sends contracts) when the lot size is unresolved', () => {
    expect(() => buildPlacePayload({ ...base, lotSize: 0 })).toThrow(/Lot size unresolved/);
    expect(() => buildPlacePayload({ ...base, instrumentLs: 0 })).toThrow(/Lot size unresolved/);
  });
  it('equity: raw qty, expect_lot_size null', () => {
    const p = buildPlacePayload({ ...base, resolvedSymbol: 'INFY', symbol: 'INFY', exchange: 'NSE', resolvedExchange: 'NSE',
      instrumentType: 'EQ', instrumentLs: 0, lotSize: 0, qty: 7 });
    expect(p.quantity).toBe(7);
    expect(p.expect_lot_size).toBeNull();
  });
});

describe('formatSubmitSummary (E)', () => {
  it('F&O shows side, lots and the full contract', () => {
    expect(formatSubmitSummary({ side: 'SELL', symbol: 'goldm26dec126000ce', lots: 2, isFO: true })).toBe('SELL 2 lots GOLDM26DEC126000CE');
    expect(formatSubmitSummary({ side: 'BUY', symbol: 'GOLDM26DECFUT', lots: 1, isFO: true })).toBe('BUY 1 lot GOLDM26DECFUT');
  });
  it('equity shows share qty; empty when side or symbol unknown', () => {
    expect(formatSubmitSummary({ side: 'BUY', symbol: 'INFY', lots: 1, qty: 10, isFO: false })).toBe('BUY 10 INFY');
    expect(formatSubmitSummary({ side: null, symbol: 'INFY', lots: 1, isFO: false })).toBe('');
  });
});
