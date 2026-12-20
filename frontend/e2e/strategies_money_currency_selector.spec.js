/**
 * strategies_money_currency_selector.spec.js
 *
 * The strategies page used its own private `_fmtInr` (hard-coded INR, lowercase
 * k). It now routes through the currency-aware moneyCompact(), so the navbar
 * currency selector converts its Realised / Unrealised / Capacity cells and a
 * switch back restores the exact INR text. Mocked APIs only; own port via
 * PLAYWRIGHT_BASE_URL; no networkidle.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { mockSimApi } from './fixtures/simApi.js';

test.setTimeout(60_000);

const ROW = { id: 7, slug: 'alpha', name: 'Alpha', owner_username: 'rambo', open_order_count: 1, closed_order_count: 2,
  realised_pnl: 50_000, unrealised_pnl: 1_000, capacity_cap_inr: 100_000, target_volatility: 0.1, is_active: true };

test('strategies money cells follow the navbar currency selector and restore INR exactly', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await mockSimApi(page);
  await page.route('**/api/meta/fx-rates**', (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ base: 'INR', rates: { USD: 0.012 }, as_of: new Date().toISOString() }) }));
  await page.route(/\/api\/strategies\/?(\?.*)?$/, (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ rows: [ROW] }) }));
  await page.goto('/strategies', { waitUntil: 'domcontentloaded' });

  const row = page.locator('tr', { hasText: 'Alpha' }).first();
  const realised = row.locator('td.algo-table-num').nth(2);
  await expect(realised).toHaveText('₹50K', { timeout: 20_000 });
  await expect(row.locator('td.algo-table-num').nth(3)).toHaveText('₹1K');

  await page.locator('.currency-trigger:visible').first().click();
  await page.locator('.currency-combo-item', { hasText: 'USD' }).first().click();
  await expect(realised).toHaveText('$600', { timeout: 10_000 });
  await expect(row.locator('td.algo-table-num').nth(3)).toHaveText('$12.00');

  await page.locator('.currency-trigger:visible').first().click();
  await page.locator('.currency-combo-item', { hasText: 'IN' }).first().click();
  await expect(realised).toHaveText('₹50K', { timeout: 10_000 });
});
