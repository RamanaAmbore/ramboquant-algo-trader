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

/** Open the common-actions order ticket via the dashboard's page-header
 *  Order entry point (same pattern used by the other order_ticket_*
 *  specs) and return the modal locator. */
async function openTicketModal(page) {
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(1_500);
  const orderBtn = page.locator('button.pha-order').first();
  if (await orderBtn.count() === 0) return null;
  await orderBtn.click({ force: true });
  const modal = page.locator('.oes-modal').first();
  await expect(modal).toBeVisible({ timeout: 8_000 });
  return modal;
}

test.describe('OrderTicket under HALT — never silently remapped to paper', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test('standalone Submit is disabled with "Live trading halted" tooltip and never POSTs', async ({ page }) => {
    let posted = false;
    await page.route('**/api/orders/ticket', async (route) => {
      posted = true;
      await route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ order_id: 'SHOULD-NOT-FIRE', mode: 'paper', status: 'OPEN' }),
      });
    });
    await mockHaltMode(page);

    await loginAsAdmin(page);
    const modal = await openTicketModal(page);
    if (!modal) { test.skip(true, 'no .pha-order entry point in this environment'); return; }

    // Pick BUY so the ticket isn't blocked by "no side picked" before
    // the halt check is even reached — we want to confirm halt is the
    // ACTIVE reason Submit is disabled, not an unrelated empty-side state.
    const symInput = page.locator('.ssi-input').first();
    if (await symInput.count() === 0) { test.skip(true, 'no symbol input in this ticket layout'); return; }
    await symInput.fill('RELIANCE');
    const eqRow = page.locator('.ssi-row').filter({ has: page.locator('.ssi-row-sym', { hasText: /^RELIANCE$/ }) }).first();
    if (await eqRow.waitFor({ state: 'visible', timeout: 6_000 }).then(() => true).catch(() => false)) {
      await eqRow.click();
    } else {
      const anyRow = page.locator('.ssi-row').first();
      if (await anyRow.count() > 0) await anyRow.click();
    }
    await page.waitForTimeout(600);
    const buyPill = page.locator('button.ot-side-buy').first();
    if (await buyPill.count() > 0 && await buyPill.isEnabled().catch(() => false)) {
      await buyPill.click();
    }
    await page.waitForTimeout(300);

    const submitBtn = page.locator('button.ot-submit').first();
    await expect(submitBtn).toBeVisible({ timeout: 5_000 });
    await expect(submitBtn).toBeDisabled({ timeout: 5_000 });
    await expect(submitBtn).toHaveAttribute('title', 'Live trading halted');

    // Force-click a disabled button is a no-op in a real browser, but
    // confirm no POST sneaks through regardless (defense-in-depth —
    // the `if (validationErr) return;` guard inside submit() itself).
    await submitBtn.click({ force: true }).catch(() => {});
    await page.waitForTimeout(500);
    expect(posted, 'no /api/orders/ticket POST must fire while halted').toBe(false);
  });

  test('shared common-action footer Submit surfaces "Live trading halted" as a toast and never POSTs', async ({ page }) => {
    let posted = false;
    await page.route('**/api/orders/ticket', async (route) => {
      posted = true;
      await route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ order_id: 'SHOULD-NOT-FIRE', mode: 'paper', status: 'OPEN' }),
      });
    });
    await mockHaltMode(page);

    await loginAsAdmin(page);
    const modal = await openTicketModal(page);
    if (!modal) { test.skip(true, 'no .pha-order entry point in this environment'); return; }

    const symInput = page.locator('.ssi-input').first();
    if (await symInput.count() === 0) { test.skip(true, 'no symbol input in this ticket layout'); return; }
    await symInput.fill('RELIANCE');
    const eqRow = page.locator('.ssi-row').filter({ has: page.locator('.ssi-row-sym', { hasText: /^RELIANCE$/ }) }).first();
    if (await eqRow.waitFor({ state: 'visible', timeout: 6_000 }).then(() => true).catch(() => false)) {
      await eqRow.click();
    } else {
      const anyRow = page.locator('.ssi-row').first();
      if (await anyRow.count() > 0) await anyRow.click();
    }
    await page.waitForTimeout(600);
    const buyPill = page.locator('button.ot-side-buy').first();
    if (await buyPill.count() > 0 && await buyPill.isEnabled().catch(() => false)) {
      await buyPill.click();
    }
    await page.waitForTimeout(300);

    const footerSubmit = page.locator('.oes-common-submit').first();
    if (await footerSubmit.count() === 0) {
      test.skip(true, 'no shared common-action footer in this layout');
      return;
    }
    await footerSubmit.click({ force: true }).catch(() => {});

    const toastMsg = page.locator('.rbq-toast-msg', { hasText: 'Live trading halted' }).first();
    await expect(toastMsg).toBeVisible({ timeout: 5_000 });

    await page.waitForTimeout(500);
    expect(posted, 'no /api/orders/ticket POST must fire while halted').toBe(false);
  });
});
