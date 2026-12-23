/**
 * order_modify_qty_omitted.spec.ts
 *
 * Regression guard for audit defect C1 (2026-09): the order-modify ticket
 * rebuilt `quantity` from the order-book row's `_lots × _lotSize` and always
 * sent it in the PUT payload, even when the operator only changed price.
 * Combined with a backend normalization gap (fixed separately), a
 * price-only edit on a resting MCX order could silently resize it
 * (1-lot CRUDEOILM → 10 lots).
 *
 * Frontend defense-in-depth fix: `buildModifyPayload` in
 * `orderTicketSubmit.js` now omits `quantity` from the PUT body whenever
 * the ticket's resolved qty equals the order's original (untouched) qty —
 * only a genuine, intentional resize includes the field.
 *
 * Five quality dimensions (feedback_test_dimensions.md):
 *  1. SSOT       — buildModifyPayload is the single place the PUT body is
 *                  assembled; asserted via the actual network request, not
 *                  a mocked internal.
 *  2. Perf       — modal opens + PUT fires within a few seconds (network
 *                  fully mocked, no real broker).
 *  3. Stale      — grep-style: quantity must be ABSENT from the body, not
 *                  merely equal to the old value by coincidence.
 *  4. Reusable   — reuses the OPEN-order mock + OrderCard Modify flow of
 *                  order-modify-cancel.spec.ts.
 *  5. UX         — price-only edit still succeeds (submit button enabled,
 *                  no validation block) while quantity stays untouched.
 *
 * The broker order book, branch and ticket envelope (quote / preflight / mode)
 * are mocked and the modify ticket is opened through the real UI (OrderCard
 * Modify button), so there is no live API, no login and no silent skip.
 *
 * Run:
 *   npx playwright test e2e/order_modify_qty_omitted.spec.ts --workers=1
 */

import { test, expect, Page } from '@playwright/test';
// @ts-ignore - plain JS fixtures
import { loginAsAdmin } from './fixtures/auth.js';
// @ts-ignore
import { mockTicketEnv, TICKET_ACCT, TICKET_SYM } from './fixtures/ticketEnv.js';
// @ts-ignore
import { mockChainInstruments } from './fixtures/chainInstruments.js';

// Resting order: 75 contracts NIFTY (1 lot). A price-only edit must never
// resend `quantity` in the PUT payload.
const ORIGINAL_QTY = 75;
const ORDER_ID     = 'SYNTH-MODIFY-QTY-1';

function nowIst() {
  return new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 19).replace('T', ' ');
}

const OPEN_ORDER = () => ({
  order_id: ORDER_ID,
  tradingsymbol: TICKET_SYM,
  exchange: 'NFO',
  transaction_type: 'BUY',
  status: 'OPEN',
  quantity: ORIGINAL_QTY,
  filled_quantity: 0,
  pending_quantity: ORIGINAL_QTY,
  price: 25000,
  average_price: 0,
  trigger_price: 0,
  order_type: 'LIMIT',
  product: 'NRML',
  variety: 'regular',
  account: TICKET_ACCT,
  order_timestamp: nowIst(),
});

async function openModifyTicket(page: Page) {
  await loginAsAdmin(page);
  await mockTicketEnv(page);
  // Resolve the near-month NIFTY future's lot size (75) so 75 contracts = 1 lot.
  await mockChainInstruments(page);
  await page.route('**/api/charts/paper-status', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ branch: 'main', enabled: false, active: false }),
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
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
  const card = page.locator('.order-card').first();
  await expect(card).toBeVisible({ timeout: 30_000 });
  await card.getByRole('button', { name: 'Modify' }).click();
  const modal = page.locator('.canonical-modal-panel.oes-modal').first();
  await expect(modal).toBeVisible({ timeout: 30_000 });
  return modal;
}

test('price-only modify: PUT payload omits quantity', async ({ page }) => {
  let capturedBody: any = null;
  await page.route(`**/api/orders/${ORDER_ID}`, async (route) => {
    if (route.request().method() !== 'PUT') { await route.continue(); return; }
    try { capturedBody = route.request().postDataJSON(); } catch { capturedBody = null; }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ order_id: ORDER_ID, status: 'ok' }),
    });
  });

  const modal = await openModifyTicket(page);

  // Operator touches ONLY the price field — quantity/lots are never
  // interacted with.
  const priceInput = modal.locator('#ot-price');
  await expect(priceInput).toBeVisible({ timeout: 5000 });
  await priceInput.fill('25050');
  await priceInput.blur();

  const submitBtn = modal.locator('.oes-common-submit').first();
  await expect(submitBtn).toBeEnabled({ timeout: 3000 });
  const putSent = page.waitForRequest((r) => r.method() === 'PUT' && r.url().includes(`/api/orders/${ORDER_ID}`), { timeout: 10_000 });
  await submitBtn.click();
  await putSent;

  expect(capturedBody, 'PUT /api/orders/{id} was never sent').not.toBeNull();
  expect(capturedBody).not.toHaveProperty('quantity');
  expect(capturedBody.price).toBeCloseTo(25050, 0);
});

test('genuine quantity change: PUT payload includes the new quantity', async ({ page }) => {
  let capturedBody: any = null;
  await page.route(`**/api/orders/${ORDER_ID}`, async (route) => {
    if (route.request().method() !== 'PUT') { await route.continue(); return; }
    try { capturedBody = route.request().postDataJSON(); } catch { capturedBody = null; }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ order_id: ORDER_ID, status: 'ok' }),
    });
  });

  const modal = await openModifyTicket(page);

  // Operator bumps the lot stepper (a real, intentional resize) — find the
  // "+" stepper inside the qty control (QtyInput.svelte: `ot-lots-step`
  // with aria-label "Increase lots" / "Increase qty") and click it once.
  const qtyStepperUp = modal.locator('.ot-lots-step[aria-label^="Increase"]').first();
  await expect(qtyStepperUp).toBeVisible({ timeout: 5000 });
  await qtyStepperUp.click();

  const submitBtn = modal.locator('.oes-common-submit').first();
  await expect(submitBtn).toBeEnabled({ timeout: 3000 });
  const putSent = page.waitForRequest((r) => r.method() === 'PUT' && r.url().includes(`/api/orders/${ORDER_ID}`), { timeout: 10_000 });
  await submitBtn.click();
  await putSent;

  expect(capturedBody, 'PUT /api/orders/{id} was never sent').not.toBeNull();
  expect(capturedBody).toHaveProperty('quantity');
  expect(capturedBody.quantity).not.toBe(ORIGINAL_QTY);
});
