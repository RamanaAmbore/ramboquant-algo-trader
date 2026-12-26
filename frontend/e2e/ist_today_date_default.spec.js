/**
 * #80 (DRV-23): pages default "today" from the IST calendar date, not UTC.
 * Clock fixed at 01:10 IST on 2026-12-27 (= 19:40 UTC on 2026-12-26), where
 * the old `toISOString().slice(0,10)` read 2026-12-26. All APIs mocked.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';

test('admin history date filters default from the IST date at 01:10 IST', async ({ page }) => {
  await page.goto(`${BASE}/signin`, { waitUntil: 'domcontentloaded' });
  await loginAsAdmin(page);
  await page.route('**/api/admin/history/**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ rows: [], total: 0, counts: {}, summary: {} }) }));
  await page.clock.setFixedTime(new Date('2026-12-26T19:40:00Z'));
  await page.goto(`${BASE}/admin/history`, { waitUntil: 'domcontentloaded' });
  const dates = page.locator('input[type="date"].hist-finput');
  await expect(dates.nth(1)).toHaveValue('2026-12-27', { timeout: 15_000 });
  await expect(dates.nth(0)).toHaveValue('2026-11-27');
});
