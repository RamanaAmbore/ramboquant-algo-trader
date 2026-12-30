/**
 * Modify mode names its contract in the action bar, on phones and desktop.
 *
 * The header picker truncates a long tradingsymbol on a phone, so the order
 * line above the buttons carries the exact contract of the order being
 * modified. toContainText passes on clipped text, hence the overflow check.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const TIMEOUT = 30_000;

/** IST wall-clock "now" in the format OrderBook's session filter parses. */
function nowIst() {
  return new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 19).replace('T', ' ');
}

const OPEN_ORDER = () => ({
  order_id: '260101000012345',
  tradingsymbol: 'NIFTY26DEC25000CE',
  exchange: 'NFO',
  transaction_type: 'BUY',
  status: 'OPEN',
  quantity: 75,
  filled_quantity: 0,
  pending_quantity: 75,
  price: 100.5,
  average_price: 0,
  trigger_price: 0,
  order_type: 'LIMIT',
  product: 'NRML',
  variety: 'regular',
  account: 'ZG0790',
  order_timestamp: nowIst(),
});

async function mockBook(page, branch) {
  await page.route('**/api/charts/paper-status', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ branch, enabled: false, active: false }),
  }));
  await page.route(/\/api\/orders\/?(\?.*)?$/, (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows: [OPEN_ORDER()], refreshed_at: new Date().toISOString() }),
    });
  });
  await page.route('**/api/orders/algo/recent**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: '[]',
  }));
}

async function openOrdersPage(page, branch) {
  await loginAsAdmin(page);
  await mockBook(page, branch);
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
  const card = page.locator('.order-card').first();
  await expect(card).toBeVisible({ timeout: TIMEOUT });
  await expect(card).toContainText('OPEN');
  return card;
}

test('Modify mode shows the whole tradingsymbol, unclipped', async ({ page }) => {
  const card = await openOrdersPage(page, 'main');
  await card.getByRole('button', { name: 'Modify' }).click();
  const modal = page.locator('.canonical-modal-panel.oes-modal').first();
  const line = modal.getByTestId('submit-summary');
  await expect(line).toContainText('NIFTY26DEC25000CE', { timeout: TIMEOUT });
  await expect(line).toBeInViewport();
  expect(await line.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
});
