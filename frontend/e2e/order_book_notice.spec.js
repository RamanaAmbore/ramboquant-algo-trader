/**
 * order_book_notice.spec.js (#56 G8, G17)
 *
 * The order book says so when an account's rows are the last snapshot because
 * its broker fetch failed, and when rows from a previous session still show a
 * working state. Opens /orders with mocked APIs on desktop and mobile.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const OLD = new Date(Date.now() - 3 * 24 * 3600 * 1000).toISOString();

async function mock(page, { stale = [], rows = [] } = {}) {
  await page.route('**/api/orders/**', async (route) => {
    const url = route.request().url();
    if (route.request().method() !== 'GET') { await route.continue(); return; }
    const json = (b) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(b) });
    if (url.includes('/orders/chases/active') || url.includes('/orders/events/recent')
        || url.includes('/orders/algo/recent')) return json([]);
    if (url.includes('/orders/gtts')) return json({ gtts: [], count: 0 });
    if (/\/api\/orders\/?(\?.*)?$/.test(url)) {
      return json({ rows, refreshed_at: new Date().toISOString(), stale_accounts: stale });
    }
    await route.continue();
  });
}

const ROW = {
  order_id: 'B1', account: 'ZG####', exchange: 'NFO', tradingsymbol: 'NIFTYFUT',
  transaction_type: 'BUY', quantity: 50, pending_quantity: 50, filled_quantity: 0,
  price: 100, trigger_price: 0, average_price: 0, status: 'OPEN', order_type: 'LIMIT',
  product: 'NRML', variety: 'regular', order_timestamp: OLD,
};

test('stale account and past-session open row are both announced', async ({ page }) => {
  await loginAsAdmin(page);
  await mock(page, { stale: ['ZG####'], rows: [ROW] });
  await page.goto('/orders');
  const note = page.locator('[data-testid="order-book-notice"]');
  await expect(note).toBeVisible();
  await expect(note.locator('[data-kind="stale"]')).toContainText('ZG####');
  await expect(note.locator('[data-kind="past-session"]')).toContainText('1 order');
  const box = await note.boundingBox();
  const vw = page.viewportSize()?.width ?? 0;
  expect(box.x + box.width).toBeLessThanOrEqual(vw + 1);
});

test('no notice when the book is clean and current', async ({ page }) => {
  await loginAsAdmin(page);
  await mock(page, { rows: [{ ...ROW, order_timestamp: new Date().toISOString() }] });
  await page.goto('/orders');
  await expect(page.locator('.ob-root')).toBeVisible();
  await expect(page.locator('[data-testid="order-book-notice"]')).toHaveCount(0);
});
