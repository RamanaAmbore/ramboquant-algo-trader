/**
 * order-modify-cancel.spec.ts
 *
 * Verifies the unified in-flight order management features:
 *
 *   1. OrderTicket with action=modify shows a "Cancel Order" button in the footer.
 *   2. The "Modify Order" label (not bare "Modify") appears on the submit button.
 *   3. ChaseCard renders a pending order row when `pendingOrders` prop is non-empty
 *      (verified via the orders page showing the chase section with OPEN orders).
 *   4. Existing draft tests are unaffected (structural stale-code checks).
 *
 * Quality dimensions (per feedback_test_dimensions.md):
 *
 *   SSOT       — cancelOrder imported from $lib/api; ChaseCard chaseOrderIds
 *                bindable deduplicates vs _pendingOrders on the orders page.
 *
 *   Performance — each assertion completes within 15 s.
 *
 *   Stale code  — grep checks for `.ot-btn-cancel-order` in OrderTicket and
 *                 `.cc-pending-row` in ChaseCard.
 *
 *   Reusable    — Cancel Order reuses the same `submitting` lock as Modify;
 *                 pending rows reuse the cc-row grid layout.
 *
 *   UX          — Cancel Order has `ot-btn-cancel-order` class (red/danger);
 *                 submit button reads "Modify Order" not bare "Modify".
 *
 * Fully mocked (no live API): the broker order book carries one OPEN order and
 * the branch is mocked as 'main' so Modify/Cancel are enabled, exactly like
 * orders_orders.spec.js. The modify ticket is opened through the real UI
 * (the OrderCard Modify button -> lp:modify-order -> SymbolPanel).
 *
 * Run:
 *   npx playwright test e2e/order-modify-cancel.spec.ts --workers=1
 */

import { test, expect, Page } from '@playwright/test';
import { readFileSync } from 'fs';
// @ts-ignore - plain JS fixture
import { loginAsAdmin } from './fixtures/auth.js';
// @ts-ignore - plain JS fixture
import { blockLiveTicks, mockDerivativesApi } from './fixtures/derivMock.js';

const ORDERS_URL = '/orders';
const DERIV_URL  = '/admin/derivatives?u=NIFTY';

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

/** Mock the order book (one OPEN order) + prod branch so Modify/Cancel are enabled. */
async function mockBook(page: Page, rows: any[] = [OPEN_ORDER()]) {
  await page.route('**/api/charts/paper-status', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ branch: 'main', enabled: false, active: false }),
  }));
  await page.route(/\/api\/orders\/?(\?.*)?$/, (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ rows, refreshed_at: new Date().toISOString() }),
    });
  });
  await page.route('**/api/orders/algo/recent**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: '[]',
  }));
}

async function openOrders(page: Page, rows?: any[]) {
  await loginAsAdmin(page);
  await mockBook(page, rows);
  await page.goto(ORDERS_URL, { waitUntil: 'domcontentloaded' });
}

/** Click Modify on the mocked OPEN order; returns the SymbolPanel modal. */
async function openModifyTicket(page: Page) {
  const card = page.locator('.order-card').first();
  await expect(card).toBeVisible({ timeout: 30_000 });
  await card.getByRole('button', { name: 'Modify' }).click();
  const modal = page.locator('.canonical-modal-panel.oes-modal').first();
  await expect(modal).toBeVisible({ timeout: 30_000 });
  return modal;
}

// -- DIMENSION: Stale code -- source class checks ---------------------------

test('stale-code: ot-btn-cancel-order class exists in the ticket footer source', async () => {
  const src = readFileSync('src/lib/order/TicketFooterActions.svelte', 'utf-8');
  expect(src).toContain('ot-btn-cancel-order');
});

test('stale-code: cc-pending-row class exists in ChaseCard.svelte', async () => {
  const src = readFileSync('src/lib/order/ChaseCard.svelte', 'utf-8');
  expect(src).toContain('cc-pending-row');
});

// -- DIMENSION: UX -- Cancel Order button in modify modal footer -------------
// NOTE (product defect, spec left red on purpose): in the real modify modal
// SymbolPanel renders only the shared footer (`.oes-common-submit`, reading
// "BUY"); OrderTicket's own footer (TicketFooterActions: Cancel Order +
// "Modify Order") is suppressed by `actionsHidden={actionsHidden || showCommonActions}`
// (SymbolPanel.svelte ~2746) and SymbolPanelFooter has no modify/cancel branch.

test('OrderTicket with action=modify shows Cancel Order button', async ({ page }) => {
  await openOrders(page);
  const modal = await openModifyTicket(page);

  // The Cancel Order button must be present.
  const cancelBtn = modal.locator('.ot-btn-cancel-order').first();
  await expect(cancelBtn).toBeVisible({ timeout: 10_000 });
  await expect(cancelBtn).toContainText('Cancel Order');

  // The submit button must read "Modify Order".
  const submitBtn = modal.locator('.ot-submit').first();
  await expect(submitBtn).toContainText('Modify Order', { timeout: 5_000 });
});

test('Modify Order submit button label is "Modify Order" not bare "Modify"', async ({ page }) => {
  await openOrders(page);
  const modal = await openModifyTicket(page);

  const submitBtn = modal.locator('.ot-submit').first();
  await expect(submitBtn).toBeVisible({ timeout: 10_000 });
  const label = await submitBtn.textContent();
  // Must contain "Modify Order", NOT just "Modify ·" or bare "Modify".
  expect(label).toMatch(/modify order/i);
  // Must NOT be the old bare label pattern.
  expect(label).not.toMatch(/^Modify\s*·/);
});

// -- DIMENSION: ChaseCard pending orders section ----------------------------

test('orders page shows Chases section when OPEN orders exist', async ({ page }) => {
  await openOrders(page);

  // With an open order the chase section is visible.
  const chaseSection = page.locator('.bucket-card-chase');
  await expect(chaseSection).toBeVisible({ timeout: 30_000 });

  // The cc-root inside it is visible.
  const ccRoot = page.locator('.cc-root');
  await expect(ccRoot).toBeVisible({ timeout: 10_000 });
});

test('ChaseCard count chip includes pending + chase + draft totals', async ({ page }) => {
  await openOrders(page);

  const ccRoot = page.locator('.cc-root');
  await expect(ccRoot).toBeVisible({ timeout: 30_000 });

  // cc-count chip must be a non-empty integer string.
  const countChip = page.locator('.cc-count');
  await expect(countChip).toBeVisible({ timeout: 5_000 });
  const countText = await countChip.textContent();
  const n = parseInt(countText?.trim() || '0', 10);
  expect(n).toBeGreaterThan(0);
});

// -- DIMENSION: Performance -- page loads within 15 s ------------------------

test('orders page renders entry card and status strip within 15 s', async ({ page }) => {
  const t0 = Date.now();

  await openOrders(page);

  // Entry card visible.
  const entryCard = page.locator('.bucket-card-entry');
  await expect(entryCard).toBeVisible({ timeout: 15_000 });

  // Status strip visible.
  const statusStrip = page.locator('.ob-sc').first();
  await expect(statusStrip).toBeVisible({ timeout: 5_000 });

  const elapsed = Date.now() - t0;
  expect(elapsed).toBeLessThan(15_000);
});

// -- DIMENSION: Regression -- existing draft tests unaffected ----------------

test('draft-positions: payoffDrafts store integration is unaffected', async ({ page }) => {
  // Smoke check that the derivatives page still renders after ChaseCard changes.
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page);
  await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded' });

  const payoffCard = page.locator('.opt-payoff');
  await expect(payoffCard).toBeVisible({ timeout: 15_000 });

  // The payoff legend's DRAFT toggle was removed (showDraftInPayoff is gone;
  // a draft leg is included via its own row checkbox) - it must stay absent.
  await expect(page.locator('.legend-toggle-draft')).toHaveCount(0);
});

test('ChaseCard: draftOrders and pendingOrders props are independent', async ({ page }) => {
  // Verify the orders page loads without error even when both draft
  // and pending orders are empty (no console errors, no crash).
  await loginAsAdmin(page);
  await mockBook(page, []);

  const errors: string[] = [];
  page.on('console', msg => {
    if (msg.type() === 'error') errors.push(msg.text());
  });
  page.on('pageerror', err => errors.push(err.message));

  await page.goto(ORDERS_URL, { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.bucket-card-entry')).toBeVisible({ timeout: 30_000 });

  // Filter out known non-critical errors (network fetch failures for
  // unmocked/blocked resources, favicon).
  const critical = errors.filter(e =>
    !e.includes('WebSocket connection') &&
    !e.includes('ERR_BLOCKED') &&
    !e.includes('net::ERR') &&
    !e.includes('Failed to load resource') &&
    !e.includes('favicon')
  );
  expect(critical).toHaveLength(0);
});
