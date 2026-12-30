/**
 * order_book_feed_cap.spec.js (#56)
 *
 * The orders page asks for 300 algo orders (not 100). A full feed marks the count
 * badge with "+" and its InfoHint says "Showing the last 300 algo orders".
 * Opens /orders with mocked APIs.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const algoRow = (i) => ({
  id: i, account: 'ZG####', symbol: 'NIFTYFUT', exchange: 'NFO', transaction_type: 'BUY',
  quantity: 50, status: 'CANCELLED', mode: 'paper', engine: 'paper',
  created_at: new Date(Date.now() - i * 1000).toISOString(),
});

async function mock(page, algoCount, seen) {
  await page.route('**/api/orders/**', async (route) => {
    const url = route.request().url();
    if (route.request().method() !== 'GET') { await route.continue(); return; }
    const json = (b) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(b) });
    if (url.includes('/orders/algo/recent')) {
      seen.push(url);
      return json(Array.from({ length: algoCount }, (_, i) => algoRow(i + 1)));
    }
    if (url.includes('/orders/chases/active') || url.includes('/orders/events/recent')) return json([]);
    if (url.includes('/orders/gtts')) return json({ gtts: [], count: 0 });
    if (/\/api\/orders\/?(\?.*)?$/.test(url)) {
      return json({ rows: [], refreshed_at: new Date().toISOString(), stale_accounts: [] });
    }
    await route.continue();
  });
}

test('a full algo feed shows the "last 300" note and requests n=300', async ({ page }) => {
  const seen = [];
  await loginAsAdmin(page);
  await mock(page, 300, seen);
  await page.goto('/orders');
  const badge = page.locator('.ob-count');
  await expect(badge).toHaveText(/\+$/);
  await expect(page.getByText(/Showing the last/)).toHaveCount(0);
  await page.locator('.ob-root .card-header .info-btn').first().click();
  await expect(page.locator('.info-popout')).toContainText('last 300 algo orders');
  expect(seen.some((u) => u.includes('n=300'))).toBe(true);
  const box = await badge.boundingBox();
  expect(box.x + box.width).toBeLessThanOrEqual((page.viewportSize()?.width ?? 0) + 1);
});

test('a short algo feed shows no cap note', async ({ page }) => {
  await loginAsAdmin(page);
  await mock(page, 5, []);
  await page.goto('/orders');
  await expect(page.locator('.ob-root')).toBeVisible();
  await expect(page.locator('.ob-count')).toHaveText('5');
  await page.locator('.ob-root .card-header .info-btn').first().click();
  await expect(page.locator('.info-popout')).not.toContainText('Showing the last');
});
