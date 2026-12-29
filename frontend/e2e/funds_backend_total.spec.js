/**
 * funds_backend_total.spec.js — #76: the NavStrip margin pills and the margin
 * breakdown popup show the backend TOTAL row of /api/funds. The mocked TOTAL
 * deliberately differs from the sum of the account rows. The order ticket's
 * funds pill is hidden at its only mount, so its helper is covered in Vitest.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

test.setTimeout(60_000);

const row = (account, o) => ({ account, cash: 100000, avail_margin: 100000, used_margin: 0, collateral: 0,
  live_cash: 100000, option_premium: 0, account_stale: false, ...o });
const FUNDS = {
  refreshed_at: 'now', stale_accounts: [],
  rows: [row('ZG1111'), row('ZG2222', { account_stale: true }),
    row('TOTAL', { cash: 700000, avail_margin: 900000, used_margin: 0, total_margin: 900000, account_stale: false })],
};

async function _setup(page) {
  await loginAsAdmin(page);
  await mockMarketStatus(page);
  const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/funds**', (r) => r.fulfill(json(FUNDS)));
  await page.route('**/api/positions**', (r) => r.fulfill(json({ rows: [], summary: [] })));
  await page.route('**/api/holdings**', (r) => r.fulfill(json({ rows: [], summary: [] })));
  await page.route('**/api/watchlist**', (r) => r.fulfill(json([])));
}

test('NavStrip margin pills and breakdown read the backend TOTAL', async ({ page }) => {
  await _setup(page);
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
  const strip = page.locator('.ps-agg-v.ps-margin').first();
  await expect(strip).toHaveText(/9(\.0+)?L/, { timeout: 20_000 });
  await expect(page.locator('.ps-agg-v.ps-margin-dim').first()).toHaveText(/9(\.0+)?L/);

  // Cash has no backend total with the per-account fallback: still the row sum (2L, not 7L).
  await expect(page.locator('.ps-agg-v.ps-cash').first()).toHaveText(/2(\.0+)?L/);

  await strip.click();
  const total = page.locator('.nav-bd-wrap .ag-floating-bottom .ag-row, .nav-bd-wrap .totals-row').first();
  await expect(total).toContainText(/9(\.0+)?L/, { timeout: 15_000 });
});
