// Issue #33: after sign-in no account id is masked. The Holdings account picker
// and the grid each show ONE entry per account with the real id, and a masked
// cache row left over from before the rule is dropped on a signed-in load.
// Mocked: the pulse surface plus a two-account holdings book (API ships real ids).

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';

const row = (account, sym, price) => ({
  account, tradingsymbol: sym, exchange: 'NSE',
  quantity: 10, average_price: 500, last_price: price,
  inv_val: 5000, cur_val: price * 10, pnl: 200, pnl_percentage: 4,
  day_change: 5, day_change_val: 50, day_change_percentage: 1,
  prev_close: price - 5, close_price: price - 5, price_source: 'live',
  last_price_stale: false, account_stale: false,
});
const HOLDINGS = [row('DH3747', 'TEJASNET', 520), row('ZG0790', 'RELIANCE', 3000)];

test('signed-in account picker and grid list each real account once, never masked', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseSurface(page);
  // A pre-rule masked cache row from an earlier session on this tab.
  await page.addInitScript(() => {
    localStorage.setItem('rbq.cache.holdings', JSON.stringify({ data: { rows: [{ account: 'Z1####' }] } }));
  });
  await page.route('**/api/holdings**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: HOLDINGS, summary: [], refreshed_at: new Date().toISOString(), source: 'live', as_of: null }),
  }));
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

  await expect(page.locator('.mp-bucket-holdings .ag-row', { hasText: 'TEJASNET' }).first())
    .toBeVisible({ timeout: 20_000 });

  await page.getByLabel('Filter Holdings by broker account').first().click();
  const labels = await page.locator('.rbq-multi-panel .rbq-multi-option-label').allTextContents();
  const accounts = labels.map((t) => t.trim()).filter((t) => /^[A-Z]{2}\d{4}$|#/.test(t));
  expect(accounts.sort(), 'one entry per real account, none masked').toEqual(['DH3747', 'ZG0790']);
  await page.keyboard.press('Escape');

  const gridText = await page.locator('.mp-bucket-holdings').innerText();
  expect(gridText).not.toMatch(/[A-Z]\d?#{4}/);

  const leftover = await page.evaluate(() => localStorage.getItem('rbq.cache.holdings'));
  expect(leftover === null || !leftover.includes('####')).toBe(true);
});
