/**
 * instruments.test.js — regression coverage for the 2026-12-11 real-money
 * incident: MCX/NCO tradingsymbol collision silently served the wrong
 * lot_size for GOLD-family MCX options and futures.
 *
 * Root cause (full chain confirmed live, prod DB + prod instruments feed):
 *   1. `backend/api/routes/instruments.py`'s `_EXCHANGES` was widened
 *      2026-12-09 to include every registry exchange (adds NCO, which
 *      iterates AFTER MCX per `backend/shared/exchanges.py`'s `_REGISTRY`
 *      order).
 *   2. A handful of MCX commodity tradingsymbols (confirmed: GOLD/GOLDM
 *      family) collide verbatim with a DIFFERENT real NCO contract of the
 *      same name but a different expiry, and NCO's lot_size comes back
 *      raw from Kite as 1 for these (the MCX-only lot-size override table
 *      never patches NCO rows).
 *   3. `_buildIndexes()`'s `byTradingsymbol` map was an unconditional
 *      `.set()` per item — last-write-wins — so NCO's row (lot_size=1)
 *      silently overwrote the earlier, correct MCX row (lot_size=10/100)
 *      for every shared-name symbol.
 *   4. `getInstrument()` then served `ls=1` to every frontend consumer
 *      (OrderTicket.svelte's `_lotSize`, `lotsForRow.js`, etc.), so
 *      `isFO = lotSize > 1` read false and the live ticket silently
 *      submitted a raw (non-lots) quantity while still showing "Lots"
 *      mode. The backend's own, unaffected lot_size resolution then
 *      multiplied that raw number by the REAL lot size, producing
 *      drastically oversized live orders (confirmed: a rejected
 *      qty=10000 MARGIN_SHORTFALL order on GOLD27FEBFUT, real lot_size
 *      100) and a "qty is not a multiple of lot_size" preflight error on
 *      GOLDM symbols (real lot_size 10).
 *
 * Fix: `_buildIndexes()` is first-write-wins, not last-write-wins, so the
 * earlier (MCX) entry for a collided tradingsymbol always survives.
 *
 * Five quality dimensions:
 *  1. SSOT   — calls the real, exported `_buildIndexes()` and reads back
 *              through the real, exported `getInstrument()` — not a
 *              hand-copied mirror of the dedup rule
 *  2. Perf   — pure, synchronous, no I/O, no timers
 *  3. Stale  — regression-guards the exact MCX-before-NCO collision shape
 *              from the live incident, plus the inverse order and the
 *              no-collision case, so a future reordering of the registry
 *              would be caught
 *  4. Reuse  — exercises `exchangesBySymbol`/`listExchangesForSymbol`
 *              alongside `getInstrument`, confirming the fix narrows only
 *              the single-instrument lookup, not the "which exchanges
 *              trade this symbol" list every consumer also relies on
 *  5. UX     — this is the exact field (`ls`) OrderTicket.svelte's Lots
 *              stepper and `isFO` gate depend on; a wrong value here is
 *              a real-money order-sizing defect, not a cosmetic one
 */

import { describe, it, expect, beforeEach } from 'vitest';
import {
  _buildIndexes,
  getInstrument,
  listExchangesForSymbol,
} from '$lib/data/instruments.js';

/** @param {{s: string, e: string, t?: string, ls?: number, ts?: number, u?: string, x?: string, k?: number}} overrides */
function mkInst(overrides) {
  return {
    s: overrides.s,
    e: overrides.e,
    t: overrides.t ?? 'CE',
    ls: overrides.ls ?? 1,
    ts: overrides.ts ?? 0.5,
    u: overrides.u ?? 'GOLD',
    x: overrides.x ?? '2026-12-31',
    k: overrides.k ?? 125000,
  };
}

describe('_buildIndexes — exchange-collision dedup (first-write-wins)', () => {
  beforeEach(() => {
    // Each test rebuilds the module-level cache from scratch via
    // _buildIndexes; no explicit teardown needed since every test calls
    // it again before reading.
  });

  it('MCX before NCO (the real registry order): MCX lot_size survives, not overwritten by NCO', () => {
    const items = [
      mkInst({ s: 'GOLDM26DEC125000CE', e: 'MCX', ls: 10, x: '2026-12-29' }),
      mkInst({ s: 'GOLDM26DEC125000CE', e: 'NCO', ls: 1, x: '2026-12-17' }),
    ];
    _buildIndexes(items);
    const inst = getInstrument('GOLDM26DEC125000CE');
    expect(inst).not.toBeNull();
    expect(inst.ls).toBe(10);
    expect(inst.e).toBe('MCX');
    expect(inst.x).toBe('2026-12-29');
  });

  it('GOLD future collision: MCX ls=100 survives over NCO ls=1', () => {
    const items = [
      mkInst({ s: 'GOLD27FEBFUT', e: 'MCX', t: 'FUT', ls: 100, x: '2027-02-05' }),
      mkInst({ s: 'GOLD27FEBFUT', e: 'NCO', t: 'FUT', ls: 1, x: '2027-02-05' }),
    ];
    _buildIndexes(items);
    const inst = getInstrument('GOLD27FEBFUT');
    expect(inst.ls).toBe(100);
    expect(inst.e).toBe('MCX');
  });

  it('reversed array order (NCO before MCX): MCX still wins — rule is exchange-rank-based, feed-order independent', () => {
    const items = [
      mkInst({ s: 'GOLDM26DEC125000CE', e: 'NCO', ls: 1, x: '2026-12-17' }),
      mkInst({ s: 'GOLDM26DEC125000CE', e: 'MCX', ls: 10, x: '2026-12-29' }),
    ];
    _buildIndexes(items);
    const inst = getInstrument('GOLDM26DEC125000CE');
    expect(inst.ls).toBe(10);
    expect(inst.e).toBe('MCX');
  });

  it('a symbol that exists only on NCO (no MCX collision) is still indexed normally', () => {
    const items = [
      mkInst({ s: 'SOMEOPT26DEC1000CE', e: 'NCO', ls: 5 }),
    ];
    _buildIndexes(items);
    const inst = getInstrument('SOMEOPT26DEC1000CE');
    expect(inst).not.toBeNull();
    expect(inst.e).toBe('NCO');
    expect(inst.ls).toBe(5);
  });

  it('exchangesBySymbol still lists BOTH exchanges for a collided symbol — the dedup only narrows the single-instrument lookup, not the exchange-list lookup', () => {
    const items = [
      mkInst({ s: 'GOLDM26DEC125000CE', e: 'MCX', ls: 10 }),
      mkInst({ s: 'GOLDM26DEC125000CE', e: 'NCO', ls: 1 }),
    ];
    _buildIndexes(items);
    const exchanges = listExchangesForSymbol('GOLDM26DEC125000CE');
    expect(exchanges).toContain('MCX');
    expect(exchanges).toContain('NCO');
  });

  it('a non-colliding, single-exchange symbol is unaffected (no regression for the common case)', () => {
    const items = [
      mkInst({ s: 'RELIANCE', e: 'NSE', t: 'EQ', ls: 1 }),
      mkInst({ s: 'NIFTY26JUN22000CE', e: 'NFO', ls: 50 }),
    ];
    _buildIndexes(items);
    expect(getInstrument('RELIANCE').e).toBe('NSE');
    expect(getInstrument('NIFTY26JUN22000CE').ls).toBe(50);
  });

  it('lookup is case-insensitive, matching getInstrument\'s own documented contract', () => {
    const items = [mkInst({ s: 'GOLDM26DEC125000CE', e: 'MCX', ls: 10 })];
    _buildIndexes(items);
    expect(getInstrument('goldm26dec125000ce')?.ls).toBe(10);
  });
});

describe('getInstrument — blank symbol', () => {
  beforeEach(() => { _buildIndexes([mkInst({ s: 'GOLDM27JANFUT', e: 'MCX' })]); });

  it.each([null, undefined, ''])('returns null for %s instead of throwing', (sym) => {
    expect(getInstrument(sym)).toBeNull();
  });

  it('still finds a real symbol, case-insensitively', () => {
    expect(getInstrument('goldm27janfut')?.s).toBe('GOLDM27JANFUT');
  });
});
