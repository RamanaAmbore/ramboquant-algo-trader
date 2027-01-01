/**
 * A tick left over from the session never shows on a closed exchange (#187).
 * Status: NSE shut on a weekday (holiday), MCX trading. A tick is pushed into
 * the symbol store by hand, as a persisted or late quote would. Synthetic data.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(90_000);

const SNAP = { refreshed_at: 'snapshot', source: 'snapshot', as_of: null, summary: [] };
const POSITION = {
  account: 'ZG####', tradingsymbol: 'CRUDEOIL30DECFUT', exchange: 'MCX', product: 'NRML',
  quantity: 100, average_price: 5800, last_price: 6000, prev_close: 5900, pnl: 20000,
  overnight_quantity: 100,
};
const HOLDING = {
  account: 'ZG####', tradingsymbol: 'RELIANCE', exchange: 'NSE', quantity: 10, opening_quantity: 10,
  average_price: 2800, last_price: 2948, prev_close: 2900, pnl: 1480, inv_val: 28000, cur_val: 29480,
};

async function mockBook(page) {
  await page.clock.setFixedTime(new Date('2026-12-16T11:00:00+05:30')); // a Wednesday
  const json = (body) => (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/market/status**', json({
    nse_open: false, nfo_open: false, mcx_open: true, any_open: true, is_holiday: true }));
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.routeWebSocket('**/ws/**', (ws) => ws.close());
  await page.route(/\/api\/positions\/?(\?.*)?$/, json({ ...SNAP, rows: [POSITION] }));
  await page.route(/\/api\/holdings\/?(\?.*)?$/, json({ ...SNAP, rows: [HOLDING] }));
}

const pushTicks = (page, ticks) => page.evaluate(async (list) => {
  const path = '/src/lib/data/symbolStore.svelte.js';
  const { mergeSymbolUpdate } = await import(/* @vite-ignore */ path);
  for (const [sym, ltp] of list) mergeSymbolUpdate(sym, { ltp }, { ltp_ts: Date.now() + 5000 });
}, ticks);

const text = (loc) => loc.first().textContent().then((t) => (t || '').trim().replace(/,/g, ''));

test('Pulse LTP keeps the settled price on the closed exchange and ticks on the open one', async ({ page }) => {
  await loginAsAdmin(page);
  await mockBook(page);
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const ltp = (prefix) => page.locator(`.ag-row[row-id^="${prefix}"] [col-id="ltp"]`);
  await expect.poll(() => text(ltp('RELIANCE__hold')), { timeout: 30_000 }).toMatch(/^2948/);
  await expect.poll(() => text(ltp('CRUDEOIL30DECFUT::')), { timeout: 30_000 }).toMatch(/^6000/);
  await pushTicks(page, [['RELIANCE', 3333], ['CRUDEOIL30DECFUT', 6111]]);
  await expect.poll(() => text(ltp('CRUDEOIL30DECFUT::')), { timeout: 15_000 }).toMatch(/^6111/);
  await expect.poll(() => text(ltp('RELIANCE__hold')), { timeout: 5_000 }).toMatch(/^2948/);
});

test('public performance page ignores a leftover tick on a weekday holiday', async ({ page }) => {
  await mockBook(page);
  const status = page.waitForRequest('**/api/market/status**', { timeout: 30_000 });
  await page.goto('/performance', { waitUntil: 'domcontentloaded' });
  await status;
  // Holdings "all" grid: the symbol cell and the LTP cell share a row-index.
  const grid = page.locator('.ag-root-wrapper')
    .filter({ has: page.locator('[col-id="last_price"]') })
    .filter({ hasText: 'RELIANCE' }).first();
  const row = grid.locator('.ag-row', { hasText: 'RELIANCE' }).first();
  await expect(row).toBeAttached({ timeout: 30_000 });
  const index = await row.getAttribute('row-index');
  const ltp = grid.locator(`.ag-row[row-index="${index}"] [col-id="last_price"]`);
  await expect.poll(() => text(ltp), { timeout: 30_000 }).toMatch(/^2948/);
  await pushTicks(page, [['RELIANCE', 3333]]);
  await page.waitForTimeout(1500); // the book store rebuilds at 4 Hz
  expect(await text(ltp)).toMatch(/^2948/);
});
