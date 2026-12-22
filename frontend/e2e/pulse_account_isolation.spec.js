// Account filter isolates holdings on /pulse: with only ZG0790 selected, the
// DH3747 holding TEJASNET must not appear in the grid. Mocked: the pulse
// surface plus a two-account holdings book, so the picker has real options.

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';

const HOLDINGS = [
  {
    account: 'DH3747', tradingsymbol: 'TEJASNET', exchange: 'NSE',
    quantity: 10, average_price: 500, last_price: 520,
    inv_val: 5000, cur_val: 5200, pnl: 200, pnl_percentage: 4,
    day_change: 5, day_change_val: 50, day_change_percentage: 1,
    prev_close: 515, close_price: 515, price_source: 'live',
    last_price_stale: false, account_stale: false,
  },
  {
    account: 'ZG0790', tradingsymbol: 'RELIANCE', exchange: 'NSE',
    quantity: 5, average_price: 2800, last_price: 3000,
    inv_val: 14000, cur_val: 15000, pnl: 1000, pnl_percentage: 7.14,
    day_change: 20, day_change_val: 100, day_change_percentage: 0.67,
    prev_close: 2980, close_price: 2980, price_source: 'live',
    last_price_stale: false, account_stale: false,
  },
];

test.describe('Pulse account isolation', () => {
  test('selecting only ZG0790 in the Holdings account picker hides the DH3747 TEJASNET holding', async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseSurface(page);
    await page.route('**/api/holdings**', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: HOLDINGS, summary: [], refreshed_at: new Date().toISOString(), source: 'live', as_of: null }),
    }));
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

    const tejas = page.locator('.mp-bucket-holdings .ag-row', { hasText: 'TEJASNET' });
    await expect(tejas.first(), 'baseline: the DH3747 TEJASNET holding is visible').toBeVisible({ timeout: 20_000 });

    // Holdings account filter: an empty selection means all accounts. Picking ZG0790
    // narrows the set to ZG0790, so the DH3747 holding must drop out of the grid.
    const acctTrigger = page.getByLabel('Filter Holdings by broker account').first();
    await acctTrigger.click();
    await page.locator('.rbq-multi-panel .rbq-multi-option-label', { hasText: /^ZG0790$/ }).first().click();
    await page.keyboard.press('Escape');

    await expect(tejas, 'TEJASNET (DH3747 holding) must be filtered out when only ZG0790 is selected').toHaveCount(0);
  });
});
