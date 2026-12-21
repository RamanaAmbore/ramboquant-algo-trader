/**
 * Shared live-dependency mocks for the strict-path group-B specs (orders_pulse,
 * order_placement_from_pulse, closed_position_row_values, ...). Spec-only
 * helpers: they route the same endpoints the real backend serves, with the
 * same response envelopes, so the UI under test runs unchanged behind the dead
 * API proxy.
 *
 * Composes the existing fixtures (ticketEnv.js: accounts, depth quote, preflight,
 * GET execution mode; draftsMock.js: futSymbol) without editing them.
 */
import { futSymbol } from './draftsMock.js';

export const GB_ACCT = 'ZG0790';

const DAY = 86_400_000;
const isoDaysFromNow = (d) => new Date(Date.now() + d * DAY).toISOString().slice(0, 10);

/** Near-month NIFTY future symbol, always matching futSymbol() used by the specs. */
export const GB_NIFTY_FUT = futSymbol('NIFTY');

/**
 * Instrument master envelope (`GET /api/instruments/`) for the near-month NIFTY
 * future and its 25000 CE/PE. Lot size 75 mirrors the real NSE contract, so a
 * ticket never sits on "Lot size unresolved".
 *
 * @param {import('@playwright/test').Page} page
 * @param {Array<object>} [extraItems] extra instrument rows (e.g. MCX options)
 */
export async function mockInstrumentMasterB(page, extraItems = []) {
  const x = isoDaysFromNow(20);
  const items = [
    { s: GB_NIFTY_FUT, e: 'NFO', t: 'FUT', ls: 75, ts: 0.05, u: 'NIFTY', x, k: 0 },
    { s: GB_NIFTY_FUT.replace(/FUT$/, '25000CE'), e: 'NFO', t: 'CE', ls: 75, ts: 0.05, u: 'NIFTY', x, k: 25000 },
    { s: GB_NIFTY_FUT.replace(/FUT$/, '25000PE'), e: 'NFO', t: 'PE', ls: 75, ts: 0.05, u: 'NIFTY', x, k: 25000 },
    ...extraItems,
  ];
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: isoDaysFromNow(0), count: items.length, items }),
  }));
}

/**
 * Positions envelope (`GET /api/positions/`). GET-only mock: non-GET requests
 * pass through untouched.
 *
 * @param {import('@playwright/test').Page} page
 * @param {Array<object>} rows
 */
export async function mockPositionRowsB(page, rows) {
  await page.route(/\/api\/positions\/?(\?.*)?$/, (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        rows, summary: [], stale_accounts: [], refreshed_at: new Date().toISOString(),
      }),
    });
  });
}

/**
 * Market status envelope (`GET /api/market/status`). Pinning the status keeps
 * closed-hours / open-hours branches deterministic at any wall-clock time.
 *
 * @param {import('@playwright/test').Page} page
 * @param {{ nse_open?: boolean, mcx_open?: boolean }} [opts]
 */
export async function mockMarketStatusB(page, { nse_open = true, mcx_open = true } = {}) {
  const any_open = nse_open || mcx_open;
  await page.route(/\/api\/market\/status\/?(\?.*)?$/, (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ nse_open, mcx_open, any_open, is_holiday: false }),
  }));
}
