/**
 * account_sort_display_order.spec.js — #79: the Legs grid, the Exp Close grid
 * and the Pulse positions grid list accounts in the configured display order
 * (GET /api/admin/brokers/order), not alphabetically. All APIs mocked; the
 * order map is the reverse of alphabetical so the two cannot agree.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

test.setTimeout(60_000);

const A = 'ZG1111';
const B = 'ZG2222';
const SYM = 'NIFTY26DEC25000PE';

const row = (account) => ({
  tradingsymbol: SYM, symbol: SYM, exchange: 'NFO', quantity: -50, opening_quantity: -50,
  overnight_quantity: -50, day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
  average_price: 200, last_price: 210, close_price: 195, prev_close: 195, pnl: -500, day_change_val: -50,
  unrealised_pnl: -500, realised_pnl: 0, account, source: 'live', leg_key: `${account}|NFO|${SYM}|NRML`,
});
const planLeg = (account) => ({
  id: account, leg_key: `${account}|NFO|${SYM}|NRML`, account, symbol: SYM, underlying: 'NIFTY', option_type: 'PE',
  strike: 25000, expiry: '2026-12-29', qty: -50, lots: -1, moneyness: 'ITM', depth_pct: 1, pair_id: null,
  residual_qty: 0, needs_close: true, reason: 'ITM', order_status: null,
});

async function _mock(page, { orderDelayMs = 0 } = {}) {
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  const book = { summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null };
  await page.route('**/api/admin/brokers/order**', async (r) => {
    if (orderDelayMs) await new Promise((res) => setTimeout(res, orderDelayMs));
    await r.fulfill(json({ [B]: 10, [A]: 20 }));
  });
  await page.route('**/api/positions**', (r) => r.fulfill(json({ ...book, rows: [row(A), row(B)] })));
  await page.route('**/api/holdings**', (r) => r.fulfill(json({ ...book, rows: [] })));
  await page.route('**/api/expiry/close-plan**', (r) => r.fulfill(json({ exchanges: [
    { exchange: 'NFO', status: 'ok', note: '', netting: false, pairs: [], legs: [planLeg(A), planLeg(B)] }] })));
  await page.route('**/api/instruments**', (r) => r.fulfill(json({
    cycle_date: '2026-12-26', count: 1,
    items: [{ s: SYM, e: 'NFO', t: 'PE', ls: 50, ts: 0.05, u: 'NIFTY', x: '2026-12-29', k: 25000 }] })));
  await page.route('**/api/watchlist**', (r) => r.fulfill(json([])));
  await page.route('**/api/simulator/status**', (r) => r.fulfill(json({ active: false })));
  await page.route('**/api/quotes/stream', (r) => r.fulfill({
    status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' }));
}

async function _setup(page, opts) {
  await loginAsAdmin(page);
  if (!opts?.realClock) await page.clock.setFixedTime(new Date('2026-12-26T11:00:00+05:30'));
  await mockMarketStatus(page);
  await _mock(page, opts);
}

/** Account ids in on-screen (top to bottom) order. */
const accountsIn = (locator) => locator.evaluateAll((els) => els
  .map((el) => ({ y: el.getBoundingClientRect().top, a: (el.textContent || '').match(/ZG(1111|2222)/)?.[0] }))
  .filter((r) => r.a).sort((x, y) => x.y - y.y).map((r) => r.a));

test.describe('Accounts follow the configured display order', () => {
  test('derivatives Legs, Paired and Exp Close grids', async ({ page }) => {
    await _setup(page);
    await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded' });
    const rows = page.locator('.cand-grid .cand-row:not(.cand-row-total)');
    await expect.poll(() => accountsIn(rows), { timeout: 20_000 }).toEqual([B, A]);
    for (const view of [/^Paired/, /^Exp Close/]) {
      await page.locator('#opt-legs-view').click();
      await page.getByRole('option', { name: view }).click();
      await expect.poll(() => accountsIn(rows), { timeout: 10_000 }).toEqual([B, A]);
    }
  });

  test('Pulse positions grid, order map arriving after the rows', async ({ page }) => {
    // Wide viewport so the trailing Account column is not virtualised away.
    await page.setViewportSize({ width: 2600, height: 1400 });
    await _setup(page, { orderDelayMs: 6_000, realClock: true });
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const cells = page.locator('.mp-bucket-positions .ag-cell[col-id="account"]');
    await expect.poll(() => accountsIn(cells), { timeout: 15_000 }).toEqual([A, B]);
    await expect.poll(() => accountsIn(cells), { timeout: 15_000 }).toEqual([B, A]);
  });
});
