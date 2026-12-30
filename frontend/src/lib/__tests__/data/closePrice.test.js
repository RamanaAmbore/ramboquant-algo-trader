import { describe, it, expect, vi } from 'vitest';
import { fetchClosePrice } from '$lib/data/closePrice.js';

describe('fetchClosePrice', () => {
  it('asks for EXCH:SYMBOL and returns the stored ltp', async () => {
    const batch = vi.fn(async () => ({ items: [{ tradingsymbol: 'NIFTY25DECFUT', ltp: 25100.5 }] }));
    expect(await fetchClosePrice('nfo', 'nifty25decfut', batch)).toBe(25100.5);
    expect(batch).toHaveBeenCalledWith(['NFO:NIFTY25DECFUT']);
  });
  it('is null for no row, a zero price, a failure or a missing key', async () => {
    expect(await fetchClosePrice('NFO', 'X', async () => ({ items: [] }))).toBeNull();
    expect(await fetchClosePrice('NFO', 'X', async () => ({ items: [{ tradingsymbol: 'X', ltp: 0 }] }))).toBeNull();
    expect(await fetchClosePrice('NFO', 'X', async () => { throw new Error('down'); })).toBeNull();
    expect(await fetchClosePrice('', 'X', async () => null)).toBeNull();
  });
});
