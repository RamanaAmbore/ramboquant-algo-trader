/**
 * Order management from /orders (OrderBook cards).
 *
 * An OPEN broker order renders an OrderCard with inline Modify / Cancel /
 * Reconcile icon buttons (OrderBook.svelte `actions` snippet). Modify raises
 * `lp:modify-order`, which the page turns into the shared SymbolPanel ticket
 * with action='modify' (side locked; submit goes to PUT /api/orders/{id}).
 *
 * Deterministic by construction: the broker order book and the deploy-branch
 * status are mocked, so the spec no longer depends on whether the live dev
 * account happens to hold an OPEN order today (the old version silently
 * skipped on quiet days) — and no real order is ever touched.
 *
 * The Modify/Cancel buttons are UX-disabled off the prod branch ("Live
 * orders are managed from prod"); the branch is mocked as 'main' for the
 * action tests and as 'dev' for the lock test.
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

test.describe('Order management · /orders page', () => {
  test('page loads: order book card for the open order', async ({ page }) => {
    const card = await openOrdersPage(page, 'main');
    await expect(card).toContainText('NIFTY');
    await expect(card).toContainText('ZG0790');
    // The Order Book scroller + its status chips are mounted (Activity log
    // itself now lives behind the header Log button / ActivityLogModal).
    await expect(page.locator('.ob-scroll').first()).toBeVisible({ timeout: TIMEOUT });
  });

  test('Modify on an open order opens the ticket in modify mode', async ({ page }) => {
    const card = await openOrdersPage(page, 'main');
    const modify = card.getByRole('button', { name: 'Modify' });
    await expect(modify).toBeEnabled();
    await modify.click();

    // SymbolPanel modal opens pre-filled for the order (action = modify).
    const modal = page.locator('.canonical-modal-panel.oes-modal').first()  // (the page also hosts an inline .oes-modal-inline entry shell);
    await expect(modal).toBeVisible({ timeout: TIMEOUT });
    await expect(modal).toContainText('NIFTY26DEC25000CE');
    // Modify mode locks the side: both SideToggle buttons disabled, the
    // order's own side (BUY) is the pressed one.
    const buy = modal.locator('.ot-side-buy');
    const sell = modal.locator('.ot-side-sell');
    await expect(buy).toBeDisabled({ timeout: TIMEOUT });
    await expect(sell).toBeDisabled();
    await expect(buy).toHaveAttribute('aria-pressed', 'true');
  });

  test('Cancel on an open order is offered (visible + enabled) — never clicked', async ({ page }) => {
    const card = await openOrdersPage(page, 'main');
    // Not clicked: cancelling would mutate real order state.
    const cancel = card.getByRole('button', { name: 'Cancel' });
    await expect(cancel).toBeVisible();
    await expect(cancel).toBeEnabled();
  });

  test('off the prod branch the Modify/Cancel buttons are locked with the explanatory tooltip', async ({ page }) => {
    const card = await openOrdersPage(page, 'dev');
    for (const name of ['Modify', 'Cancel']) {
      const btn = card.getByRole('button', { name });
      await expect(btn).toBeDisabled();
      await expect(btn).toHaveAttribute('title', 'Live orders are managed from prod');
    }
  });
});
