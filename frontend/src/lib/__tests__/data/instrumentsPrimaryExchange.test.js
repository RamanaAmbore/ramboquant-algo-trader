/**
 * Option and future lists per underlying come from one exchange.
 *
 * MCX and NCO both list contracts under the same root names (GOLDM,
 * SILVERM, COPPER, ...). The tradingsymbol dedup in `_buildIndexes()` only
 * drops rows whose FULL name collides, so NCO contracts with their own
 * names stayed in the per-underlying lists. The Chain tab's expiry
 * dropdown then showed NCO's 17 Dec / 15 Jan GOLDM dates next to MCX's
 * 29 Dec / 29 Jan, and `findOption` / `findNearestFuture` could hand back
 * an NCO contract for an MCX underlying.
 *
 * Expiries are the real live values observed on 2026-12-12.
 */

import { describe, it, expect } from 'vitest';
import {
  _buildIndexes,
  listExpiries,
  listStrikes,
  listOptions,
  findOption,
  listFutures,
  getInstrument,
} from '$lib/data/instruments.js';

/** @param {{s: string, e: string, t?: string, ls?: number, x: string, k?: number|null}} o */
function mk(o) {
  return { s: o.s, e: o.e, t: o.t ?? 'CE', ls: o.ls ?? 1, ts: 0.5, u: 'GOLDM', x: o.x, k: o.k ?? null };
}

function goldmBothExchanges() {
  return [
    mk({ s: 'GOLDM99JAN140000CE', e: 'MCX', ls: 10, x: '2099-01-29', k: 140000 }),
    mk({ s: 'GOLDM99JAN140000PE', e: 'MCX', t: 'PE', ls: 10, x: '2099-01-29', k: 140000 }),
    mk({ s: 'GOLDM99FEB140000CE', e: 'MCX', ls: 10, x: '2099-02-26', k: 140000 }),
    mk({ s: 'GOLDM99JANFUT', e: 'MCX', t: 'FUT', ls: 10, x: '2099-02-05' }),
    // NCO-only names (not removed by the tradingsymbol dedup)
    mk({ s: 'GOLDM99JAN140100CE', e: 'NCO', ls: 1, x: '2099-01-15', k: 140100 }),
    mk({ s: 'GOLDM99JAN140100PE', e: 'NCO', t: 'PE', ls: 1, x: '2099-01-15', k: 140100 }),
    mk({ s: 'GOLDM99JANFUT1', e: 'NCO', t: 'FUT', ls: 1, x: '2099-01-27' }),
  ];
}

describe('_buildIndexes — one exchange per underlying option/future list', () => {
  it('Chain expiry list shows MCX dates only', () => {
    _buildIndexes(goldmBothExchanges());
    expect(listExpiries('GOLDM', 'CE')).toEqual(['2099-01-29', '2099-02-26']);
    expect(listExpiries('GOLDM', 'PE')).toEqual(['2099-01-29']);
  });

  it('strikes and option lookups return MCX contracts only', () => {
    _buildIndexes(goldmBothExchanges());
    expect(listStrikes('GOLDM', 'CE', '2099-01-29')).toEqual([140000]);
    expect(listStrikes('GOLDM', 'CE', '2099-01-15')).toEqual([]);
    expect(findOption('GOLDM', 'CE', 140100, '2099-01-15')).toBeNull();
    expect(listOptions('GOLDM', 'CE').every((r) => r.e === 'MCX')).toBe(true);
  });

  it('futures list keeps the MCX future only', () => {
    _buildIndexes(goldmBothExchanges());
    expect(listFutures('GOLDM').map((r) => r.s)).toEqual(['GOLDM99JANFUT']);
  });

  it('getInstrument still resolves an NCO-only contract by its own name', () => {
    // Narrowing applies to the per-underlying lists only, never to direct
    // lookups — an NCO position must still be found.
    _buildIndexes(goldmBothExchanges());
    expect(getInstrument('GOLDM99JAN140100CE')?.e).toBe('NCO');
  });

  it('an underlying listed on NCO only keeps its contracts', () => {
    _buildIndexes([
      { s: 'XYZ99JAN100CE', e: 'NCO', t: 'CE', ls: 1, ts: 0.5, u: 'XYZ', x: '2099-01-15', k: 100 },
    ]);
    expect(listExpiries('XYZ', 'CE')).toEqual(['2099-01-15']);
  });

  it('NFO wins over BFO for a root listed on both', () => {
    _buildIndexes([
      { s: 'ABC99JAN100CE', e: 'BFO', t: 'CE', ls: 1, ts: 0.05, u: 'ABC', x: '2099-01-20', k: 100 },
      { s: 'ABC99JAN200CE', e: 'NFO', t: 'CE', ls: 1, ts: 0.05, u: 'ABC', x: '2099-01-28', k: 200 },
    ]);
    expect(listExpiries('ABC', 'CE')).toEqual(['2099-01-28']);
  });

  it('equity rows are not narrowed', () => {
    _buildIndexes([
      { s: 'RELIANCE', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05, u: '', x: '', k: null },
      { s: 'RELIANCE', e: 'BSE', t: 'EQ', ls: 1, ts: 0.05, u: '', x: '', k: null },
    ]);
    expect(getInstrument('RELIANCE')?.e).toBe('NSE');
  });
});
