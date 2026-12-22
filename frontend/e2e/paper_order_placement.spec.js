/**
 * Paper order placement — UI anchor (gate). The backend round trip (test 2) lives
 * in paper_order_placement.live.spec.js, which runs only against the real dev backend.
 *
 * Paper order placement — end-to-end via /api/orders/ticket.
 *
 * Verifies that submitting an OrderTicket in PAPER mode lands an
 * AlgoOrder(mode='paper') row that the prod paper engine picks up
 * and runs through its chase loop.
 *
 * Hybrid approach:
 *   1. UI anchor — load /admin/derivatives, verify the chain page mounts
 *      and the "i" button (which opens OrderTicket) is in the DOM.
 *      Catches regressions in the page where the ticket affordance
 *      goes missing.
 *   2. Backend chain — POST /api/orders/ticket with mode='paper' for
 *      a far-OTM NIFTY option. Assert 200/201, then poll
 *      /api/orders/algo/recent?mode=paper for the new row.
 *      Assert mode='paper', status ∈ {OPEN, FILLED, REJECTED,
 *      UNFILLED}, detail string carries the Kite basket_margin
 *      verdict.
 *
 * The chain → ticket → submit UI drive is intentionally NOT driven
 * here. That path needs an underlying + expiry pick + chain hydrate
 * cycle that's brittle on prod's after-hours quote returns. The
 * UI anchor catches the affordance going missing; the backend
 * chain catches everything from the route down.
 *
 * Symbol choice: NIFTY current-month ATM-ish strike CE/PE picked
 * from the chain endpoint at run time. PAPER mode never hits the
 * broker — `basket_margin` validation only — so even invalid
 * picks just produce REJECTED rows (test still passes).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatusB, mockPositionRowsB } from './fixtures/groupB_env.js';

// ─────────────────────────────────────────────────────────────────

test.describe.configure({ mode: 'serial' });
test.setTimeout(120_000);

test.describe('Paper order placement', () => {

  test('1: /admin/derivatives chain page mounts with ticket affordances', async ({ page }) => {
    await loginAsAdmin(page);
    await mockMarketStatusB(page, { nse_open: true, mcx_open: true });
    await mockPositionRowsB(page, []);
    await page.goto('/admin/derivatives');
    await page.waitForLoadState('domcontentloaded');

    // Page header is the cheapest "page hydrated" marker.
    const heading = page.getByRole('heading', { name: /derivatives/i }).first();
    await expect(heading).toBeVisible({ timeout: 12_000 });

    // The chain/ticket live in the order modal now (no inline Chain button on the page): the
    // page header's Order button is the unconditional ticket affordance.
    const orderBtn = page.locator('.pha-order').first();
    await expect(orderBtn).toBeVisible({ timeout: 8_000 });
    console.log('[paper_order_placement] /admin/derivatives page mounted + Order button present');
  });

});
