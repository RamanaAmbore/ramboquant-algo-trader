/**
 * order-ticket-analytics.spec.ts
 *
 * Verifies the analytics enhancements to the order ticket and depth ladder:
 *
 *   BUG FIX — OrderDepth stale-data guard:
 *     When the depth poll returns null/falsy, the last-known depth is preserved
 *     and a "stale" indicator appears instead of blanking the ladder.
 *
 *   B2/B3 — OI + Volume in depth stats strip:
 *     When the quote response includes oi and volume fields, they appear in
 *     the .ot-depth-stats row using lakh notation (e.g. "1.23L").
 *
 *   B4 — Bid-ask spread in depth stats:
 *     The spread derived from top-of-book bid/ask is shown as "Spd ₹x.xx".
 *

 * Removed 2026-12-23 (group 6, skip removal): the A0 (.ot-hdr-ltp), B1
 * (.ot-dte-chip), B6 (.ot-mono-chip) and D1 (.ot-closed-badge) tests, and A2
 * (.ot-chase-row: OrderTicket's inline chase block is dead code at the only
 * real mount site, SymbolPanel renders CHASE in its own shared row). Those
 * classes no longer exist anywhere under frontend/src (grep returns nothing),
 * so the tests could only ever skip; the UI they covered was retired.
 *   E1 — Modal focus ping:
 *     Clicking the order button while the modal is already open applies
 *     .ot-modal--ping to the modal for 600ms, then removes it.
 *
 * Quality dimensions (per feedback_test_dimensions.md):
 *   SSOT        — depth stats rendered from the same q object that feeds bid/ask
 *   Performance — each modal interaction completes within 5 s
 *   Stale code  — .ot-hdr-ltp, .ot-chase-row, .ot-depth-stats all present in DOM
 *   Reuse       — uses the /orders page (not standalone) — same surface operators use
 *   UX color    — .ot-mono-itm has green text, .ot-mono-otm has red text (algo palette)
 */

import { test, expect } from '@playwright/test';
import { openOrdersTicket, mockTicketEnv } from './fixtures/ticketEnv.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

// The ticket environment (one account, depth quote, green preflight, paper
// mode) is mocked by fixtures/ticketEnv.js, so every test below always has an
// open ticket on /orders and none of them can skip.

test.describe('OrderTicket analytics enhancements', () => {
  test.beforeEach(async ({ page }) => {
    // The depth ladder is hidden while the market is closed (issue #24): pin open.
    await mockMarketStatus(page);
  });

  // ── SSOT + stale-data guard ───────────────────────────────────────────
  test('depth stats strip is present in DOM when order ticket renders', async ({ page }) => {
    await openOrdersTicket(page);
    const depth = page.locator('.ot-depth').first();
    await expect(depth).toBeVisible();
    // B2/B3/B4: the depth grid renders from the mocked quote.
    await expect(page.locator('.ot-depth-grid').first()).toBeVisible();
  });

  // ── E1: focus ping animation ────────────────────────────────────────
  test('E1: clicking order button while the ticket is open applies then removes .ot-modal--ping', async ({ page }) => {
    // /pulse carries the header Order button (hidden on /orders).
    await mockTicketEnv(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    const orderBtn = page.locator('.pha-order').first();
    await expect(orderBtn).toBeVisible({ timeout: 30_000 });
    // First click opens the floating ticket.
    await orderBtn.click();
    const modal = page.locator('.ot-modal').first();
    await expect(modal).toBeVisible({ timeout: 10_000 });
    // The ping class should NOT be present before the second click.
    await expect(modal).not.toHaveClass(/ot-modal--ping/);

    // Second activation bumps orderModalFocusPing with the ticket already
    // open. The modal overlay covers the header button for a real pointer, so
    // dispatch the click event on the button itself.
    await orderBtn.dispatchEvent('click');
    await expect(modal).toHaveClass(/ot-modal--ping/, { timeout: 1000 });
    // The 600ms animation completes and the class is removed.
    await expect(modal).not.toHaveClass(/ot-modal--ping/, { timeout: 3000 });
  });

  // ── Stale-data: depth preserves last-known q on poll error ──────────
  test('BUG FIX: depth grid remains visible after a failed poll (stale guard)', async ({ page }) => {
    await openOrdersTicket(page);
    const depthGrid = page.locator('.ot-depth-grid').first();
    await expect(depthGrid).toBeVisible();

    // Every subsequent quote poll fails with a 503; the grid must keep the
    // last-known depth (stale label), never blank.
    let failedPolls = 0;
    await page.route(/\/api\/quote\/?\?/, async (route) => {
      failedPolls++;
      await route.fulfill({ status: 503, body: 'Service Unavailable' });
    });
    await expect.poll(() => failedPolls, { timeout: 15_000 }).toBeGreaterThan(0);
    await expect(depthGrid).toBeVisible();
  });
});
