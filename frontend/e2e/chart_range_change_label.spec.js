/**
 * chart_range_change_label.spec.js (#187): the chart header percent is the move
 * across the loaded range (first close to last close), so it says which range
 * and keeps the minus sign on the rupee figure. All APIs mocked.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test('header percent is labelled as a range change, with a signed rupee move', async ({ page }) => {
  await loginAsAdmin(page);
  const bar = (d, close) => ({ ts: `2026-12-${d}T00:00:00+05:30`, date: `2026-12-${d}`, open: close, high: close, low: close, close, volume: 1 });
  await page.route('**/api/**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], items: [] }) }));
  await page.route('**/api/options/historical**', (route) => route.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ symbol: 'RELIANCE', bars: [bar('01', 2000), bar('02', 1950), bar('03', 1900)] }) }));
  await page.goto('/charts?symbol=RELIANCE', { waitUntil: 'domcontentloaded' });
  const pct = page.locator('.cw-info-pct').first();
  await expect(pct).toContainText(/1[DWMY]|3M|6M/, { timeout: 30_000 });
  await expect(pct).toContainText('chg');
  await expect(pct).toContainText('-5.00%');
  await expect(pct).toContainText('−₹100');
});
