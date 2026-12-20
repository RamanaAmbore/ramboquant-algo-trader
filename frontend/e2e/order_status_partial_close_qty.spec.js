/**
 * order_status_partial_close_qty.spec.js
 *
 * Operator 2026-12-16: "when you close partial positions, the order status
 * ticket does not show the correct qty". The chase table printed the raw
 * total (no filled progress) and a partly filled resting order showed its
 * full size. All order-status surfaces now read order/orderQty.js.
 *
 * Opens /pulse, right-clicks the Order button (chase drawer) with route-mocked
 * chases + pending orders, and asserts the rendered Qty cells.
 *
 * Run: npx playwright test e2e/order_status_partial_close_qty.spec.js \
 *      --project=chromium-desktop --project=mobile-portrait
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60000);

test('chase drawer Qty shows filled/total for a partly filled close and total for a fresh one', async ({ page }) => {
  await loginAsAdmin(page);
  const nowSec = Math.floor(Date.now() / 1000);
  const base = { account: 'T1', transaction_type: 'SELL', current_limit: 102, initial_price: 100,
    attempts: 2, status: 'OPEN', next_attempt_at: nowSec + 12, mode: 'live', child_order_ids: [] };
  const chases = [
    { ...base, id: 9201, symbol: 'RBQ-PARTCLOSE', quantity: 50, filled_quantity: 30 },
    { ...base, id: 9202, symbol: 'RBQ-FRESHCLOSE', quantity: 20, filled_quantity: 0 },
  ];
  await page.route('**/api/charts/paper-status', (r) => r.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ enabled: true, open_order_count: 0, branch: 'main' }) }));
  await page.route('**/api/orders/**', async (route) => {
    const url = route.request().url();
    const json = (b) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(b) });
    if (route.request().method() !== 'GET') return route.continue();
    if (url.includes('/orders/chases/active')) return json(chases);
    if (url.includes('/orders/events/recent') || url.includes('/orders/algo/recent')) return json([]);
    if (url.includes('/orders/gtts')) return json({ gtts: [], count: 0 });
    if (/\/api\/orders\/?(\?.*)?$/.test(url)) return json({ rows: [], refreshed_at: new Date().toISOString() });
    return route.continue();
  });
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  const orderBtn = page.locator('.pha-order:visible').first();
  await expect(orderBtn).toBeVisible({ timeout: 15_000 });
  await orderBtn.click({ button: 'right' });

  const part = page.locator('.chd-drawer .cc-row', { hasText: 'RBQ-PARTCLOSE' });
  await expect(part).toBeVisible({ timeout: 10_000 });
  await expect(part.locator('.cc-col-qty')).toHaveText('30/50');
  await expect(part.locator('.cc-col-qty')).toHaveAttribute('title', /30 of 50 contracts filled, 20 remaining/);
  const fresh = page.locator('.chd-drawer .cc-row', { hasText: 'RBQ-FRESHCLOSE' });
  await expect(fresh.locator('.cc-col-qty')).toHaveText('20');
});
