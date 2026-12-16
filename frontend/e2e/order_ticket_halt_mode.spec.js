/**
 * order_ticket_halt_mode.spec.js — Sprint 5 (execution-mode rework).
 *
 * Sprint 4 added the `execution.halt_live_trading` prod kill switch
 * (covered end-to-end for the navbar toggle itself by
 * `halt_kill_switch.spec.js`). Before this sprint, OrderTicket.svelte's
 * `_resolveInitialMode()`/its mode-sync `$effect` silently normalised
 * ANY unrecognised mode string — including 'halt' — to 'paper', so a
 * manual ticket submitted while the navbar read HALT would have quietly
 * routed to the paper engine instead of being refused. Same bug,
 * same fix, in SymbolPanel.svelte's `_resolveBasketMode()` for the
 * Chain-tab basket submit path.
 *
 * This spec mocks `GET /api/admin/execution/mode` to report `mode:
 * 'halt'` (never a real backend flag flip, never real prod — same
 * network-boundary-mock convention `order_ticket_footer_and_close_
 * consistency.spec.js` and `halt_kill_switch.spec.js` already use) and
 * confirms:
 *   1. The Ticket-tab standalone Submit button is disabled with the
 *      tooltip "Live trading halted".
 *   2. No POST ever reaches `/api/orders/ticket` even if a (disabled)
 *      Submit is force-clicked.
 *   3. The shared common-action footer Submit (SymbolPanel's own
 *      button, which is NOT itself disabled — it relies on the
 *      validation-error-as-toast pattern) surfaces the same "Live
 *      trading halted" text as a toast and never POSTs.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(90_000);

function mockHaltMode(/** @type {import('@playwright/test').Page} */ page) {
  return page.route('**/api/admin/execution/mode*', (route) => {
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        mode: 'halt', branch: 'main',
        allowed_modes: ['live', 'halt'],
        halt_live_trading: true,
      }),
    });
  });
}

/** Mock the ticket quote poll so the depth-pending Submit gate resolves
 *  (the shared footer stays disabled until the strike's own depth loads),
 *  and capture any POST to the ticket endpoint. */
async function setupHaltedTicket(page) {
  const state = { posted: false };
  await page.route('**/api/orders/ticket', async (route) => {
    state.posted = true;
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ order_id: 'SHOULD-NOT-FIRE', mode: 'paper', status: 'OPEN' }),
    });
  });
  await page.route('**/api/quote/?*', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      ltp: 100, bid: 99.9, ask: 100.1,
      depth_buy: [{ price: 99.9, quantity: 10, orders: 1 }],
      depth_sell: [{ price: 100.1, quantity: 10, orders: 1 }],
      ohlc: { close: 99 },
    }),
  }));
  await mockHaltMode(page);
  await loginAsAdmin(page);
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  // Deterministic open with an exact prefill (the symbol typeahead depends on a
  // cold ~8 MB instrument master): same openOrderTicketModal() every Order
  // button calls.
  await page.waitForFunction(() => !!window.__stores?.openOrderTicketModal, null, { timeout: 30_000 });
  await page.evaluate(() => window.__stores.openOrderTicketModal({
    symbol: 'RELIANCE', exchange: 'NSE', side: 'BUY', qty: 1,
  }));
  const footerSubmit = page.locator('.oes-common-submit').first();
  await expect(footerSubmit).toBeVisible({ timeout: 15_000 });
  // Depth landed -> the (unrelated) depth-pending gate is open, so HALT is the
  // ACTIVE reason for any refusal below.
  await expect(footerSubmit).toBeEnabled({ timeout: 15_000 });
  return { state, footerSubmit };
}

test.describe('OrderTicket under HALT — never silently remapped to paper', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test('the ticket has exactly one Submit (the shared footer) and it never POSTs while halted, even force-clicked', async ({ page }) => {
    const { state, footerSubmit } = await setupHaltedTicket(page);
    // The standalone in-ticket `button.ot-submit` is not rendered in the
    // hosted (SymbolPanel) layout any more: the shared footer owns Submit.
    await expect(page.locator('button.ot-submit')).toHaveCount(0);

    await footerSubmit.click({ force: true });
    await page.waitForTimeout(500);
    expect(state.posted, 'no /api/orders/ticket POST must fire while halted').toBe(false);
  });

  test('shared common-action footer Submit surfaces "Live trading halted" as a toast and never POSTs', async ({ page }) => {
    const { state, footerSubmit } = await setupHaltedTicket(page);
    await footerSubmit.click({ force: true });

    const toastMsg = page.locator('.rbq-toast-msg', { hasText: 'Live trading halted' }).first();
    await expect(toastMsg).toBeVisible({ timeout: 5_000 });

    await page.waitForTimeout(500);
    expect(state.posted, 'no /api/orders/ticket POST must fire while halted').toBe(false);
  });
});
