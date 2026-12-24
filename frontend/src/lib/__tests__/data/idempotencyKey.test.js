import { describe, it, expect, beforeEach } from 'vitest';
import {
  beginIntent, settleIntent, intentFingerprint, GRACE_MS, _resetIntentsForTest,
} from '$lib/data/idempotencyKey.js';

const order = { mode: 'live', side: 'BUY', tradingsymbol: 'NIFTYFUT', exchange: 'NFO', quantity: 1, price: 10, account: 'A', order_type: 'LIMIT', product: 'NRML' };

describe('idempotencyKey (GAP-23/75/68)', () => {
  beforeEach(() => _resetIntentsForTest());

  it('a double click while in flight shares one key', () => {
    const a = beginIntent(order, 1000);
    const b = beginIntent({ ...order }, 1010);
    expect(b.key).toBe(a.key);
  });

  it('an immediate re-click right after settle still shares the key', () => {
    const a = beginIntent(order, 1000);
    settleIntent(a.fp, 1100);
    expect(beginIntent(order, 1100 + GRACE_MS - 1).key).toBe(a.key);
  });

  it('a deliberate repeat after the grace window gets a fresh key', () => {
    const a = beginIntent(order, 1000);
    settleIntent(a.fp, 1100);
    expect(beginIntent(order, 1100 + GRACE_MS + 1).key).not.toBe(a.key);
  });

  it('a different order never shares a key', () => {
    const a = beginIntent(order, 1000);
    expect(beginIntent({ ...order, quantity: 2 }, 1001).key).not.toBe(a.key);
  });

  it('fingerprint ignores case and draft field names', () => {
    expect(intentFingerprint({ ...order, side: 'buy', tradingsymbol: 'niftyfut' })).toBe(intentFingerprint(order));
    expect(intentFingerprint({ symbol: 'x', transaction_type: 'buy', quantity: 1 }))
      .toBe(intentFingerprint({ tradingsymbol: 'X', side: 'BUY', quantity: 1 }));
  });

  it('key is non-empty and header-safe', () => {
    expect(beginIntent(order, 5).key).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
  });
});
