/**
 * Deterministic /api/instruments master for specs that search the instrument
 * list (SymbolSearchInput, the Add-to-Pulse picker, the Chain tab).
 *
 * The real endpoint returns ~150k rows and is unreachable behind the dead API
 * proxy used by the gate, and the client caches it in IndexedDB, so a spec
 * without this mock never sees a single search row. Rows use the compact
 * shape the client decodes (`s` symbol, `e` exchange, `t` type, `ls` lot size,
 * `ts` tick size, `u` underlying, `x` expiry, `k` strike).
 */

const IST_DATE = () => new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });

/** Default rows: one equity, one index, and the futures/options a search picks up. */
export const DEFAULT_INSTRUMENTS = [
  { s: 'RELIANCE', e: 'NSE', t: 'EQ', ls: 1, ts: 0.05, u: 'RELIANCE', x: '', k: 0 },
  { s: 'RELIANCE26DECFUT', e: 'NFO', t: 'FUT', ls: 500, ts: 0.05, u: 'RELIANCE', x: '2026-12-30', k: 0 },
  { s: 'RELIANCE26DEC3000CE', e: 'NFO', t: 'CE', ls: 500, ts: 0.05, u: 'RELIANCE', x: '2026-12-30', k: 3000 },
  { s: 'NIFTY26DECFUT', e: 'NFO', t: 'FUT', ls: 75, ts: 0.05, u: 'NIFTY', x: '2026-12-30', k: 0 },
  { s: 'NIFTY26DEC25000CE', e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x: '2026-12-30', k: 25000 },
  { s: 'CRUDEOIL26DECFUT', e: 'MCX', t: 'FUT', ls: 100, ts: 1, u: 'CRUDEOIL', x: '2026-12-18', k: 0 },
  { s: 'CRUDEOIL26DEC8500PE', e: 'MCX', t: 'PE', ls: 100, ts: 1, u: 'CRUDEOIL', x: '2026-12-18', k: 8500 },
];

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ items?: any[] }} [opts] replaces the default rows when given
 */
export async function mockInstrumentMaster(page, opts = {}) {
  const items = opts.items ?? DEFAULT_INSTRUMENTS;
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ cycle_date: IST_DATE(), count: items.length, items }),
  }));
}
