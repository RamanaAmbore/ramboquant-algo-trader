/**
 * dashboard_vs_nifty_from_store.spec.js
 *
 * The dashboard's "vs NIFTY" hero figure used to read `res.quotes['NSE:NIFTY 50']`
 * (a response shape /api/quote/batch does not have -> permanently "—") and fell
 * back to a raw ohlc.close recompute. It now publishes the batch items through
 * symbolStore and reads the arbitrated `day_change_pct`. Mocked APIs only.
 *
 * Holding: 100 sh, ltp 110 vs prev_close 100 -> Day P&L 1,000 on a 10,000 prior
 * value = +10.00%. NIFTY 50: +1.00% -> vs NIFTY = +9.00%.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);
const NOW = () => new Date().toISOString();
const empty = { rows: [], summary: [], refreshed_at: NOW(), stale_accounts: [] };

test('dashboard vs NIFTY resolves from the batch quote via symbolStore', async ({ page }) => {
  await page.addInitScript(() => { localStorage.setItem('rbq.cache.dash-chart-tab.v1', JSON.stringify('intraday')); });
  await loginAsAdmin(page);
  await page.route(/\/api\/market\/status\/?(\?.*)?$/, (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ nse_open: true, mcx_open: true, any_open: true, is_holiday: false }) }));
  await page.route(/\/api\/holdings\/?(\?.*)?$/, (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ ...empty, rows: [{ account: 'ZG0790', tradingsymbol: 'AAA', exchange: 'NSE', quantity: 100,
      average_price: 90, last_price: 110, prev_close: 100, close_price: 100, day_change_val: 1000, day_change_percentage: 10,
      pnl: 2000, pnl_percentage: 22, cur_val: 11000, inv_val: 9000 }] }) }));
  for (const p of ['positions', 'funds']) {
    await page.route(new RegExp(`\\/api\\/${p}\\/?(\\?.*)?$`), (r) => r.fulfill({ status: 200, contentType: 'application/json',
      body: JSON.stringify(empty) }));
  }
  await page.route(/\/api\/quote\/batch\/?(\?.*)?$/, (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ refreshed_at: NOW(), items: [
      { exchange: 'NSE', tradingsymbol: 'NIFTY 50', ltp: 24240, close: 24000, open: 24000, change: 240, change_pct: 1.0, volume: 0, oi: 0 },
    ] }) }));
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  const stat = (label) => page.locator('.eq-stat').filter({ has: page.locator('.eq-stat-k', { hasText: label }) }).locator('.eq-stat-v');
  await expect(stat('DAY % (MV)')).toHaveText('+10.00%', { timeout: 25_000 });
  await expect(stat('vs NIFTY')).toHaveText('+9.00%', { timeout: 25_000 });
});
