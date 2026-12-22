/**
 * Order placement from /orders page — mocked submit path.
 *
 * Mounts /orders, then submits a paper ticket from it with the order POST
 * mocked. Asserts the request body and the reject toast. The live backend
 * round trip (AlgoOrder row persistence) lives in
 * order_placement_from_orders.live.spec.js.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockTicketEnv, openOrdersTicket, pickSideAndQty, submitUntilSent, TICKET_SYM } from './fixtures/ticketEnv.js';
import { mockInstrumentMaster, DEFAULT_INSTRUMENTS } from './fixtures/instrumentMaster.js';
import { draftInstrumentItems } from './fixtures/draftsMock.js';

test.describe('Order placement from /orders', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockTicketEnv(page);
    await mockInstrumentMaster(page, { items: [...DEFAULT_INSTRUMENTS, ...draftInstrumentItems([{ symbol: TICKET_SYM, exchange: 'NFO' }])] });
  });

  test('1: /orders page mounts with Orders title chip', async ({ page }) => {
    await page.goto('/orders');
    const title = page.locator('.page-title-chip', { hasText: /^Orders$/ }).first();
    await expect(title).toBeVisible({ timeout: 12_000 });
  });

  test('2: a paper ticket from /orders posts mode paper and a broker reject shows the Order failed toast', async ({ page }) => {
    const posts = [];
    await page.route('**/api/orders/ticket', async (route) => {
      if (route.request().method() !== 'POST') { await route.continue(); return; }
      posts.push(route.request().postDataJSON());
      await route.fulfill({ status: 422, contentType: 'application/json', body: JSON.stringify({ detail: 'Insufficient margin for this order' }) });
    });
    const submit = await openOrdersTicket(page, { mock: false });
    await pickSideAndQty(page, 'BUY');
    await submitUntilSent(page, submit);

    await expect.poll(() => posts.length, { message: 'ticket POST must fire' }).toBe(1);
    expect(posts[0]?.mode, 'paper ticket posts mode paper').toBe('paper');
    expect(posts[0]?.side, 'posted side must be BUY').toBe('BUY');
    await expect(page.getByText(/Order failed/).first(), 'reject must surface as the Order failed toast').toBeVisible({ timeout: 10_000 });
  });
});
